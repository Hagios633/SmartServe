
import json
import uuid

from django.core import signing
from django.core.exceptions import ValidationError
from django.db.models import Prefetch
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from apps.menu.models import (
    BranchMenuItem,
    MenuItem,
    MenuItemModifierGroup,
    ModifierOption,
)
from apps.orders.models import Order
from apps.orders.services import OrderServiceError, create_order
from apps.restaurants.models import Branch

from apps.platform_admin.access import get_organization_access_issue


QR_CONFIRMATION_SALT = "smartserve.qr.order.confirmation"
QR_CONFIRMATION_MAX_AGE = 60 * 60 * 24

VALID_PACKAGE_SIZES = {"SINGLE", "MEDIUM", "FAMILY"}


def _get_public_branch(public_order_token):
    """
    Find an active branch by its public QR token.

    Subscription and organization restrictions are handled separately
    so customers receive the appropriate restriction page.
    """

    branch = get_object_or_404(
        Branch.objects.select_related("organization"),
        public_order_token=public_order_token,
        is_active=True,
    )

    # Check archival explicitly before subscription restrictions.
    if branch.organization.is_archived:
        raise Http404("This restaurant is not available.")

    return branch


def _get_public_menu(branch):
    available_options = ModifierOption.objects.filter(
        is_available=True,
    ).order_by("sort_order", "name")

    active_assignments = (
        MenuItemModifierGroup.objects
        .filter(
            modifier_group__is_active=True,
            modifier_group__pricing_type="ADD_ON",
        )
        .select_related("modifier_group")
        .order_by("sort_order", "modifier_group__name")
        .prefetch_related(
            Prefetch(
                "modifier_group__options",
                queryset=available_options,
            )
        )
    )

    items = list(
        MenuItem.objects.filter(
            organization_id=branch.organization_id,
            category__is_active=True,
            is_active=True,
        )
        .select_related("category")
        .prefetch_related(
            Prefetch(
                "modifier_assignments",
                queryset=active_assignments,
            )
        )
        .order_by("category__sort_order", "sort_order", "name")
    )

    branch_items = {
        record.menu_item_id: record
        for record in BranchMenuItem.objects.filter(
            branch=branch,
            menu_item_id__in=[item.pk for item in items],
        )
    }

    public_items = []

    for item in items:
        branch_record = branch_items.get(item.pk)

        # Keep unavailable branch items visible on the public menu.
        # Without a branch record, the item is available by default.
        item.qr_is_available = (
            branch_record.is_available
            if branch_record
            else True
        )

        # Resolve all three prices using branch-specific overrides.
        if branch_record:
            item.qr_single_price = (
                branch_record.effective_package_price("SINGLE")
            )
            item.qr_medium_price = (
                branch_record.effective_package_price("MEDIUM")
            )
            item.qr_family_price = (
                branch_record.effective_package_price("FAMILY")
            )
        else:
            item.qr_single_price = item.single_price
            item.qr_medium_price = item.medium_price
            item.qr_family_price = item.family_price

        # Retain legacy single-price compatibility.
        item.qr_price = item.qr_single_price

        # Package sizes are predefined, not modifier groups.
        # Only optional add-on groups are displayed to customers.
        item.qr_modifier_groups = [
            assignment.modifier_group
            for assignment in item.modifier_assignments.all()
        ]

        public_items.append(item)

    return public_items


def _render_public_menu(
    request,
    branch,
    items,
    *,
    error="",
    idempotency_key=None,
    form_data=None,
):
    menu_data = []

    for item in items:
        groups = []

        for group in item.qr_modifier_groups:
            options = [
                {
                    "id": option.pk,
                    "name": option.name,
                    "description": option.description,
                    "price": str(option.price_adjustment),
                }
                for option in group.options.all()
            ]

            groups.append({
                "id": group.pk,
                "name": group.name,
                "description": group.description,
                "min": group.min_selections,
                "max": group.max_selections,
                "pricing_type": group.pricing_type,
                "options": options,
            })

        menu_data.append({
            "id": item.pk,
            "name": item.name,
            "description": item.description,
            "category": item.category.name,
            "price": str(item.qr_single_price),
            "single_price": str(item.qr_single_price),
            "medium_price": str(item.qr_medium_price),
            "family_price": str(item.qr_family_price),
            "image_url": item.image_url,
            "preparation_time_minutes": item.preparation_time_minutes,
            "modifier_groups": groups,
        })

    context = {
        "branch": branch,
        "organization": branch.organization,
        "items": items,
        "menu_data": menu_data,
        "error": error,
        "idempotency_key": idempotency_key or uuid.uuid4().hex,
        "form_data": form_data or {},
    }

    return render(
        request,
        "orders/public_menu.html",
        context,
    )


def qr_menu(request, public_order_token):
    branch = _get_public_branch(public_order_token)

    # A direct ordering URL must enforce the same subscription restrictions
    # as the public restaurant directory and QR image endpoint.
    issue = get_organization_access_issue(branch.organization)
    if issue:
        return render(
            request,
            "orders/subscription_restricted.html",
            {
                "branch": branch,
                "organization": branch.organization,
                "issue": issue,
            },
            status=403,
        )

    items = _get_public_menu(branch)

    if request.method == "GET":
        return _render_public_menu(request, branch, items)

    idempotency_key = request.POST.get(
        "idempotency_key",
        "",
    ).strip()

    try:
        parsed_key = uuid.UUID(idempotency_key)

        if parsed_key.hex != idempotency_key.lower():
            raise ValueError("Invalid idempotency key.")

    except (ValueError, AttributeError):
        return _render_public_menu(
            request,
            branch,
            items,
            error="Your ordering session expired. Please try again.",
            idempotency_key=uuid.uuid4().hex,
        )

    form_data = {
        "order_type": request.POST.get(
            "order_type",
            "TAKEAWAY",
        ),
        "customer_name": request.POST.get(
            "customer_name",
            "",
        ).strip(),
        "customer_phone": request.POST.get(
            "customer_phone",
            "",
        ).strip(),
        "customer_email": request.POST.get(
            "customer_email",
            "",
        ).strip(),
        "table_number": request.POST.get(
            "table_number",
            "",
        ).strip(),
        "delivery_address": request.POST.get(
            "delivery_address",
            "",
        ).strip(),
        "delivery_notes": request.POST.get(
            "delivery_notes",
            "",
        ).strip(),
        "notes": request.POST.get(
            "notes",
            "",
        ).strip(),
    }

    if not form_data["customer_name"]:
        error = "Please enter your name."

    elif len(form_data["customer_name"]) > 150:
        error = "Your name is too long."

    elif not form_data["customer_phone"]:
        error = "Please enter your phone number."

    elif len(form_data["customer_phone"]) > 30:
        error = "Your phone number is too long."

    elif form_data["order_type"] not in {
        Order.OrderType.DINE_IN,
        Order.OrderType.TAKEAWAY,
        Order.OrderType.DELIVERY,
    }:
        error = "Please select a valid order type."

    elif (
        form_data["order_type"] == Order.OrderType.DINE_IN
        and not form_data["table_number"]
    ):
        error = "Please enter your table number."

    elif (
        form_data["order_type"] == Order.OrderType.DELIVERY
        and not form_data["delivery_address"]
    ):
        error = "Please enter your delivery address."

    elif len(form_data["delivery_address"]) > 2000:
        error = "The delivery address is too long."

    else:
        error = ""

    if error:
        return _render_public_menu(
            request,
            branch,
            items,
            error=error,
            idempotency_key=idempotency_key,
            form_data=form_data,
        )

    try:
        cart = json.loads(request.POST.get("cart", ""))

        if not isinstance(cart, list) or not cart or len(cart) > 50:
            raise ValueError(
                "Your cart is empty or contains too many items."
            )

        for line in cart:
            if not isinstance(line, dict):
                raise ValueError(
                    "Your cart contains an invalid item."
                )

            modifier_ids = line.get("modifier_option_ids", [])

            if not isinstance(modifier_ids, list):
                raise ValueError("Invalid modifier selection.")

            if len(modifier_ids) > 50:
                raise ValueError("Too many modifiers were selected.")

            # Backward compatibility: older carts without package_size
            # automatically use the Single package.
            package_size = str(
                line.get("package_size") or "SINGLE"
            ).strip().upper()

            if package_size not in VALID_PACKAGE_SIZES:
                raise ValueError(
                    "Please select a valid package size for every item."
                )

            line["package_size"] = package_size

            line["special_instructions"] = str(
                line.get("special_instructions", "")
            )[:2000]

        order = create_order(
            organization_id=branch.organization_id,
            branch_id=branch.pk,
            channel=Order.Channel.QR,
            order_type=form_data["order_type"],
            items=cart,
            idempotency_key=idempotency_key,
            customer_name=form_data["customer_name"],
            customer_phone=form_data["customer_phone"],
            customer_email=form_data["customer_email"],
            delivery_address=form_data["delivery_address"],
            delivery_notes=form_data["delivery_notes"],
            table_number=form_data["table_number"],
            notes=form_data["notes"],
            created_by=None,
        )

        confirmation_token = signing.dumps(
            {
                "order_id": order.pk,
                "branch_token": str(branch.public_order_token),
            },
            salt=QR_CONFIRMATION_SALT,
        )

        return redirect(
            reverse(
                "orders:qr_order_confirmation",
                kwargs={
                    "confirmation_token": confirmation_token,
                },
            )
        )

    except (
        ValueError,
        TypeError,
        json.JSONDecodeError,
        OrderServiceError,
        ValidationError,
    ) as exc:
        return _render_public_menu(
            request,
            branch,
            items,
            error=(
                str(exc)
                or "We could not place your order. Please try again."
            ),
            idempotency_key=idempotency_key,
            form_data=form_data,
        )


def qr_order_confirmation(request, confirmation_token):
    try:
        payload = signing.loads(
            confirmation_token,
            salt=QR_CONFIRMATION_SALT,
            max_age=QR_CONFIRMATION_MAX_AGE,
        )

    except signing.BadSignature:
        raise Http404(
            "This order confirmation link is invalid or has expired."
        )

    branch = _get_public_branch(payload.get("branch_token"))

    # Recheck access because the subscription or organization
    # may have been suspended after the order was placed.
    issue = get_organization_access_issue(branch.organization)

    if issue:
        return render(
            request,
            "orders/subscription_restricted.html",
            {
                "branch": branch,
                "organization": branch.organization,
                "issue": issue,
            },
            status=403,
        )

    order = get_object_or_404(
        Order.objects.select_related(
            "organization",
            "branch",
        ).prefetch_related(
            "items__selected_modifiers",
        ),
        pk=payload.get("order_id"),
        branch=branch,
        channel=Order.Channel.QR,
    )

    return render(
        request,
        "orders/public_order_confirmation.html",
        {
            "order": order,
            "branch": branch,
            "organization": branch.organization,
        },
    )
