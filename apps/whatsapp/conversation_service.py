from datetime import timedelta
import re
from decimal import Decimal
import uuid

from django.db import transaction
from django.utils import timezone

from apps.menu.models import (
    BranchMenuItem,
    MenuCategory,
    MenuItem,
    MenuItemModifierGroup,
    ModifierOption,
)
from apps.orders import services as order_services
from apps.orders.models import Order
from apps.whatsapp.models import (
    WhatsAppConversation,
    WhatsAppOutboundMessage,
)
from apps.whatsapp.services import send_text_message


CONVERSATION_EXPIRY_HOURS = 24
WHATSAPP_WINDOW_HOURS = 24
MAX_ITEM_QUANTITY = 1000


class WhatsAppConversationError(Exception):
    """Raised when a WhatsApp conversation cannot be processed safely."""


def _money(value):
    return Decimal(str(value)).quantize(Decimal("0.01"))


def _conversation_expiry():
    return timezone.now() + timedelta(hours=CONVERSATION_EXPIRY_HOURS)


def _get_branch_price(menu_item, branch):
    branch_item = BranchMenuItem.objects.filter(
        branch=branch,
        menu_item=menu_item,
    ).first()

    if branch_item:
        if not branch_item.is_available:
            return None

        return _money(branch_item.effective_price)

    return _money(menu_item.price)


def _get_categories(integration):
    return list(
        MenuCategory.objects.filter(
            organization=integration.organization,
            is_active=True,
            items__is_active=True,
        )
        .distinct()
        .order_by("sort_order", "name")
    )


def _get_menu_items(integration, category):
    return list(
        MenuItem.objects.filter(
            organization=integration.organization,
            category=category,
            category__is_active=True,
            is_active=True,
        ).order_by("name")
    )


def _get_modifier_groups(menu_item):
    return list(
        MenuItemModifierGroup.objects.filter(
            menu_item=menu_item,
            modifier_group__is_active=True,
            modifier_group__organization=menu_item.organization,
            modifier_group__pricing_type="ADD_ON",
        )
        .select_related("modifier_group")
        .order_by("sort_order")
    )


def _get_available_options(modifier_group):
    return list(
        ModifierOption.objects.filter(
            modifier_group=modifier_group,
            is_available=True,
        ).order_by("name")
    )


def _get_conversation(integration, sender_phone, profile_name):
    now = timezone.now()

    conversation, created = WhatsAppConversation.objects.get_or_create(
        integration=integration,
        customer_phone=sender_phone,
        defaults={
            "profile_name": profile_name or "",
            "status": WhatsAppConversation.Status.ACTIVE,
            "current_step": WhatsAppConversation.Step.START,
            "context": {},
            "last_inbound_at": now,
            "expires_at": now + timedelta(
                hours=CONVERSATION_EXPIRY_HOURS
            ),
        },
    )

    if not created and conversation.status != WhatsAppConversation.Status.ACTIVE:
        conversation.status = WhatsAppConversation.Status.ACTIVE
        conversation.current_step = WhatsAppConversation.Step.START
        conversation.context = {}
        conversation.order = None
        conversation.completed_at = None

    conversation.profile_name = profile_name or conversation.profile_name
    conversation.last_inbound_at = now
    conversation.expires_at = now + timedelta(
        hours=CONVERSATION_EXPIRY_HOURS
    )

    conversation.save()

    return conversation


def _send(conversation, message):
    """
    Send a free-form response within the WhatsApp customer-service window.

    A customer-initiated inbound message opens or refreshes this window.
    Approved templates are deliberately not sent by this service.
    """

    if not conversation.last_inbound_at:
        raise WhatsAppConversationError(
            "A customer-service messaging window is not available."
        )

    age = timezone.now() - conversation.last_inbound_at

    if age.total_seconds() >= WHATSAPP_WINDOW_HOURS * 60 * 60:
        raise WhatsAppConversationError(
            "The WhatsApp customer-service window has expired."
        )

    result = send_text_message(
        integration=conversation.integration,
        recipient=conversation.customer_phone,
        message=message,
    )

    conversation.last_outbound_at = timezone.now()
    conversation.save(
        update_fields=["last_outbound_at", "updated_at"]
    )

    return result


def _show_categories(integration):
    categories = _get_categories(integration)

    if not categories:
        return (
            "Our menu is currently unavailable. "
            "Please contact the restaurant for assistance."
        )

    lines = [
        "Welcome to our WhatsApp ordering service.",
        "",
        "Please choose a menu category:",
        "",
    ]

    for index, category in enumerate(categories, start=1):
        lines.append(f"{index}. {category.name}")

    lines.extend([
        "",
        "Reply with the category number.",
    ])

    return "\n".join(lines)


def _show_items(integration, category):
    items = _get_menu_items(integration, category)
    available_items = []

    for item in items:
        price = _get_branch_price(item, integration.branch)

        if price is not None:
            available_items.append((item, price))

    if not available_items:
        return (
            f"There are currently no available items in {category.name}.\n\n"
            "Reply 0 to choose another category."
        )

    lines = [
        category.name,
        "",
    ]

    for index, (item, price) in enumerate(available_items, start=1):
        lines.append(
            f"{index}. {item.name} — "
            f"{integration.organization.currency} {price:.2f}"
        )

    lines.extend([
        "",
        "Reply with the item number.",
        "Reply 0 to return to categories.",
    ])

    return "\n".join(lines)


def _show_modifier_group(group, options):
    lines = [
        f"Choose options for: {group.name}",
        "",
    ]

    is_fixed_price = group.pricing_type == "FIXED_PRICE"

    for index, option in enumerate(options, start=1):
        price = _money(option.price_adjustment)

        if is_fixed_price:
            lines.append(
                f"{index}. {option.name} (GH₵ {price:.2f})"
            )
        else:
            lines.append(
                f"{index}. {option.name} (+GH₵ {price:.2f})"
            )

    lines.extend([
        "",
        f"Minimum selections: {group.min_selections}",
        f"Maximum selections: {group.max_selections}",
        "",
        (
            "Reply with one option number."
            if is_fixed_price
            else "Reply with the option number(s), separated by commas."
        ),
    ])

    if group.min_selections == 0:
        lines.append("Reply 0 for no selection.")

    return "\n".join(lines)


def _get_cart_item_data(conversation, cart_item):
    try:
        menu_item = MenuItem.objects.get(
            pk=cart_item["menu_item_id"],
            organization=conversation.integration.organization,
            is_active=True,
            category__is_active=True,
        )

        quantity = int(cart_item["quantity"])
        if not 1 <= quantity <= MAX_ITEM_QUANTITY:
            raise ValueError("Invalid quantity.")

        is_drink = _is_drink(menu_item)
        package_size = "" if is_drink else str(
            cart_item.get("package_size") or "SINGLE"
        ).strip().upper()

        if is_drink:
            unit_price = _get_branch_price(
                menu_item,
                conversation.integration.branch,
            )
        else:
            unit_price = _get_package_price(
                menu_item,
                conversation.integration.branch,
                package_size,
            )

        if unit_price is None:
            raise WhatsAppConversationError(
                f"{menu_item.name} or its selected price is unavailable."
            )

        modifier_option_ids = cart_item.get("modifier_option_ids", [])
        if not isinstance(modifier_option_ids, list):
            raise ValueError("Invalid modifier selections.")

        groups = _get_modifier_groups(menu_item)
        allowed_group_ids = {
            relation.modifier_group_id for relation in groups
        }

        selected_options = list(
            ModifierOption.objects.filter(
                pk__in=modifier_option_ids,
                is_available=True,
                modifier_group__is_active=True,
                modifier_group__organization=menu_item.organization,
                modifier_group_id__in=allowed_group_ids,
            ).select_related("modifier_group")
        )

        if len(selected_options) != len(set(modifier_option_ids)):
            raise WhatsAppConversationError(
                f"Some selected options for {menu_item.name} "
                "are no longer available."
            )

        selections_by_group = {}
        for option in selected_options:
            selections_by_group.setdefault(
                option.modifier_group_id, []
            ).append(option)

        for relation in groups:
            group = relation.modifier_group
            selected = selections_by_group.get(group.pk, [])
            if not (
                group.min_selections
                <= len(selected)
                <= group.max_selections
            ):
                raise WhatsAppConversationError(
                    f"Please review your selections for {group.name}."
                )

        modifier_total = sum(
            (
                _money(option.price_adjustment)
                for option in selected_options
            ),
            Decimal("0.00"),
        )

        return {
            "menu_item": menu_item,
            "quantity": quantity,
            "package_size": package_size,
            "unit_price": unit_price,
            "modifier_total": modifier_total,
            "total": (
                (unit_price + modifier_total) * quantity
            ).quantize(Decimal("0.01")),
        }

    except WhatsAppConversationError:
        raise
    except (
        MenuItem.DoesNotExist,
        KeyError,
        TypeError,
        ValueError,
    ) as exc:
        raise WhatsAppConversationError(
            "Your cart contains an item or selection that is no longer "
            "available. Please review your order and try again."
        ) from exc


def _cart_total(conversation):
    total = Decimal("0.00")

    for cart_item in conversation.context.get("cart", []):
        item_data = _get_cart_item_data(
            conversation,
            cart_item,
        )
        total += item_data["total"]

    return total.quantize(Decimal("0.01"))


def _show_cart(conversation):
    cart = conversation.context.get("cart", [])

    if not cart:
        return (
            "Your cart is empty.\n\n"
            "Reply 1 to browse the menu."
        )

    lines = [
        "Your order:",
        "",
    ]

    for index, cart_item in enumerate(cart, start=1):
        item_data = _get_cart_item_data(
            conversation,
            cart_item,
        )

        package_label = (
            f" ({item_data['package_size'].title()})"
            if item_data["package_size"]
            else ""
        )
        lines.append(
            f"{index}. {item_data['menu_item'].name}{package_label} "
            f"x {item_data['quantity']}"
        )

    total = _cart_total(conversation)

    lines.extend([
        "",
        f"Estimated total: "
        f"{conversation.integration.organization.currency} {total:.2f}",
        "",
        "1. Add more items",
        "2. Continue to checkout",
        "3. Clear cart",
    ])

    return "\n".join(lines)


def _parse_selection(value, maximum):
    try:
        selections = [
            int(part.strip())
            for part in value.split(",")
        ]
    except (AttributeError, TypeError, ValueError):
        return None

    if not selections:
        return None

    if len(selections) != len(set(selections)):
        return None

    if any(number < 1 or number > maximum for number in selections):
        return None

    return selections



def _is_drink(menu_item):
    return (
        menu_item.category.name.strip().casefold()
        == "drinks & beverages"
    )


def _get_package_price(menu_item, branch, package_size):
    price_fields = {
        "SINGLE": "single_price",
        "MEDIUM": "medium_price",
        "FAMILY": "family_price",
    }

    if package_size not in price_fields:
        raise WhatsAppConversationError("Invalid package selection.")

    branch_item = BranchMenuItem.objects.filter(
        branch=branch,
        menu_item=menu_item,
    ).first()

    if branch_item:
        if not branch_item.is_available:
            return None
        price = branch_item.effective_package_price(package_size)
    else:
        price = getattr(menu_item, price_fields[package_size])

    price = _money(price)
    return price if price > Decimal("0.00") else None


def _continue_item_configuration(conversation, menu_item):
    groups = _get_modifier_groups(menu_item)
    conversation.context["modifier_group_index"] = 0

    if groups:
        conversation.current_step = WhatsAppConversation.Step.MODIFIERS
        conversation.save()

        options = _get_available_options(groups[0].modifier_group)

        if not options and groups[0].modifier_group.min_selections > 0:
            return (
                f"{groups[0].modifier_group.name} currently has no "
                "available options. Please contact the restaurant."
            )

        return _show_modifier_group(
            groups[0].modifier_group,
            options,
        )

    conversation.current_step = WhatsAppConversation.Step.QUANTITY
    conversation.save()

    return (
        f"How many {menu_item.name} would you like?\n\n"
        f"Enter a quantity between 1 and {MAX_ITEM_QUANTITY}."
    )


def _show_package_sizes(conversation, menu_item):
    currency = conversation.integration.organization.currency
    branch = conversation.integration.branch

    choices = [
        ("SINGLE", "Single"),
        ("MEDIUM", "Medium"),
        ("FAMILY", "Family"),
    ]

    lines = [
        f"Choose a package for {menu_item.name}:",
        "",
    ]
    available = 0

    for size, label in choices:
        price = _get_package_price(menu_item, branch, size)
        if price is None:
            lines.append(f"{label}: Price not configured")
            continue

        available += 1
        lines.append(f"{available}. {label} - {currency} {price:.2f}")

    if not available:
        return (
            f"{menu_item.name} does not have any package prices configured. "
            "Please contact the restaurant."
        )

    conversation.context["package_choices"] = [
        size
        for size, _ in choices
        if _get_package_price(menu_item, branch, size) is not None
    ]
    conversation.current_step = WhatsAppConversation.Step.PACKAGE_SIZE
    conversation.save()

    lines.extend(["", "Reply with the number of your chosen package."])
    return "\n".join(lines)


def _process_package_size(conversation, message):
    current_item = conversation.context.get("current_item", {})
    try:
        menu_item = MenuItem.objects.get(
            pk=current_item.get("menu_item_id"),
            organization=conversation.integration.organization,
            is_active=True,
            category__is_active=True,
        )
    except (MenuItem.DoesNotExist, TypeError, ValueError):
        conversation.current_step = WhatsAppConversation.Step.START
        conversation.context = {"cart": []}
        conversation.save()
        return _show_categories(conversation.integration)

    choices = conversation.context.get("package_choices", [])
    try:
        selection = int(message.strip())
        package_size = choices[selection - 1]
    except (AttributeError, TypeError, ValueError, IndexError):
        return "Invalid package selection. Reply with one of the listed numbers."

    price = _get_package_price(
        menu_item,
        conversation.integration.branch,
        package_size,
    )
    if price is None:
        return (
            "That package is currently unavailable. "
            "Please choose another package."
        )

    current_item["package_size"] = package_size
    conversation.context["current_item"] = current_item
    conversation.context.pop("package_choices", None)
    conversation.save()

    return _continue_item_configuration(conversation, menu_item)

def _begin_item_selection(conversation, menu_item):
    conversation.context["current_item"] = {
        "menu_item_id": menu_item.pk,
        "modifier_option_ids": [],
        "package_size": "" if _is_drink(menu_item) else None,
    }
    conversation.context.pop("package_choices", None)
    conversation.context["modifier_group_index"] = 0

    if _is_drink(menu_item):
        return _continue_item_configuration(conversation, menu_item)

    return _show_package_sizes(conversation, menu_item)


def _process_modifier_selection(conversation, message):
    current_item = conversation.context.get("current_item", {})
    menu_item_id = current_item.get("menu_item_id")

    try:
        menu_item = MenuItem.objects.get(
            pk=menu_item_id,
            organization=conversation.integration.organization,
            is_active=True,
            category__is_active=True,
        )
    except (MenuItem.DoesNotExist, TypeError, ValueError):
        conversation.current_step = WhatsAppConversation.Step.START
        conversation.context = {"cart": []}
        conversation.save()

        return (
            "That menu item is no longer available. Please start again.\n\n"
            + _show_categories(conversation.integration)
        )

    groups = _get_modifier_groups(menu_item)

    try:
        group_index = int(
            conversation.context.get("modifier_group_index", 0)
        )
    except (TypeError, ValueError):
        group_index = 0

    if group_index < 0 or group_index >= len(groups):
        conversation.current_step = WhatsAppConversation.Step.QUANTITY
        conversation.save()

        return (
            f"How many {menu_item.name} would you like?\n\n"
            f"Enter a quantity between 1 and {MAX_ITEM_QUANTITY}."
        )

    group = groups[group_index].modifier_group
    options = _get_available_options(group)

    if not options and group.min_selections > 0:
        return (
            f"{group.name} currently has no available options. "
            "Please contact the restaurant."
        )

    if message.strip() == "0" and group.min_selections == 0:
        selected_options = []

    else:
        selections = _parse_selection(
            message,
            len(options),
        )

        if selections is None:
            return (
                "Invalid selection. Please reply with the option "
                "number(s), separated by commas."
            )

        if not (
            group.min_selections
            <= len(selections)
            <= group.max_selections
        ):
            return (
                f"Please select between {group.min_selections} and "
                f"{group.max_selections} option(s)."
            )

        selected_options = [
            options[index - 1].pk
            for index in selections
        ]

    current_item.setdefault("modifier_option_ids", []).extend(
        selected_options
    )

    conversation.context["current_item"] = current_item
    conversation.context["modifier_group_index"] = group_index + 1

    if group_index + 1 < len(groups):
        next_group = groups[group_index + 1].modifier_group
        next_options = _get_available_options(next_group)

        conversation.save()

        if not next_options and next_group.min_selections > 0:
            return (
                f"{next_group.name} currently has no available options. "
                "Please contact the restaurant."
            )

        return _show_modifier_group(
            next_group,
            next_options,
        )

    conversation.current_step = WhatsAppConversation.Step.QUANTITY
    conversation.save()

    return (
        f"How many {menu_item.name} would you like?\n\n"
        f"Enter a quantity between 1 and {MAX_ITEM_QUANTITY}."
    )


def _process_quantity(conversation, message):
    try:
        quantity = int(message.strip())
    except (AttributeError, TypeError, ValueError):
        quantity = 0

    if not 1 <= quantity <= MAX_ITEM_QUANTITY:
        return (
            f"Enter a valid quantity between 1 and "
            f"{MAX_ITEM_QUANTITY}."
        )

    current_item = conversation.context.get("current_item", {})

    if not current_item.get("menu_item_id"):
        conversation.current_step = WhatsAppConversation.Step.START
        conversation.context = {"cart": []}
        conversation.save()

        return _show_categories(conversation.integration)

    cart = conversation.context.setdefault("cart", [])

    cart.append({
        "menu_item_id": current_item["menu_item_id"],
        "package_size": current_item.get("package_size") or "",
        "quantity": quantity,
        "modifier_option_ids": current_item.get(
            "modifier_option_ids",
            [],
        ),
    })

    conversation.context.pop("current_item", None)
    conversation.context.pop("modifier_group_index", None)
    conversation.current_step = WhatsAppConversation.Step.CART
    conversation.save()

    return _show_cart(conversation)


def _process_checkout(conversation, message):
    selection = message.strip()

    if selection == "1":
        conversation.current_step = WhatsAppConversation.Step.START
        conversation.save()

        return _show_categories(conversation.integration)

    if selection == "3":
        conversation.context["cart"] = []
        conversation.context.pop("current_item", None)
        conversation.context.pop("modifier_group_index", None)
        conversation.current_step = WhatsAppConversation.Step.START
        conversation.save()

        return (
            "Your cart has been cleared.\n\n"
            + _show_categories(conversation.integration)
        )

    if selection == "2":
        if not conversation.context.get("cart"):
            return "Your cart is empty. Add an item before checkout."

        conversation.current_step = WhatsAppConversation.Step.ORDER_TYPE
        conversation.save()

        return (
            "How would you like to receive your order?\n\n"
            "1. Takeaway\n"
            "2. Delivery\n"
            "3. Dine-in"
        )

    return "Reply 1, 2, or 3."


def _process_order_type(conversation, message):
    choices = {
        "1": Order.OrderType.TAKEAWAY,
        "2": Order.OrderType.DELIVERY,
        "3": Order.OrderType.DINE_IN,
    }

    order_type = choices.get(message.strip())

    if not order_type:
        return (
            "Choose 1 for takeaway, 2 for delivery, or 3 for dine-in."
        )

    conversation.context["order_type"] = order_type
    conversation.current_step = WhatsAppConversation.Step.CUSTOMER_DETAILS
    conversation.save()

    return "Please enter the name for this order."


def _process_customer_details(conversation, message):
    name = message.strip()

    if not name or len(name) > 180:
        return "Please enter a valid name of no more than 180 characters."

    conversation.context["customer_name"] = name

    order_type = conversation.context.get("order_type")

    if order_type == Order.OrderType.DELIVERY:
        conversation.current_step = WhatsAppConversation.Step.DELIVERY_ADDRESS
        conversation.save()

        return "Please enter your complete delivery address."

    if order_type == Order.OrderType.DINE_IN:
        conversation.current_step = WhatsAppConversation.Step.TABLE_NUMBER
        conversation.save()

        return "Please enter your table number."

    conversation.current_step = WhatsAppConversation.Step.CONFIRMATION
    conversation.save()

    return _confirmation_message(conversation)


def _confirmation_message(conversation):
    total = _cart_total(conversation)
    currency = conversation.integration.organization.currency

    lines = [
        "Please confirm your order:",
        "",
        f"Name: {conversation.context.get('customer_name', '')}",
        f"Order type: {conversation.context.get('order_type', '')}",
        f"Total: {currency} {total:.2f}",
        "",
        "1. Confirm order",
        "2. Cancel order",
    ]

    if conversation.context.get("delivery_address"):
        lines.insert(
            3,
            f"Address: {conversation.context['delivery_address']}",
        )

    if conversation.context.get("table_number"):
        lines.insert(
            3,
            f"Table: {conversation.context['table_number']}",
        )

    return "\n".join(lines)


def _is_cancellation_request(message):
    """Recognize explicit natural-language cancellation commands."""

    normalized = re.sub(
        r"[^a-z0-9\s']+",
        " ",
        str(message or "").lower(),
    )
    normalized = " ".join(normalized.split())

    if re.search(r"\b(cancel|cancelled|canceled|cancellation|stop|abort)\b", normalized):
        return True

    return (
        normalized in {
            "never mind",
            "nevermind",
            "changed my mind",
            "i changed my mind",
            "forget it",
            "do not order",
            "don't order",
        }
        or normalized.startswith(("never mind ", "nevermind ", "forget it "))
        or "changed my mind" in normalized
    )


def _cancel_unsubmitted_conversation(conversation):
    """Cancel a cart or checkout before an Order record exists."""

    conversation.status = WhatsAppConversation.Status.CANCELLED
    conversation.current_step = WhatsAppConversation.Step.COMPLETED
    conversation.context = {"cart": []}
    conversation.completed_at = timezone.now()
    conversation.save()

    return (
        "Your order request has been cancelled. Your cart has been cleared "
        "and no order was placed. You can message us again whenever you are ready."
    )


def _process_customer_cancellation(conversation):
    """Cancel a pending WhatsApp order or create a staff intervention alert."""

    if not conversation.order_id:
        return _cancel_unsubmitted_conversation(conversation)

    try:
        result = order_services.request_whatsapp_customer_cancellation(
            order_id=conversation.order_id,
            organization_id=conversation.integration.organization_id,
            branch_id=conversation.integration.branch_id,
            customer_phone=conversation.customer_phone,
        )
    except order_services.OrderServiceError:
        return (
            "We could not verify the order for cancellation. "
            "Please contact the restaurant directly for assistance."
        )

    order = result["order"]
    outcome = result["outcome"]

    conversation.current_step = WhatsAppConversation.Step.COMPLETED
    conversation.context = {"cart": []}
    conversation.completed_at = timezone.now()

    if outcome == "CANCELLED":
        conversation.status = WhatsAppConversation.Status.CANCELLED
        reply = (
            f"Order {order.order_number} has been cancelled successfully. "
            "You can message us again whenever you are ready."
        )
    elif outcome == "STAFF_NOTIFIED":
        conversation.status = WhatsAppConversation.Status.COMPLETED
        reply = (
            f"Order {order.order_number} has already been "
            f"{order.get_status_display().lower()}. It cannot be cancelled "
            "automatically at this stage. I have sent your cancellation "
            "request to the restaurant team for staff review. "
            "They will contact you."
        )
    elif outcome == "ALREADY_CANCELLED":
        conversation.status = WhatsAppConversation.Status.CANCELLED
        reply = (
            f"Order {order.order_number} has already been cancelled. "
            "You can message us again whenever you are ready."
        )
    else:
        conversation.status = WhatsAppConversation.Status.COMPLETED
        reply = (
            f"Order {order.order_number} is already "
            f"{order.get_status_display().lower()} and can no longer "
            "be cancelled."
        )

    conversation.save()
    return reply


def _process_confirmation(conversation, message):
    selection = message.strip()

    if selection == "2":
        return _cancel_unsubmitted_conversation(conversation)

    if selection != "1":
        return "Reply 1 to confirm your order or 2 to cancel."

    cart = conversation.context.get("cart", [])

    if not cart:
        return "Your cart is empty. The order cannot be submitted."

    if not conversation.context.get("customer_name"):
        return "Your order is missing a customer name. Please start again."

    order_type = conversation.context.get("order_type")

    if order_type not in Order.OrderType.values:
        return "Your order type is invalid. Please start your order again."

    if (
        order_type == Order.OrderType.DELIVERY
        and not conversation.context.get("delivery_address")
    ):
        return "A delivery address is required. Please start checkout again."

    if (
        order_type == Order.OrderType.DINE_IN
        and not conversation.context.get("table_number")
    ):
        return "A table number is required. Please start checkout again."

    idempotency_key = conversation.context.get("idempotency_key")

    if not idempotency_key:
        idempotency_key = (
            f"wa-{conversation.pk}-{uuid.uuid4().hex}"
        )
        conversation.context["idempotency_key"] = idempotency_key
        conversation.save(
            update_fields=["context", "updated_at"]
        )

    order_items = [
        {
            "menu_item_id": item["menu_item_id"],
            "quantity": item["quantity"],
            "package_size": item.get("package_size", ""),
            "modifier_option_ids": item.get(
                "modifier_option_ids",
                [],
            ),
        }
        for item in cart
    ]

    try:
        with transaction.atomic():
            order = order_services.create_order(
                organization_id=conversation.integration.organization_id,
                branch_id=conversation.integration.branch_id,
                channel=Order.Channel.WHATSAPP,
                order_type=order_type,
                items=order_items,
                idempotency_key=idempotency_key,
                customer_name=conversation.context["customer_name"],
                customer_phone=conversation.customer_phone,
                delivery_address=conversation.context.get(
                    "delivery_address",
                    "",
                ),
                table_number=conversation.context.get(
                    "table_number",
                    "",
                ),
                notes="Order placed through WhatsApp.",
                created_by=None,
                external_reference=f"WA-{conversation.pk}",
            )

            conversation.order = order
            conversation.status = WhatsAppConversation.Status.COMPLETED
            conversation.current_step = WhatsAppConversation.Step.COMPLETED
            conversation.completed_at = timezone.now()
            conversation.save()

    except order_services.OrderServiceError as exc:
        return (
            "We could not submit your order because: "
            f"{exc}\n\n"
            "Please review your selections or contact the restaurant."
        )

    return (
        "Your order has been submitted successfully.\n\n"
        f"Order number: {order.order_number}\n"
        f"Total: {order.currency} {order.total_amount:.2f}\n"
        f"Status: {order.get_status_display()}\n\n"
        "The restaurant will contact you with updates."
    )


def _process_message(conversation, message):
    step = conversation.current_step

    if step == WhatsAppConversation.Step.START:
        conversation.current_step = WhatsAppConversation.Step.CATEGORY
        conversation.save()

        return _show_categories(conversation.integration)

    if step == WhatsAppConversation.Step.CATEGORY:
        categories = _get_categories(conversation.integration)

        if message.strip() == "0":
            return _show_categories(conversation.integration)

        try:
            index = int(message.strip()) - 1

            if index < 0:
                raise IndexError

            category = categories[index]

        except (ValueError, IndexError):
            return "Please reply with a valid category number."

        conversation.context["category_id"] = category.pk
        conversation.current_step = WhatsAppConversation.Step.MENU_ITEM
        conversation.save()

        return _show_items(
            conversation.integration,
            category,
        )

    if step == WhatsAppConversation.Step.MENU_ITEM:
        category_id = conversation.context.get("category_id")

        try:
            category = MenuCategory.objects.get(
                pk=category_id,
                organization=conversation.integration.organization,
                is_active=True,
            )
        except (
            MenuCategory.DoesNotExist,
            TypeError,
            ValueError,
        ):
            conversation.current_step = WhatsAppConversation.Step.START
            conversation.context = {"cart": []}
            conversation.save()

            return _show_categories(conversation.integration)

        if message.strip() == "0":
            conversation.current_step = WhatsAppConversation.Step.CATEGORY
            conversation.save()

            return _show_categories(conversation.integration)

        items = _get_menu_items(
            conversation.integration,
            category,
        )

        available_items = [
            item
            for item in items
            if _get_branch_price(
                item,
                conversation.integration.branch,
            ) is not None
        ]

        try:
            index = int(message.strip()) - 1

            if index < 0:
                raise IndexError

            menu_item = available_items[index]

        except (ValueError, IndexError):
            return "Please reply with a valid menu item number."

        return _begin_item_selection(
            conversation,
            menu_item,
        )

    if step == WhatsAppConversation.Step.PACKAGE_SIZE:
        return _process_package_size(
            conversation,
            message,
        )

    if step == WhatsAppConversation.Step.MODIFIERS:
        return _process_modifier_selection(
            conversation,
            message,
        )

    if step == WhatsAppConversation.Step.QUANTITY:
        return _process_quantity(
            conversation,
            message,
        )

    if step == WhatsAppConversation.Step.CART:
        return _process_checkout(
            conversation,
            message,
        )

    if step == WhatsAppConversation.Step.ORDER_TYPE:
        return _process_order_type(
            conversation,
            message,
        )

    if step == WhatsAppConversation.Step.CUSTOMER_DETAILS:
        return _process_customer_details(
            conversation,
            message,
        )

    if step == WhatsAppConversation.Step.DELIVERY_ADDRESS:
        address = message.strip()

        if not address or len(address) > 2000:
            return "Please enter a valid delivery address."

        conversation.context["delivery_address"] = address
        conversation.current_step = WhatsAppConversation.Step.CONFIRMATION
        conversation.save()

        return _confirmation_message(conversation)

    if step == WhatsAppConversation.Step.TABLE_NUMBER:
        table_number = message.strip()

        if not table_number or len(table_number) > 30:
            return "Please enter a valid table number."

        conversation.context["table_number"] = table_number
        conversation.current_step = WhatsAppConversation.Step.CONFIRMATION
        conversation.save()

        return _confirmation_message(conversation)

    if step == WhatsAppConversation.Step.CONFIRMATION:
        return _process_confirmation(
            conversation,
            message,
        )

    if step == WhatsAppConversation.Step.COMPLETED:
        conversation.current_step = WhatsAppConversation.Step.START
        conversation.status = WhatsAppConversation.Status.ACTIVE
        conversation.context = {}
        conversation.order = None
        conversation.completed_at = None
        conversation.save()

        return _show_categories(conversation.integration)

    conversation.current_step = WhatsAppConversation.Step.START
    conversation.context = {"cart": []}
    conversation.save()

    return _show_categories(conversation.integration)


def process_incoming_message(
    *,
    integration,
    sender_phone,
    message_text,
    profile_name="",
    inbound_message=None,
):
    """
    Process one newly stored inbound WhatsApp message.

    Conversation/order changes and the corresponding outbound queue record
    are committed together. Duplicate Meta message IDs must be claimed by
    the webhook dispatcher before this function is called.
    """

    if not message_text or not str(message_text).strip():
        return None

    sender_phone = str(sender_phone).strip()
    if not sender_phone:
        return None

    clean_text = str(message_text).strip()
    now = timezone.now()
    send_directly = False
    reply = None

    with transaction.atomic():
        conversation = (
            WhatsAppConversation.objects
            .select_for_update()
            .filter(
                integration=integration,
                customer_phone=sender_phone,
            )
            .first()
        )

        if conversation is None:
            conversation = _get_conversation(
                integration,
                sender_phone,
                profile_name,
            )

        cancellation_action = _is_cancellation_request(clean_text)

        if (
            not cancellation_action
            and conversation.current_step == WhatsAppConversation.Step.CONFIRMATION
            and clean_text == "2"
        ):
            cancellation_action = True

        # Preserve the linked order until a cancellation request has been
        # evaluated. A completed conversation may still have a cancellable
        # pending order or an order requiring staff intervention.
        if (
            conversation.status != WhatsAppConversation.Status.ACTIVE
            and not cancellation_action
        ):
            conversation.status = WhatsAppConversation.Status.ACTIVE
            conversation.current_step = WhatsAppConversation.Step.START
            conversation.context = {}
            conversation.order = None
            conversation.completed_at = None

        conversation.profile_name = (
            profile_name or conversation.profile_name
        )
        conversation.last_inbound_at = now
        conversation.expires_at = now + timedelta(
            hours=CONVERSATION_EXPIRY_HOURS
        )
        conversation.save()

        if cancellation_action:
            reply = _process_customer_cancellation(conversation)

            # Suppress only replies that have not yet been claimed by a
            # delivery worker. A PROCESSING message may already be in flight.
            if inbound_message is not None:
                WhatsAppOutboundMessage.objects.filter(
                    integration=integration,
                    recipient=sender_phone,
                    status=WhatsAppOutboundMessage.Status.QUEUED,
                    inbound_message__sender_phone=sender_phone,
                    inbound_message_id__lt=inbound_message.pk,
                ).update(
                    status=WhatsAppOutboundMessage.Status.SUPPRESSED,
                    last_error=(
                        "Suppressed because the customer cancelled "
                        "the conversation before delivery."
                    ),
                )
        else:
            reply = _process_message(
                conversation,
                clean_text,
            )

        if reply and inbound_message is not None:
            WhatsAppOutboundMessage.objects.get_or_create(
                inbound_message=inbound_message,
                defaults={
                    "integration": integration,
                    "recipient": sender_phone,
                    "message": reply.strip(),
                    "status": WhatsAppOutboundMessage.Status.QUEUED,
                },
            )
        elif reply:
            send_directly = True

    if send_directly and reply:
        # Preserve the existing direct service-call behaviour used by
        # internal callers and tests. Webhook replies always use the outbox.
        _send(conversation, reply)

    return conversation
