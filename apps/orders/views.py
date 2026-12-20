import json
import uuid
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.menu.models import BranchMenuItem, MenuItem
from apps.orders import services
from apps.orders.models import Order, StaffNotification
from apps.restaurants.models import Branch, Membership, Organization

from .forms import POSCheckoutForm


POS_ROLES = {
    Membership.Role.OWNER,
    Membership.Role.ADMIN,
    Membership.Role.BRANCH_MANAGER,
    Membership.Role.CASHIER,
}

MANAGEMENT_ROLES = {
    Membership.Role.OWNER,
    Membership.Role.ADMIN,
}

KITCHEN_ROLES = {
    Membership.Role.OWNER,
    Membership.Role.ADMIN,
    Membership.Role.BRANCH_MANAGER,
    Membership.Role.KITCHEN_STAFF,
    Membership.Role.CASHIER,
    Membership.Role.DELIVERY_STAFF,
}


def _get_pos_access(user, organization_id):
    """Return the organization and only the active branches the user can access."""
    organization = get_object_or_404(Organization, pk=organization_id)

    memberships = Membership.objects.filter(
        user=user,
        organization=organization,
        is_active=True,
        role__in=POS_ROLES,
    ).select_related("branch")

    if not memberships.exists():
        raise PermissionDenied(
            "You do not have permission to access this POS."
        )

    can_access_all = memberships.filter(
        branch__isnull=True,
        role__in=MANAGEMENT_ROLES,
    ).exists()

    branches = Branch.objects.filter(
        organization=organization,
        is_active=True,
    )

    if not can_access_all:
        assigned_branch_ids = memberships.filter(
            branch__isnull=False,
        ).values_list("branch_id", flat=True)

        branches = branches.filter(pk__in=assigned_branch_ids)

    return organization, branches.order_by("name")


def _get_branch_menu(organization, branch):
    """
    Return available products with branch prices and active modifier choices.

    The Order Engine remains responsible for validating the selections and
    calculating the authoritative prices at checkout.
    """
    menu_items = MenuItem.objects.filter(
        organization=organization,
        is_active=True,
        category__is_active=True,
        category__organization=organization,
    ).select_related(
        "category",
    ).order_by(
        "category__sort_order",
        "sort_order",
        "name",
    )

    branch_records = {
        record.menu_item_id: record
        for record in BranchMenuItem.objects.filter(
            branch=branch,
            menu_item__organization=organization,
        )
    }

    available_items = []

    for item in menu_items:
        branch_record = branch_records.get(item.pk)

        if branch_record is not None and not branch_record.is_available:
            continue

        # POS display grouping only. Database categories remain unchanged.
        nigerian_menu_items = {
            "Nigerian Party Jollof",
            "Moi Moi",
            "Nigerian Pepper Soup",
            "Efo Riro & Swallow",
            "Egusi Soup & Pounded Yam",
        }

        if item.category.name == "Drinks & Beverages":
            item.pos_group = "DRINKS"
        elif (
            item.category.name == "Nigerian Meals"
            or item.name in nigerian_menu_items
        ):
            item.pos_group = "NIGERIAN"
        else:
            item.pos_group = "GHANAIAN"

        item.pos_price = (
            branch_record.branch_price
            if (
                branch_record is not None
                and branch_record.branch_price is not None
            )
            else item.price
        )

        if branch_record is not None:
            item.pos_single_price = branch_record.effective_package_price("SINGLE")
            item.pos_medium_price = branch_record.effective_package_price("MEDIUM")
            item.pos_family_price = branch_record.effective_package_price("FAMILY")
        else:
            item.pos_single_price = item.single_price
            item.pos_medium_price = item.medium_price
            item.pos_family_price = item.family_price

        assignments = item.modifier_assignments.filter(
            modifier_group__is_active=True,
            modifier_group__organization=organization,
        ).select_related(
            "modifier_group",
        ).prefetch_related(
            "modifier_group__options",
        )

        item.pos_modifier_groups = []

        for assignment in assignments:
            group = assignment.modifier_group

            options = list(
                group.options.filter(
                    is_available=True,
                ).order_by(
                    "sort_order",
                    "name",
                )
            )

            item.pos_modifier_groups.append({
                "id": group.pk,
                "name": group.name,
                "min_selections": group.min_selections,
                "max_selections": group.max_selections,
                "pricing_type": group.pricing_type,
                "options": options,
            })

        available_items.append(item)

    return available_items


def _service_error_message(error):
    if isinstance(error, ValidationError):
        if hasattr(error, "messages"):
            return " ".join(error.messages)

    return str(error)


def _pos_terminal_url(organization_id, branch_id=None):
    """Build the POS URL while safely preserving an accessible branch."""
    url = reverse(
        "orders:pos_terminal",
        kwargs={"organization_id": organization_id},
    )

    if branch_id:
        return f"{url}?{urlencode({'branch': branch_id})}"

    return url


def _kitchen_display_url(organization_id, branch_id=None):
    """Build the kitchen URL with branch selection in the query string."""
    url = reverse(
        "orders:kitchen_display",
        kwargs={"organization_id": organization_id},
    )

    if branch_id:
        return f"{url}?{urlencode({'branch': branch_id})}"

    return url


@login_required
def pos_terminal(request, organization_id):
    organization, branches = _get_pos_access(
        request.user,
        organization_id,
    )

    selected_branch = None
    branch_id = request.GET.get("branch")

    if branch_id:
        selected_branch = branches.filter(pk=branch_id).first()

        if selected_branch is None:
            raise PermissionDenied(
                "You do not have access to the selected branch."
            )

    elif branches.count() == 1:
        selected_branch = branches.first()

    form = POSCheckoutForm(
        branches=branches,
        initial={"branch": selected_branch},
    )

    menu_items = []

    if selected_branch:
        menu_items = _get_branch_menu(
            organization,
            selected_branch,
        )

    recent_orders = Order.objects.filter(
        organization=organization,
        channel=Order.Channel.POS,
        branch__in=branches,
    )

    if selected_branch:
        recent_orders = recent_orders.filter(
            branch=selected_branch,
        )

    recent_orders = recent_orders.select_related(
        "branch",
        "created_by",
    ).order_by(
        "-created_at",
    )[:10]

    context = {
        "organization": organization,
        "branches": branches,
        "selected_branch": selected_branch,
        "form": form,
        "menu_items": menu_items,
        "recent_orders": recent_orders,
        "checkout_idempotency_key": uuid.uuid4().hex,
    }

    return render(
        request,
        "orders/pos_terminal.html",
        context,
    )


@login_required
@require_POST
def pos_checkout(request, organization_id):
    organization, branches = _get_pos_access(
        request.user,
        organization_id,
    )

    submitted_branch_id = request.POST.get("branch")

    # Only preserve a branch in redirects if the current user can access it.
    redirect_branch = branches.filter(
        pk=submitted_branch_id,
    ).first() if submitted_branch_id else None

    terminal_url = _pos_terminal_url(
        organization.pk,
        redirect_branch.pk if redirect_branch else None,
    )

    form = POSCheckoutForm(
        request.POST,
        branches=branches,
    )

    if not form.is_valid():
        for field_errors in form.errors.values():
            for error in field_errors:
                messages.error(request, error)

        return redirect(terminal_url)

    raw_idempotency_key = request.POST.get(
        "idempotency_key",
        "",
    ).strip()

    try:
        checkout_key = uuid.UUID(hex=raw_idempotency_key).hex
    except (ValueError, TypeError, AttributeError):
        messages.error(
            request,
            "Your checkout session is invalid. Please refresh the POS and try again.",
        )
        return redirect(terminal_url)

    if len(raw_idempotency_key) != 32:
        messages.error(
            request,
            "Your checkout session is invalid. Please refresh the POS and try again.",
        )
        return redirect(terminal_url)

    try:
        cart_items = json.loads(
            request.POST.get("cart_items", "[]")
        )
    except (TypeError, json.JSONDecodeError):
        messages.error(request, "The shopping cart data is invalid.")
        return redirect(terminal_url)

    if not isinstance(cart_items, list) or not cart_items:
        messages.error(
            request,
            "Add at least one product before completing checkout.",
        )
        return redirect(terminal_url)

    normalized_items = []

    for cart_item in cart_items:
        if not isinstance(cart_item, dict):
            messages.error(request, "Invalid cart item.")
            return redirect(terminal_url)

        try:
            item_id = int(cart_item.get("menu_item_id"))
            quantity = int(cart_item.get("quantity"))
        except (TypeError, ValueError):
            messages.error(request, "Invalid product or quantity.")
            return redirect(terminal_url)

        if item_id < 1 or quantity < 1 or quantity > 500:
            messages.error(
                request,
                "Products must have valid IDs and quantities between 1 and 500.",
            )
            return redirect(terminal_url)

        # Backward compatibility: older POS requests default to Single.
        # Current POS requests submit the selected package explicitly.
        package_size = str(
            cart_item.get("package_size") or "SINGLE"
        ).strip().upper()

        if package_size not in {"SINGLE", "MEDIUM", "FAMILY"}:
            messages.error(
                request,
                "Every POS product must have a valid package selected.",
            )
            return redirect(terminal_url)

        raw_modifier_ids = cart_item.get(
            "modifier_option_ids",
            [],
        )

        if not isinstance(raw_modifier_ids, list):
            messages.error(request, "Invalid modifier selections.")
            return redirect(terminal_url)

        try:
            modifier_ids = [int(option_id) for option_id in raw_modifier_ids]
        except (TypeError, ValueError):
            messages.error(request, "Invalid modifier selections.")
            return redirect(terminal_url)

        if (
            any(option_id < 1 for option_id in modifier_ids)
            or len(modifier_ids) != len(set(modifier_ids))
            or len(modifier_ids) > 50
        ):
            messages.error(
                request,
                "Modifier selections are invalid.",
            )
            return redirect(terminal_url)

        instructions = str(
            cart_item.get("special_instructions", "")
        ).strip()

        if len(instructions) > 2000:
            messages.error(
                request,
                "Item instructions cannot exceed 2,000 characters.",
            )
            return redirect(terminal_url)

        normalized_items.append({
            "menu_item_id": item_id,
            "package_size": package_size,
            "quantity": quantity,
            "modifier_option_ids": modifier_ids,
            "special_instructions": instructions,
        })

    branch = form.cleaned_data["branch"]

    # Both keys are deterministic for this checkout attempt.
    # Repeated submissions therefore resolve to the same order and payment.
    payment_key = f"pos-cash-{checkout_key}"

    try:
        with transaction.atomic():
            order = services.create_order(
                organization_id=organization.pk,
                branch_id=branch.pk,
                channel=Order.Channel.POS,
                order_type=form.cleaned_data["order_type"],
                items=normalized_items,
                idempotency_key=checkout_key,
                customer_name=form.cleaned_data["customer_name"],
                customer_phone=form.cleaned_data["customer_phone"],
                delivery_address=form.cleaned_data["delivery_address"],
                delivery_notes=form.cleaned_data["delivery_notes"],
                table_number=form.cleaned_data["table_number"],
                notes=form.cleaned_data["notes"],
                created_by=request.user,
            )

            services.record_cash_payment(
                order_id=order.pk,
                organization_id=organization.pk,
                amount=order.total_amount,
                received_by=request.user,
                idempotency_key=payment_key,
            )

    except (ValidationError, services.OrderServiceError) as error:
        messages.error(
            request,
            _service_error_message(error),
        )
        return redirect(terminal_url)

    messages.success(
        request,
        "Food order recorded and cash payment received by SmartServe successfully.",
    )

    return redirect(
        "orders:pos_receipt",
        organization_id=organization.pk,
        order_id=order.pk,
    )


@login_required
def pos_receipt(request, organization_id, order_id):
    organization, branches = _get_pos_access(
        request.user,
        organization_id,
    )

    order = get_object_or_404(
        Order.objects.select_related(
            "branch",
            "created_by",
        ).prefetch_related(
            "items__selected_modifiers",
            "payments",
        ),
        pk=order_id,
        organization=organization,
        channel=Order.Channel.POS,
        branch__in=branches,
    )

    return render(
        request,
        "orders/pos_receipt.html",
        {
            "organization": organization,
            "order": order,
        },
    )


def _get_kitchen_access(user, organization_id):
    """
    Organization managers can access all active branches.
    Other authorized operations staff can access assigned branches only.
    """
    organization = get_object_or_404(
        Organization,
        pk=organization_id,
    )

    memberships = Membership.objects.filter(
        user=user,
        organization=organization,
        is_active=True,
        role__in=KITCHEN_ROLES,
    )

    if not memberships.exists():
        raise PermissionDenied(
            "You do not have permission to access the kitchen display."
        )

    can_access_all = memberships.filter(
        branch__isnull=True,
        role__in=MANAGEMENT_ROLES,
    ).exists()

    branches = Branch.objects.filter(
        organization=organization,
        is_active=True,
    )

    if not can_access_all:
        assigned_branch_ids = memberships.filter(
            branch__isnull=False,
        ).values_list(
            "branch_id",
            flat=True,
        )

        branches = branches.filter(
            pk__in=assigned_branch_ids,
        )

    return organization, branches.order_by("name"), can_access_all


def _is_delivery_staff_only(user, organization):
    """Return True when the user's only active organization role is delivery staff."""
    memberships = Membership.objects.filter(
        user=user,
        organization=organization,
        is_active=True,
    )

    return (
        memberships.filter(role=Membership.Role.DELIVERY_STAFF).exists()
        and not memberships.exclude(
            role=Membership.Role.DELIVERY_STAFF,
        ).exists()
    )


def memberships_has_management(user, organization, selected_branch):
    """
    Organization managers and the relevant branch manager may accept orders.
    """
    if Membership.objects.filter(
        user=user,
        organization=organization,
        branch__isnull=True,
        is_active=True,
        role__in=MANAGEMENT_ROLES,
    ).exists():
        return True

    branch_managers = Membership.objects.filter(
        user=user,
        organization=organization,
        branch__isnull=False,
        is_active=True,
        role=Membership.Role.BRANCH_MANAGER,
    )

    if selected_branch is None:
        return branch_managers.exists()

    return branch_managers.filter(
        branch=selected_branch,
    ).exists()


@login_required
def kitchen_display(request, organization_id):
    organization, branches, can_access_all = _get_kitchen_access(
        request.user,
        organization_id,
    )

    selected_branch_id = request.GET.get("branch")
    selected_branch = None

    if selected_branch_id:
        selected_branch = branches.filter(
            pk=selected_branch_id,
        ).first()

        if selected_branch is None:
            raise PermissionDenied(
                "You do not have access to this branch."
            )

    delivery_staff_only = _is_delivery_staff_only(
        request.user,
        organization,
    )

    orders = Order.objects.filter(
        organization=organization,
        branch__in=branches,
        status__in=[
            Order.Status.PENDING,
            Order.Status.ACCEPTED,
            Order.Status.PREPARING,
            Order.Status.READY,
        ],
    ).select_related(
        "branch",
        "created_by",
    ).prefetch_related(
        "items",
        "items__selected_modifiers",
    ).order_by(
        "created_at",
    )

    if selected_branch:
        orders = orders.filter(
            branch=selected_branch,
        )

    if delivery_staff_only:
        orders = orders.filter(
            order_type=Order.OrderType.DELIVERY,
            status=Order.Status.READY,
        )

    pending_orders = orders.filter(
        status=Order.Status.PENDING,
    )

    accepted_orders = orders.filter(
        status=Order.Status.ACCEPTED,
    )

    preparing_orders = orders.filter(
        status=Order.Status.PREPARING,
    )

    ready_orders = orders.filter(
        status=Order.Status.READY,
    )

    staff_cancellation_alerts = StaffNotification.objects.filter(
        organization=organization,
        branch__in=branches,
        event=StaffNotification.Event.CUSTOMER_CANCELLATION_REQUEST,
        status=StaffNotification.Status.OPEN,
    ).select_related(
        "order",
        "branch",
    ).order_by(
        "-created_at",
    )

    if selected_branch:
        staff_cancellation_alerts = staff_cancellation_alerts.filter(
            branch=selected_branch,
        )

    can_complete_orders = Membership.objects.filter(
        user=request.user,
        organization=organization,
        is_active=True,
        role__in=[
            Membership.Role.OWNER,
            Membership.Role.ADMIN,
            Membership.Role.BRANCH_MANAGER,
            Membership.Role.CASHIER,
            Membership.Role.DELIVERY_STAFF,
        ],
    ).filter(
        Q(branch__isnull=True, role__in=MANAGEMENT_ROLES)
        | Q(branch__in=branches),
    ).exists()

    context = {
        "organization": organization,
        "branches": branches,
        "selected_branch": selected_branch,
        "staff_cancellation_alerts": staff_cancellation_alerts,
        "can_complete_orders": can_complete_orders,
        "can_manage_payments": Membership.objects.filter(
            user=request.user,
            organization=organization,
            is_active=True,
            role__in=[
                Membership.Role.OWNER,
                Membership.Role.ADMIN,
                Membership.Role.BRANCH_MANAGER,
                Membership.Role.CASHIER,
            ],
        ).filter(
            Q(branch__isnull=True, role__in=MANAGEMENT_ROLES)
            | Q(branch__in=branches),
        ).exists(),
        "pending_orders": pending_orders,
        "accepted_orders": accepted_orders,
        "preparing_orders": preparing_orders,
        "ready_orders": ready_orders,
        "can_accept_orders": (
            can_access_all
            or memberships_has_management(
                request.user,
                organization,
                selected_branch,
            )
        ),
    }

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return render(
            request,
            "orders/partials/kitchen_live_content.html",
            context,
        )

    return render(
        request,
        "orders/kitchen_display.html",
        context,
    )


@login_required
def completed_orders(request, organization_id):
    """Show completed orders for branches the current staff member can access."""
    organization, branches, _ = _get_kitchen_access(
        request.user,
        organization_id,
    )

    selected_branch_id = request.GET.get("branch")
    selected_branch = None

    if selected_branch_id:
        selected_branch = branches.filter(pk=selected_branch_id).first()
        if selected_branch is None:
            raise PermissionDenied(
                "You do not have access to this branch."
            )

    orders = Order.objects.filter(
        organization=organization,
        branch__in=branches,
        status=Order.Status.COMPLETED,
    )

    if _is_delivery_staff_only(request.user, organization):
        orders = orders.filter(order_type=Order.OrderType.DELIVERY)

    orders = orders.select_related(
        "branch",
        "created_by",
    ).order_by(
        "-completed_at",
        "-created_at",
    )

    if selected_branch:
        orders = orders.filter(branch=selected_branch)

    page_obj = Paginator(orders, 25).get_page(request.GET.get("page"))

    return render(
        request,
        "orders/completed_orders.html",
        {
            "organization": organization,
            "branches": branches,
            "selected_branch": selected_branch,
            "page_obj": page_obj,
            "completed_orders": page_obj.object_list,
        },
    )


@login_required
@require_POST
def kitchen_update_status(request, organization_id, order_id):
    organization, branches, can_access_all = _get_kitchen_access(
        request.user,
        organization_id,
    )

    order = get_object_or_404(
        Order,
        pk=order_id,
        organization=organization,
        branch__in=branches,
    )

    new_status = request.POST.get("status", "").upper()

    delivery_staff_only = _is_delivery_staff_only(
        request.user,
        organization,
    )

    if delivery_staff_only and (
        order.order_type != Order.OrderType.DELIVERY
        or new_status != Order.Status.COMPLETED
    ):
        messages.error(
            request,
            "Delivery staff can only complete ready delivery orders.",
        )
        return redirect(
            _kitchen_display_url(organization.pk)
        )

    allowed_statuses = {
        Order.Status.ACCEPTED,
        Order.Status.PREPARING,
        Order.Status.READY,
        Order.Status.COMPLETED,
    }

    requested_branch_id = request.GET.get("branch")
    redirect_branch = (
        branches.filter(pk=requested_branch_id).first()
        if requested_branch_id
        else None
    )

    if new_status not in allowed_statuses:
        messages.error(request, "Invalid kitchen status update.")
        return redirect(
            _kitchen_display_url(
                organization.pk,
                redirect_branch.pk if redirect_branch else None,
            )
        )

    try:
        services.change_order_status(
            order_id=order.pk,
            organization_id=organization.pk,
            new_status=new_status,
            changed_by=request.user,
            note=request.POST.get("note", ""),
        )

    except (ValidationError, services.OrderServiceError) as error:
        messages.error(
            request,
            _service_error_message(error),
        )

    else:
        success_message = (
            f"Order #{order.pk} has been marked as completed. "
            "It is now available in Completed Orders."
            if new_status == Order.Status.COMPLETED
            else (
                f"Order #{order.pk} updated to "
                f"{new_status.replace('_', ' ').title()}."
            )
        )
        messages.success(request, success_message)

    return redirect(
        _kitchen_display_url(
            organization.pk,
            redirect_branch.pk if redirect_branch else None,
        )
    )
