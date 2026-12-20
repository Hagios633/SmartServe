from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.orders.models import Order, Payment
from apps.orders import services


@transaction.atomic
def record_manual_qr_payment(
    *,
    order_id,
    organization_id,
    amount,
    method,
    provider_reference,
    received_by,
    idempotency_key,
):
    """Record a staff-verified, non-gateway QR payment."""
    try:
        order = (
            Order.objects.select_for_update()
            .select_related("organization", "branch")
            .get(pk=order_id, organization_id=organization_id)
        )
    except Order.DoesNotExist:
        raise services.OrderServiceError("Order not found.")

    services._require_membership(
        received_by, order.organization, order.branch, services.PAYMENT_ROLES
    )

    if order.channel != Order.Channel.QR:
        raise services.OrderServiceError("Only QR orders can be recorded here.")

    if order.status in {Order.Status.CANCELLED, Order.Status.REJECTED}:
        raise services.OrderServiceError("This order cannot receive payments.")

    allowed_methods = {
        Payment.Method.MOBILE_MONEY,
        Payment.Method.BANK_TRANSFER,
    }
    if method not in allowed_methods:
        raise services.OrderServiceError("Choose Mobile Money or Bank Transfer.")

    reference = (provider_reference or "").strip()
    if not reference or len(reference) > 180:
        raise services.OrderServiceError(
            "Enter the transaction reference before confirming payment."
        )

    if not idempotency_key or len(idempotency_key) > 128:
        raise services.OrderServiceError("A valid payment submission key is required.")

    payment_amount = services._money(amount)
    if payment_amount <= Decimal("0.00"):
        raise services.OrderServiceError("Payment must be greater than zero.")

    existing = Payment.objects.filter(
        order=order, idempotency_key=idempotency_key
    ).first()
    if existing:
        if (
            existing.amount != payment_amount
            or existing.method != method
            or existing.provider != Payment.Provider.MANUAL
            or existing.provider_reference != reference
            or existing.received_by_id != received_by.pk
        ):
            raise services.OrderServiceError(
                "This payment submission key was already used with different details."
            )
        return existing

    if Payment.objects.filter(
        provider=Payment.Provider.MANUAL,
        provider_reference=reference,
    ).exclude(status__in={
        Payment.Status.FAILED,
        Payment.Status.CANCELLED,
    }).exists():
        raise services.OrderServiceError(
            "This transaction reference has already been recorded."
        )

    paid_total = (
        order.payments.filter(status=Payment.Status.SUCCESSFUL)
        .aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    )
    pending_total = (
        order.payments.filter(
            status__in=[Payment.Status.PENDING, Payment.Status.PROCESSING]
        ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    )
    if paid_total + pending_total + payment_amount > order.total_amount:
        raise services.OrderServiceError(
            "Payment exceeds the outstanding food-order balance."
        )

    payment = Payment.objects.create(
        order=order,
        method=method,
        provider=Payment.Provider.MANUAL,
        status=Payment.Status.SUCCESSFUL,
        amount=payment_amount,
        currency=order.currency,
        provider_reference=reference,
        idempotency_key=idempotency_key,
        verified_at=timezone.now(),
        received_by=received_by,
        metadata={"recording_type": "staff_confirmed_qr_payment"},
    )
    services._update_order_payment_status(order)
    return payment
