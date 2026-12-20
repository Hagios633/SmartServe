import uuid
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.orders.models import Order, Payment
from apps.restaurants.models import Membership, Organization

from .payment_services import record_manual_qr_payment
from . import services


PAYMENT_ROLES = (
    Membership.Role.OWNER,
    Membership.Role.ADMIN,
    Membership.Role.BRANCH_MANAGER,
    Membership.Role.CASHIER,
)


def _payment_access(user, organization):
    memberships = Membership.objects.filter(
        user=user,
        organization=organization,
        is_active=True,
        role__in=PAYMENT_ROLES,
    )
    if not memberships.exists():
        raise PermissionDenied("You do not have permission to manage payments.")

    organization_wide = memberships.filter(
        branch__isnull=True,
        role__in=[Membership.Role.OWNER, Membership.Role.ADMIN],
    ).exists()

    if organization_wide:
        return organization, None

    branch_ids = list(
        memberships.exclude(branch__isnull=True)
        .values_list("branch_id", flat=True)
        .distinct()
    )
    if not branch_ids:
        raise PermissionDenied("You do not have access to any branches.")
    return organization, branch_ids


@login_required
def qr_payment_queue(request, organization_id):
    organization = get_object_or_404(Organization, pk=organization_id)
    organization, branch_ids = _payment_access(request.user, organization)

    orders = Order.objects.filter(
        organization=organization,
        channel=Order.Channel.QR,
        payment_status__in=[
            Order.PaymentStatus.UNPAID,
            Order.PaymentStatus.PARTIALLY_PAID,
        ],
    ).exclude(
        status__in=[Order.Status.CANCELLED, Order.Status.REJECTED]
    ).select_related(
        "branch"
    ).prefetch_related(
        "items", "payments"
    ).annotate(
        paid_total=Sum(
            "payments__amount",
            filter=Q(payments__status=Payment.Status.SUCCESSFUL),
        )
    ).order_by("-created_at")

    if branch_ids is not None:
        orders = orders.filter(branch_id__in=branch_ids)

    rows = []
    for order in orders:
        paid = order.paid_total or Decimal("0.00")
        rows.append({
            "order": order,
            "paid": paid,
            "balance": max(order.total_amount - paid, Decimal("0.00")),
            "idempotency_key": uuid.uuid4(),
        })

    return render(request, "orders/qr_payment_queue.html", {
        "organization": organization,
        "payment_rows": rows,
    })


@login_required
@require_POST
def qr_record_payment(request, organization_id, order_id):
    organization = get_object_or_404(Organization, pk=organization_id)
    organization, branch_ids = _payment_access(request.user, organization)
    order = get_object_or_404(
        Order,
        pk=order_id,
        organization=organization,
        channel=Order.Channel.QR,
    )
    if branch_ids is not None and order.branch_id not in branch_ids:
        raise PermissionDenied("You do not have access to this order's branch.")

    method = request.POST.get("method", "").upper()
    amount = request.POST.get("amount", "")
    idempotency_key = request.POST.get("idempotency_key", "")
    reference = request.POST.get("provider_reference", "").strip()

    try:
        if method == Payment.Method.CASH:
            payment = services.record_cash_payment(
                order_id=order_id,
                organization_id=organization.pk,
                amount=amount,
                received_by=request.user,
                idempotency_key=idempotency_key,
            )
        else:
            payment = record_manual_qr_payment(
                order_id=order_id,
                organization_id=organization.pk,
                amount=amount,
                method=method,
                provider_reference=reference,
                received_by=request.user,
                idempotency_key=idempotency_key,
            )
    except (services.OrderServiceError, ValueError) as error:
        messages.error(request, str(error))
    else:
        messages.success(
            request,
            f"Payment of {payment.currency} {payment.amount:.2f} recorded successfully.",
        )

    return redirect(reverse("orders:qr_payment_queue", args=[organization.pk]))
