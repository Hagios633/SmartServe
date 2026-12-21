
import hashlib
import json
import uuid

from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.menu.models import (
    BranchMenuItem,
    MenuItem,
    MenuItemModifierGroup,
    ModifierGroup,
    ModifierOption,
)
from apps.orders.models import (
    Order,
    OrderItem,
    OrderItemModifier,
    OrderNotification,
    OrderStatusHistory,
    Payment,
    StaffNotification,
)
from apps.restaurants.models import (
    Branch,
    Membership,
    Organization,
)


ZERO = Decimal("0.00")
CENT = Decimal("0.01")


class OrderServiceError(Exception):
    """Raised when an order or payment operation is invalid."""


ALLOWED_TRANSITIONS = {
    Order.Status.PENDING: {
        Order.Status.ACCEPTED,
        Order.Status.REJECTED,
        Order.Status.CANCELLED,
    },
    Order.Status.ACCEPTED: {
        Order.Status.PREPARING,
        Order.Status.CANCELLED,
    },
    Order.Status.PREPARING: {
        Order.Status.READY,
        Order.Status.CANCELLED,
    },
    Order.Status.READY: {
        Order.Status.COMPLETED,
    },
    Order.Status.COMPLETED: set(),
    Order.Status.CANCELLED: set(),
    Order.Status.REJECTED: set(),
}


STATUS_ROLES = {
    Order.Status.ACCEPTED: [
        Membership.Role.OWNER,
        Membership.Role.ADMIN,
        Membership.Role.BRANCH_MANAGER,
    ],
    Order.Status.REJECTED: [
        Membership.Role.OWNER,
        Membership.Role.ADMIN,
        Membership.Role.BRANCH_MANAGER,
    ],
    Order.Status.PREPARING: [
        Membership.Role.OWNER,
        Membership.Role.ADMIN,
        Membership.Role.BRANCH_MANAGER,
        Membership.Role.KITCHEN_STAFF,
    ],
    Order.Status.READY: [
        Membership.Role.OWNER,
        Membership.Role.ADMIN,
        Membership.Role.BRANCH_MANAGER,
        Membership.Role.KITCHEN_STAFF,
    ],
    Order.Status.COMPLETED: [
        Membership.Role.OWNER,
        Membership.Role.ADMIN,
        Membership.Role.BRANCH_MANAGER,
        Membership.Role.CASHIER,
        Membership.Role.DELIVERY_STAFF,
    ],
    Order.Status.CANCELLED: [
        Membership.Role.OWNER,
        Membership.Role.ADMIN,
        Membership.Role.BRANCH_MANAGER,
    ],
}


PAYMENT_ROLES = [
    Membership.Role.OWNER,
    Membership.Role.ADMIN,
    Membership.Role.BRANCH_MANAGER,
    Membership.Role.CASHIER,
]


NOTIFICATION_EVENT_BY_STATUS = {
    Order.Status.ACCEPTED: OrderNotification.Event.ORDER_ACCEPTED,
    Order.Status.PREPARING: OrderNotification.Event.ORDER_PREPARING,
    Order.Status.READY: OrderNotification.Event.ORDER_READY,
    Order.Status.COMPLETED: OrderNotification.Event.ORDER_COMPLETED,
    Order.Status.CANCELLED: OrderNotification.Event.ORDER_CANCELLED,
    Order.Status.REJECTED: OrderNotification.Event.ORDER_REJECTED,
}


NOTIFICATION_MESSAGES = {
    OrderNotification.Event.ORDER_RECEIVED: (
        "We have received your order and it is awaiting confirmation."
    ),
    OrderNotification.Event.ORDER_ACCEPTED: (
        "Your order has been accepted by the restaurant."
    ),
    OrderNotification.Event.ORDER_PREPARING: (
        "The restaurant has started preparing your order."
    ),
    OrderNotification.Event.ORDER_READY: (
        "Your order is ready."
    ),
    OrderNotification.Event.ORDER_COMPLETED: (
        "Your order has been completed. Thank you for ordering with us."
    ),
    OrderNotification.Event.ORDER_CANCELLED: (
        "Your order has been cancelled. Please contact the restaurant "
        "if you need assistance."
    ),
    OrderNotification.Event.ORDER_REJECTED: (
        "Unfortunately, the restaurant could not accept your order."
    ),
}


def _money(value):
    """Convert a value into a valid non-negative monetary amount."""

    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise OrderServiceError("Invalid monetary amount.")

    if not amount.is_finite() or amount < ZERO:
        raise OrderServiceError("Monetary amounts cannot be negative.")

    if amount != amount.quantize(CENT):
        raise OrderServiceError(
            "Amounts must have no more than two decimal places."
        )

    return amount.quantize(CENT)


def _fingerprint(payload):
    """Create a deterministic fingerprint for idempotency comparisons."""

    serialized = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )

    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _queue_customer_email_notification(order, event):
    """
    Create a durable email notification record for an order event.

    This function does not send an email. Delivery is handled separately
    by the notification delivery service.
    """

    recipient = (order.customer_email or "").strip()

    if not recipient:
        return None

    if event not in OrderNotification.Event.values:
        raise OrderServiceError("Invalid customer notification event.")

    organization_name = (
        order.organization.business_name.strip()
        or order.organization.name
    )

    subject_labels = {
        OrderNotification.Event.ORDER_RECEIVED: "Order received",
        OrderNotification.Event.ORDER_ACCEPTED: "Order accepted",
        OrderNotification.Event.ORDER_PREPARING: "Order being prepared",
        OrderNotification.Event.ORDER_READY: "Order ready",
        OrderNotification.Event.ORDER_COMPLETED: "Order completed",
        OrderNotification.Event.ORDER_CANCELLED: "Order cancelled",
        OrderNotification.Event.ORDER_REJECTED: "Order update",
    }

    event_message = NOTIFICATION_MESSAGES.get(event)

    if not event_message:
        raise OrderServiceError("No message is configured for this event.")

    greeting = (
        f"Hello {order.customer_name.strip()},"
        if order.customer_name.strip()
        else "Hello,"
    )

    message_lines = [
        greeting,
        "",
        event_message,
        "",
        f"Restaurant: {organization_name}",
        f"Branch: {order.branch.name}",
        f"Order number: {order.order_number}",
        f"Order type: {order.get_order_type_display()}",
        f"Order total: {order.currency} {order.total_amount:.2f}",
        f"Order status: {order.get_status_display()}",
    ]

    if order.order_type == Order.OrderType.DINE_IN and order.table_number:
        message_lines.append(f"Table: {order.table_number}")

    if order.order_type == Order.OrderType.DELIVERY:
        if order.delivery_address:
            message_lines.append(
                f"Delivery address: {order.delivery_address}"
            )

    message_lines.extend([
        "",
        "Thank you for choosing us.",
        organization_name,
    ])

    subject = f"{subject_labels[event]} - {order.order_number}"

    payload = {
        "order_number": order.order_number,
        "event": event,
        "order_status": order.status,
        "order_type": order.order_type,
        "currency": order.currency,
        "total_amount": str(order.total_amount),
        "organization_name": organization_name,
        "branch_name": order.branch.name,
    }

    notification, created = OrderNotification.objects.get_or_create(
        order=order,
        event=event,
        channel=OrderNotification.Channel.EMAIL,
        defaults={
            "recipient": recipient,
            "subject": subject,
            "message": "\n".join(message_lines),
            "payload": payload,
            "status": OrderNotification.Status.QUEUED,
        },
    )

    return notification


def _queue_customer_whatsapp_notification(order, event):
    """
    Queue a durable WhatsApp notification for an order lifecycle event.

    The notification is associated with the WhatsApp integration belonging
    to the order's exact branch. This function never sends a WhatsApp message
    directly; the dedicated delivery worker handles sending.

    The existing OrderNotification unique constraint prevents duplicate
    notifications for the same order, event and channel.
    """

    recipient = (order.customer_phone or "").strip()

    if not recipient:
        return None

    if event not in OrderNotification.Event.values:
        raise OrderServiceError("Invalid customer notification event.")

    event_message = NOTIFICATION_MESSAGES.get(event)

    if not event_message:
        raise OrderServiceError("No message is configured for this event.")

    from apps.whatsapp.models import WhatsAppIntegration

    integrations = WhatsAppIntegration.objects.filter(
        organization_id=order.organization_id,
        branch_id=order.branch_id,
        is_active=True,
        branch__is_active=True,
        organization__status__in=[
            Organization.Status.ACTIVE,
            Organization.Status.TRIAL,
        ],
    ).order_by("pk")

    integration = integrations.first()

    if integration is None:
        return None

    organization_name = (
        order.organization.business_name.strip()
        or order.organization.name
    )

    greeting = (
        f"Hello {order.customer_name.strip()},"
        if order.customer_name.strip()
        else "Hello,"
    )

    message_lines = [
        greeting,
        "",
        event_message,
        "",
        f"Restaurant: {organization_name}",
        f"Branch: {order.branch.name}",
        f"Order number: {order.order_number}",
        f"Order type: {order.get_order_type_display()}",
        f"Food order total: {order.currency} {order.total_amount:.2f}",
        f"Status: {order.get_status_display()}",
    ]

    if order.order_type == Order.OrderType.DINE_IN and order.table_number:
        message_lines.append(f"Table: {order.table_number}")

    if order.order_type == Order.OrderType.DELIVERY:
        if order.delivery_address:
            message_lines.append(
                f"Delivery address: {order.delivery_address}"
            )

    message_lines.extend([
        "",
        "Thank you for choosing us.",
        organization_name,
    ])

    payload = {
        "order_number": order.order_number,
        "event": event,
        "order_status": order.status,
        "order_type": order.order_type,
        "currency": order.currency,
        "total_amount": str(order.total_amount),
        "organization_name": organization_name,
        "branch_name": order.branch.name,
        "whatsapp_integration_id": integration.pk,
    }

    notification, created = OrderNotification.objects.get_or_create(
        order=order,
        event=event,
        channel=OrderNotification.Channel.WHATSAPP,
        defaults={
            "recipient": recipient,
            "subject": "",
            "message": "\n".join(message_lines),
            "payload": payload,
            "status": OrderNotification.Status.QUEUED,
        },
    )

    return notification


def _require_membership(user, organization, branch, allowed_roles):
    """Require an active organization or branch membership."""

    if user is None or not getattr(user, "is_authenticated", False):
        raise OrderServiceError("Authenticated staff access is required.")

    membership = Membership.objects.filter(
        user=user,
        organization=organization,
        is_active=True,
        role__in=allowed_roles,
    ).filter(
        branch__isnull=True
    ).first()

    if membership:
        return membership

    membership = Membership.objects.filter(
        user=user,
        organization=organization,
        branch=branch,
        is_active=True,
        role__in=allowed_roles,
    ).first()

    if not membership:
        raise OrderServiceError(
            "You do not have permission to perform this operation."
        )

    return membership


def _prepare_order_item(organization, branch, item_data):
    """Validate menu selection and calculate prices from the database."""

    if not isinstance(item_data, dict):
        raise OrderServiceError("Invalid order item.")

    try:
        menu_item_id = item_data["menu_item_id"]
        quantity = int(item_data["quantity"])
    except (KeyError, TypeError, ValueError):
        raise OrderServiceError(
            "Every item requires a valid menu item ID and quantity."
        )

    if quantity < 1 or quantity > 1000:
        raise OrderServiceError("Quantity must be between 1 and 1000.")

    try:
        menu_item = MenuItem.objects.select_for_update().get(
            pk=menu_item_id,
            organization=organization,
            is_active=True,
            category__is_active=True,
            category__organization=organization,
        )
    except (MenuItem.DoesNotExist, ValueError, TypeError):
        raise OrderServiceError("The selected menu item is unavailable.")

    branch_item = BranchMenuItem.objects.select_for_update().filter(
        branch=branch,
        menu_item=menu_item,
    ).first()

    if branch_item and not branch_item.is_available:
        raise OrderServiceError(
            f"{menu_item.name} is unavailable at this branch."
        )

    is_drink = (
        menu_item.category.name.strip().casefold()
        == "drinks & beverages"
    )

    if is_drink:
        package_size = ""
        unit_price = _money(
            branch_item.effective_price
            if branch_item
            else menu_item.price
        )
    else:
        package_size = str(
            item_data.get("package_size", "SINGLE")
        ).strip().upper()

        package_fields = {
            "SINGLE": "single_price",
            "MEDIUM": "medium_price",
            "FAMILY": "family_price",
        }

        if package_size not in package_fields:
            raise OrderServiceError("Select a valid package size.")

        price_field = package_fields[package_size]

        unit_price = _money(
            branch_item.effective_package_price(package_size)
            if branch_item
            else getattr(menu_item, price_field)
        )

    assignments = list(
        MenuItemModifierGroup.objects.filter(
            menu_item=menu_item,
            modifier_group__is_active=True,
            modifier_group__organization=organization,
        ).select_related("modifier_group")
    )

    assigned_groups = {
        assignment.modifier_group_id: assignment.modifier_group
        for assignment in assignments
    }

    selected_ids = item_data.get("modifier_option_ids", [])

    if not isinstance(selected_ids, (list, tuple)):
        raise OrderServiceError("Modifier selections must be a list.")

    try:
        selected_ids = [int(option_id) for option_id in selected_ids]
    except (TypeError, ValueError):
        raise OrderServiceError("Invalid modifier selection.")

    if len(selected_ids) != len(set(selected_ids)):
        raise OrderServiceError(
            "Duplicate modifier selections are not allowed."
        )

    options = list(
        ModifierOption.objects.select_for_update().filter(
            pk__in=selected_ids,
            modifier_group_id__in=assigned_groups,
            modifier_group__organization=organization,
            modifier_group__is_active=True,
            is_available=True,
        ).select_related("modifier_group")
    )

    if len(options) != len(selected_ids):
        raise OrderServiceError(
            "One or more selected options are unavailable or invalid."
        )

    selections_by_group = {}

    for option in options:
        selections_by_group.setdefault(
            option.modifier_group_id, []
        ).append(option)

    for group_id, group in assigned_groups.items():
        selected = selections_by_group.get(group_id, [])

        if len(selected) < group.min_selections:
            raise OrderServiceError(
                f"Select at least {group.min_selections} option(s) "
                f"for {group.name}."
            )

        if len(selected) > group.max_selections:
            raise OrderServiceError(
                f"Select no more than {group.max_selections} option(s) "
                f"for {group.name}."
            )

    fixed_price_groups = [
        group
        for group in assigned_groups.values()
        if group.pricing_type == ModifierGroup.PricingType.FIXED_PRICE
    ]

    if len(fixed_price_groups) > 1:
        raise OrderServiceError(
            "A menu item cannot have more than one fixed package pricing group."
        )

    if fixed_price_groups:
        fixed_group = fixed_price_groups[0]
        package_options = selections_by_group.get(fixed_group.pk, [])

        if len(package_options) != 1:
            raise OrderServiceError(
                f"Choose exactly one package for {menu_item.name}."
            )

        unit_price = _money(package_options[0].price_adjustment)

    if unit_price <= ZERO:
        raise OrderServiceError(
            f"{menu_item.name} has not been assigned a selling price."
        )

    modifier_total = sum(
        (
            _money(option.price_adjustment)
            for option in options
            if option.modifier_group.pricing_type
            == ModifierGroup.PricingType.ADD_ON
        ),
        ZERO,
    )

    line_total = (
        (unit_price + modifier_total) * quantity
    ).quantize(CENT)

    instructions = str(
        item_data.get("special_instructions", "")
    )[:2000]

    return {
        "menu_item": menu_item,
        "product_name": menu_item.name,
        "product_sku": menu_item.sku,
        "package_size": package_size,
        "unit_price": unit_price,
        "quantity": quantity,
        "modifier_total": modifier_total,
        "line_total": line_total,
        "options": options,
        "instructions": instructions,
    }


def _order_request_fingerprint(
    *,
    branch_id,
    channel,
    order_type,
    items,
    customer_name,
    customer_phone,
    customer_email,
    delivery_address,
    delivery_notes,
    table_number,
    notes,
    created_by,
    external_reference,
):
    """Fingerprint the normalized customer order request."""

    if not isinstance(items, (list, tuple)):
        raise OrderServiceError("An order must contain a valid item list.")

    normalized_items = []

    for item in items:
        if not isinstance(item, dict):
            raise OrderServiceError("Invalid order item.")

        try:
            normalized_items.append({
                "menu_item_id": str(item["menu_item_id"]),
                "quantity": int(item["quantity"]),
                "package_size": str(
                    item.get("package_size", "SINGLE")
                ).strip().upper(),
                "modifier_option_ids": sorted(
                    int(option_id)
                    for option_id in item.get("modifier_option_ids", [])
                ),
                "special_instructions": str(
                    item.get("special_instructions", "")
                )[:2000],
            })
        except (KeyError, TypeError, ValueError):
            raise OrderServiceError("Invalid order item.")

    return _fingerprint({
        "branch_id": str(branch_id),
        "channel": channel,
        "order_type": order_type,
        "items": normalized_items,
        "customer_name": customer_name.strip()[:180],
        "customer_phone": customer_phone.strip()[:30],
        "customer_email": customer_email.strip()[:254],
        "delivery_address": delivery_address.strip(),
        "delivery_notes": delivery_notes.strip(),
        "table_number": table_number.strip()[:30],
        "notes": notes.strip(),
        "created_by": str(created_by.pk) if created_by else None,
        "external_reference": external_reference.strip()[:150],
    })


def _check_existing_order(existing, fingerprint):
    """Reject idempotency-key reuse for a different order payload."""

    stored_fingerprint = existing.notes.split(
        "\n[SMARTSERVE_IDEMPOTENCY:",
        1,
    )

    if len(stored_fingerprint) != 2:
        raise OrderServiceError(
            "This order key belongs to an older order that cannot be "
            "safely compared. Use a new idempotency key."
        )

    stored_fingerprint = stored_fingerprint[1].split("]", 1)[0]

    if stored_fingerprint != fingerprint:
        raise OrderServiceError(
            "This idempotency key has already been used for a different order."
        )

    return existing


@transaction.atomic
def create_order(
    *,
    organization_id,
    branch_id,
    channel,
    order_type,
    items,
    idempotency_key,
    customer_name="",
    customer_phone="",
    customer_email="",
    delivery_address="",
    delivery_notes="",
    table_number="",
    notes="",
    created_by=None,
    external_reference="",
):
    """Create an order through the shared ordering engine."""

    if not idempotency_key or len(idempotency_key) > 128:
        raise OrderServiceError("A valid idempotency key is required.")

    if not isinstance(items, (list, tuple)) or not items:
        raise OrderServiceError("An order must contain at least one item.")

    if channel not in Order.Channel.values:
        raise OrderServiceError("Invalid order channel.")

    if order_type not in Order.OrderType.values:
        raise OrderServiceError("Invalid order type.")

    if order_type == Order.OrderType.DELIVERY and not delivery_address.strip():
        raise OrderServiceError("A delivery address is required.")

    if order_type == Order.OrderType.DINE_IN and not table_number.strip():
        raise OrderServiceError("A table number is required.")

    fingerprint = _order_request_fingerprint(
        branch_id=branch_id,
        channel=channel,
        order_type=order_type,
        items=items,
        customer_name=customer_name,
        customer_phone=customer_phone,
        customer_email=customer_email,
        delivery_address=delivery_address,
        delivery_notes=delivery_notes,
        table_number=table_number,
        notes=notes,
        created_by=created_by,
        external_reference=external_reference,
    )

    try:
        branch = Branch.objects.select_for_update().select_related(
            "organization"
        ).get(
            pk=branch_id,
            organization_id=organization_id,
            is_active=True,
            organization__status__in=[
                Organization.Status.ACTIVE,
                Organization.Status.TRIAL,
            ],
        )
    except Branch.DoesNotExist:
        raise OrderServiceError(
            "The selected restaurant branch is unavailable."
        )

    organization = branch.organization

    if channel == Order.Channel.POS or created_by is not None:
        _require_membership(
            created_by,
            organization,
            branch,
            PAYMENT_ROLES,
        )

    existing = Order.objects.filter(
        organization=organization,
        idempotency_key=idempotency_key,
    ).first()

    if existing:
        return _check_existing_order(existing, fingerprint)

    prepared_items = [
        _prepare_order_item(organization, branch, item)
        for item in items
    ]

    subtotal = sum(
        (item["line_total"] for item in prepared_items),
        ZERO,
    ).quantize(CENT)

    order_notes = (
        f"{notes.strip()}\n"
        f"[SMARTSERVE_IDEMPOTENCY:{fingerprint}]"
    )

    order = Order.objects.create(
        organization=organization,
        branch=branch,
        order_number=f"SS-{organization.pk}-{uuid.uuid4().hex[:12].upper()}",
        channel=channel,
        order_type=order_type,
        customer_name=customer_name.strip()[:180],
        customer_phone=customer_phone.strip()[:30],
        customer_email=customer_email.strip()[:254],
        delivery_address=delivery_address.strip(),
        delivery_notes=delivery_notes.strip(),
        table_number=table_number.strip()[:30],
        currency=organization.currency,
        subtotal=subtotal,
        total_amount=subtotal,
        idempotency_key=idempotency_key,
        external_reference=external_reference.strip()[:150],
        notes=order_notes,
        created_by=created_by,
    )

    for item_data in prepared_items:
        order_item = OrderItem.objects.create(
            order=order,
            menu_item=item_data["menu_item"],
            product_name=item_data["product_name"],
            product_sku=item_data["product_sku"],
            package_size=item_data["package_size"],
            unit_price=item_data["unit_price"],
            quantity=item_data["quantity"],
            modifiers_total=item_data["modifier_total"],
            line_total=item_data["line_total"],
            special_instructions=item_data["instructions"],
        )

        OrderItemModifier.objects.bulk_create([
            OrderItemModifier(
                order_item=order_item,
                modifier_option=option,
                modifier_name=option.modifier_group.name,
                option_name=option.name,
                price_adjustment=option.price_adjustment,
            )
            for option in item_data["options"]
        ])

    OrderStatusHistory.objects.create(
        order=order,
        previous_status="",
        new_status=Order.Status.PENDING,
        note="Order created.",
        changed_by=created_by,
    )

    _queue_customer_email_notification(
        order,
        OrderNotification.Event.ORDER_RECEIVED,
    )

    _queue_customer_whatsapp_notification(
        order,
        OrderNotification.Event.ORDER_RECEIVED,
    )

    return order


def _apply_order_status_transition(
    *,
    order,
    new_status,
    changed_by,
    note="",
    require_staff_membership=True,
):
    """Apply an auditable status transition with a conditional database update."""

    if new_status not in Order.Status.values:
        raise OrderServiceError("Invalid order status.")

    previous_status = order.status
    if new_status not in ALLOWED_TRANSITIONS.get(previous_status, set()):
        raise OrderServiceError(
            f"Cannot change order from {previous_status} to {new_status}."
        )

    if require_staff_membership:
        _require_membership(
            changed_by,
            order.organization,
            order.branch,
            STATUS_ROLES.get(new_status, []),
        )
    elif not (
        new_status == Order.Status.CANCELLED
        and previous_status == Order.Status.PENDING
        and changed_by is None
    ):
        raise OrderServiceError(
            "Customer cancellation is permitted only for pending orders."
        )

    if new_status == Order.Status.COMPLETED:
        if order.payment_status != Order.PaymentStatus.PAID:
            raise OrderServiceError(
                "An order must be fully paid before completion."
            )

    timestamp = timezone.now()
    updates = {"status": new_status, "updated_at": timestamp}
    timestamp_fields = {
        Order.Status.ACCEPTED: "accepted_at",
        Order.Status.PREPARING: "preparing_at",
        Order.Status.READY: "ready_at",
        Order.Status.COMPLETED: "completed_at",
        Order.Status.CANCELLED: "cancelled_at",
    }
    timestamp_field = timestamp_fields.get(new_status)
    if timestamp_field:
        updates[timestamp_field] = timestamp

    changed = Order.objects.filter(
        pk=order.pk,
        organization_id=order.organization_id,
        status=previous_status,
    ).update(**updates)

    if changed != 1:
        raise OrderServiceError(
            "The order status changed while this request was being "
            "processed. Refresh the order and try again."
        )

    order = Order.objects.select_related(
        "organization",
        "branch",
    ).get(pk=order.pk)

    OrderStatusHistory.objects.create(
        order=order,
        previous_status=previous_status,
        new_status=new_status,
        note=(note or "").strip(),
        changed_by=changed_by,
    )

    notification_event = NOTIFICATION_EVENT_BY_STATUS.get(new_status)
    if notification_event:
        _queue_customer_email_notification(order, notification_event)

        _queue_customer_whatsapp_notification(
            order,
            notification_event,
        )

    return order


@transaction.atomic
def change_order_status(
    *,
    order_id,
    organization_id,
    new_status,
    changed_by,
    note="",
):
    """Change order status with staff authorization, history and notification."""

    try:
        order = Order.objects.select_for_update().select_related(
            "organization",
            "branch",
        ).get(
            pk=order_id,
            organization_id=organization_id,
        )
    except Order.DoesNotExist:
        raise OrderServiceError("Order not found.")

    return _apply_order_status_transition(
        order=order,
        new_status=new_status,
        changed_by=changed_by,
        note=note,
        require_staff_membership=True,
    )


@transaction.atomic
def request_whatsapp_customer_cancellation(
    *,
    order_id,
    organization_id,
    branch_id,
    customer_phone,
):
    """
    Process a WhatsApp cancellation request using the verified sender phone.

    PENDING orders are cancelled automatically. ACCEPTED, PREPARING and READY
    orders remain unchanged and generate one durable staff alert.
    """

    try:
        order = Order.objects.select_for_update().select_related(
            "organization",
            "branch",
        ).get(
            pk=order_id,
            organization_id=organization_id,
            branch_id=branch_id,
            channel=Order.Channel.WHATSAPP,
        )
    except Order.DoesNotExist:
        raise OrderServiceError("Order not found.")

    supplied_phone = str(customer_phone or "").strip()
    stored_phone = str(order.customer_phone or "").strip()
    if not supplied_phone or supplied_phone != stored_phone:
        raise OrderServiceError("Order not found.")

    if order.status == Order.Status.PENDING:
        try:
            order = _apply_order_status_transition(
                order=order,
                new_status=Order.Status.CANCELLED,
                changed_by=None,
                note="Customer cancelled through WhatsApp.",
                require_staff_membership=False,
            )
        except OrderServiceError as exc:
            if (
                "status changed while this request was being processed"
                not in str(exc)
            ):
                raise
            order.refresh_from_db()
        else:
            return {"outcome": "CANCELLED", "order": order}

    if order.status in {
        Order.Status.ACCEPTED,
        Order.Status.PREPARING,
        Order.Status.READY,
    }:
        title = f"Cancellation requested: {order.order_number}"
        message = (
            f"{order.customer_name or 'A customer'} "
            f"({order.customer_phone}) requested cancellation of "
            f"order {order.order_number}. The order is currently "
            f"{order.get_status_display()}. Customer cancellation is "
            "not automatic at this stage; staff intervention is required."
        )
        alert, created = StaffNotification.objects.get_or_create(
            order=order,
            event=StaffNotification.Event.CUSTOMER_CANCELLATION_REQUEST,
            defaults={
                "organization": order.organization,
                "branch": order.branch,
                "title": title,
                "message": message,
                "status": StaffNotification.Status.OPEN,
            },
        )
        if not created:
            alert.title = title
            alert.message = message
            update_fields = ["title", "message", "updated_at"]

            if alert.status != StaffNotification.Status.OPEN:
                alert.status = StaffNotification.Status.OPEN
                alert.acknowledged_by = None
                alert.acknowledged_at = None
                alert.resolved_by = None
                alert.resolved_at = None
                update_fields.extend([
                    "status",
                    "acknowledged_by",
                    "acknowledged_at",
                    "resolved_by",
                    "resolved_at",
                ])

            alert.save(update_fields=update_fields)

        return {
            "outcome": "STAFF_NOTIFIED",
            "order": order,
            "notification": alert,
        }

    if order.status == Order.Status.CANCELLED:
        return {"outcome": "ALREADY_CANCELLED", "order": order}

    return {"outcome": "NOT_CANCELLABLE", "order": order}


def _update_order_payment_status(order):
    """Recalculate payment status from successful payment records."""

    successful_total = (
        order.payments.filter(
            status=Payment.Status.SUCCESSFUL
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )

    if successful_total <= ZERO:
        new_status = Order.PaymentStatus.UNPAID
    elif successful_total < order.total_amount:
        new_status = Order.PaymentStatus.PARTIALLY_PAID
    else:
        new_status = Order.PaymentStatus.PAID

    order.payment_status = new_status
    order.save(update_fields=["payment_status", "updated_at"])

    return new_status


def _check_existing_payment(
    existing,
    *,
    amount,
    method,
    provider,
    provider_reference,
    received_by,
):
    """Reject reuse of a payment key with different payment details."""

    expected = (
        existing.amount == amount
        and existing.method == method
        and existing.provider == provider
        and existing.provider_reference == provider_reference
        and existing.received_by_id == received_by.pk
    )

    if not expected:
        raise OrderServiceError(
            "This payment idempotency key has already been used "
            "with different payment details."
        )

    return existing


@transaction.atomic
def record_payment(
    *,
    order_id,
    organization_id,
    method,
    amount,
    provider=Payment.Provider.NONE,
    provider_reference="",
    idempotency_key="",
    received_by,
    metadata=None,
):
    """Create a pending payment attempt. Never marks it successful."""

    try:
        order = Order.objects.select_for_update().select_related(
            "branch",
            "organization",
        ).get(
            pk=order_id,
            organization_id=organization_id,
        )
    except Order.DoesNotExist:
        raise OrderServiceError("Order not found.")

    _require_membership(
        received_by,
        order.organization,
        order.branch,
        PAYMENT_ROLES,
    )

    if order.status in {
        Order.Status.CANCELLED,
        Order.Status.REJECTED,
    }:
        raise OrderServiceError("This order cannot receive payments.")

    if method not in Payment.Method.values:
        raise OrderServiceError("Invalid payment method.")

    if provider not in Payment.Provider.values:
        raise OrderServiceError("Invalid payment provider.")

    payment_amount = _money(amount)

    if payment_amount <= ZERO:
        raise OrderServiceError("Payment must be greater than zero.")

    normalized_reference = provider_reference.strip()[:180]

    if idempotency_key and len(idempotency_key) > 128:
        raise OrderServiceError("Invalid payment idempotency key.")

    if idempotency_key:
        existing = Payment.objects.filter(
            order=order,
            idempotency_key=idempotency_key,
        ).first()

        if existing:
            return _check_existing_payment(
                existing,
                amount=payment_amount,
                method=method,
                provider=provider,
                provider_reference=normalized_reference,
                received_by=received_by,
            )

    if normalized_reference:
        existing = Payment.objects.filter(
            provider=provider,
            provider_reference=normalized_reference,
        ).first()

        if existing:
            raise OrderServiceError(
                "This provider reference has already been used."
            )

    successful_total = (
        order.payments.filter(
            status=Payment.Status.SUCCESSFUL
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )

    pending_total = (
        order.payments.filter(
            status__in=[
                Payment.Status.PENDING,
                Payment.Status.PROCESSING,
            ]
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )

    if successful_total + pending_total + payment_amount > order.total_amount:
        raise OrderServiceError(
            "This payment exceeds the remaining order balance."
        )

    return Payment.objects.create(
        order=order,
        method=method,
        provider=provider,
        status=Payment.Status.PENDING,
        amount=payment_amount,
        currency=order.currency,
        provider_reference=normalized_reference,
        idempotency_key=idempotency_key,
        received_by=received_by,
        metadata=metadata or {},
    )


@transaction.atomic
def record_cash_payment(
    *,
    order_id,
    organization_id,
    amount,
    received_by,
    idempotency_key,
):
    """Record cash received by an authorized staff member."""

    try:
        order = Order.objects.select_for_update().select_related(
            "branch",
            "organization",
        ).get(
            pk=order_id,
            organization_id=organization_id,
        )
    except Order.DoesNotExist:
        raise OrderServiceError("Order not found.")

    _require_membership(
        received_by,
        order.organization,
        order.branch,
        PAYMENT_ROLES,
    )

    if order.status in {
        Order.Status.CANCELLED,
        Order.Status.REJECTED,
    }:
        raise OrderServiceError("This order cannot receive payments.")

    if not idempotency_key or len(idempotency_key) > 128:
        raise OrderServiceError("A valid payment idempotency key is required.")

    payment_amount = _money(amount)

    if payment_amount <= ZERO:
        raise OrderServiceError("Payment must be greater than zero.")

    existing = Payment.objects.filter(
        order=order,
        idempotency_key=idempotency_key,
    ).first()

    if existing:
        return _check_existing_payment(
            existing,
            amount=payment_amount,
            method=Payment.Method.CASH,
            provider=Payment.Provider.MANUAL,
            provider_reference="",
            received_by=received_by,
        )

    paid_total = (
        order.payments.filter(
            status=Payment.Status.SUCCESSFUL
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )

    pending_total = (
        order.payments.filter(
            status__in=[
                Payment.Status.PENDING,
                Payment.Status.PROCESSING,
            ]
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )

    if paid_total + pending_total + payment_amount > order.total_amount:
        raise OrderServiceError("Cash payment exceeds the outstanding balance.")

    payment = Payment.objects.create(
        order=order,
        method=Payment.Method.CASH,
        provider=Payment.Provider.MANUAL,
        status=Payment.Status.SUCCESSFUL,
        amount=payment_amount,
        currency=order.currency,
        idempotency_key=idempotency_key,
        verified_at=timezone.now(),
        received_by=received_by,
    )

    _update_order_payment_status(order)

    return payment


@transaction.atomic
def verify_payment(
    *,
    payment_id,
    organization_id,
    verified_provider_reference,
    verified_amount,
    verified_currency,
):
    """
    Confirm a payment after a trusted server-side gateway adapter
    has independently verified the provider transaction and signature.

    Never expose this function directly to a public browser endpoint.
    """

    try:
        payment = Payment.objects.select_for_update().select_related(
            "order",
            "order__organization",
        ).get(
            pk=payment_id,
            order__organization_id=organization_id,
        )
    except Payment.DoesNotExist:
        raise OrderServiceError("Payment not found.")

    if payment.provider in {
        Payment.Provider.NONE,
        Payment.Provider.MANUAL,
    }:
        raise OrderServiceError(
            "This payment does not use an external gateway."
        )

    if payment.status not in {
        Payment.Status.PENDING,
        Payment.Status.PROCESSING,
    }:
        raise OrderServiceError("This payment cannot be verified.")

    if payment.provider_reference != verified_provider_reference:
        raise OrderServiceError("Payment reference does not match.")

    if payment.amount != _money(verified_amount):
        raise OrderServiceError("Verified payment amount does not match.")

    # SmartServe stores/displays Ghana currency as GHC.
    # Paystack reports Ghana currency using the ISO code GHS.
    stored_currency = str(payment.currency or "").strip().upper()
    gateway_currency = str(verified_currency or "").strip().upper()

    if stored_currency == "GHC":
        stored_currency = "GHS"

    if stored_currency != gateway_currency:
        raise OrderServiceError("Payment currency does not match.")

    order = payment.order

    if order.status in {
        Order.Status.CANCELLED,
        Order.Status.REJECTED,
    }:
        raise OrderServiceError(
            "Payment cannot be applied to a cancelled or rejected order."
        )

    successful_total = (
        order.payments.filter(
            status=Payment.Status.SUCCESSFUL
        ).exclude(
            pk=payment.pk
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )

    if successful_total + payment.amount > order.total_amount:
        raise OrderServiceError(
            "Verified payment would exceed the order total."
        )

    payment.status = Payment.Status.SUCCESSFUL
    payment.verified_at = timezone.now()
    payment.save(update_fields=["status", "verified_at", "updated_at"])

    _update_order_payment_status(order)

    return payment
