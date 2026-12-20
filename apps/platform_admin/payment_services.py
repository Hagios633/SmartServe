
"""Shared subscription activation and customer notification services."""

import calendar
import logging
import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from apps.restaurants.models import Membership, Organization

from .models import (
    OrganizationSubscription,
    SubscriptionPayment,
    SubscriptionPurchaseIntent,
)

logger = logging.getLogger(__name__)


def _get_email_sender():
    """Return a valid configured sender address."""
    sender = (
        getattr(settings, "EMAIL_HOST_USER", "") or ""
    ).strip()

    if not sender:
        sender = (
            getattr(settings, "DEFAULT_FROM_EMAIL", "") or ""
        ).strip()

    if not sender:
        logger.error(
            "Email sender is missing. Configure EMAIL_HOST_USER "
            "or DEFAULT_FROM_EMAIL."
        )
        return None

    return sender


def add_billing_period(start_date, billing_cycle):
    """Calculate the next subscription billing date."""
    if billing_cycle == OrganizationSubscription.BillingCycle.MONTHLY:
        month_index = start_date.month
        year = start_date.year + month_index // 12
        month = month_index % 12 + 1

        day = min(
            start_date.day,
            calendar.monthrange(year, month)[1],
        )

        return start_date.replace(
            year=year,
            month=month,
            day=day,
        )

    if billing_cycle == OrganizationSubscription.BillingCycle.ANNUAL:
        year = start_date.year + 1

        day = min(
            start_date.day,
            calendar.monthrange(year, start_date.month)[1],
        )

        return start_date.replace(
            year=year,
            day=day,
        )

    raise ValueError("Unsupported subscription billing cycle.")


def _get_owner_setup_url(owner, request):
    """Generate a secure, single-use password-setup URL."""
    uid = urlsafe_base64_encode(force_bytes(owner.pk))
    token = default_token_generator.make_token(owner)

    path = reverse(
        "password_reset_confirm",
        kwargs={
            "uidb64": uid,
            "token": token,
        },
    )

    return request.build_absolute_uri(path)


def send_owner_setup_email(owner, request):
    """
    Send a standalone setup email when retrying a previously failed
    first-time onboarding notification.
    """
    if not owner or not owner.is_active or not owner.email:
        return False

    if not owner.has_usable_password():
        return False

    sender = _get_email_sender()

    if not sender:
        return False

    try:
        setup_url = _get_owner_setup_url(owner, request)

        subject = "Create your SmartServe account password"

        body = (
            f"Hello,\n\n"
            f"Your SmartServe account is ready.\n\n"
            f"Use the secure link below to create your password "
            f"and access your restaurant workspace:\n\n"
            f"{setup_url}\n\n"
            f"This link is time-limited and can only be used once.\n\n"
            f"After creating your password, you will be directed "
            f"to complete your restaurant onboarding.\n\n"
            f"SmartServe Support"
        )

        sent = send_mail(
            subject,
            body,
            sender,
            [owner.email],
            fail_silently=False,
        )

        return sent == 1

    except Exception:
        logger.exception(
            "Could not send owner password setup email to %s",
            owner.email,
        )
        return False


def send_payment_confirmation_email(payment, request=None):
    """
    Send one payment email.

    First-time owners receive a combined payment receipt and
    secure account-setup link.

    Existing customers receive a payment receipt.
    """
    payment = (
        SubscriptionPayment.objects.select_related(
            "subscription",
            "subscription__organization",
            "subscription__plan",
        ).get(pk=payment.pk)
    )

    if payment.status != SubscriptionPayment.Status.VERIFIED:
        return False

    if payment.customer_email_sent_at:
        return True

    organization = payment.subscription.organization

    # Identify a first-time owner who has not logged in.
    if organization.owner_setup_email_sent_at:
        owner_to_invite = None
    else:
        owner_to_invite = (
            Membership.objects.filter(
                organization=organization,
                role=Membership.Role.OWNER,
                branch__isnull=True,
                is_active=True,
                user__is_active=True,
                user__last_login__isnull=True,
            )
            .select_related("user")
            .order_by("id")
            .first()
        )

    owner = owner_to_invite.user if owner_to_invite else None

    if owner and not request:
        logger.error(
            "Cannot send combined first-payment email for payment %s "
            "without an HTTP request to build the setup URL.",
            payment.pk,
        )
        return False

    # First-time owners receive the combined email at their login email.
    # Existing customers receive receipts at their organization email.
    recipient = (
        owner.email if owner else organization.email
    )

    if not recipient:
        logger.error(
            "No customer email available for verified payment %s.",
            payment.pk,
        )
        return False

    sender = _get_email_sender()

    if not sender:
        return False

    currency_label = (
        "GHC" if payment.currency == "GHS" else payment.currency
    )

    reference = (
        payment.gateway_reference
        or payment.reference
        or payment.pk
    )

    body = (
        f"Hello,\n\n"
        f"We have successfully verified your SmartServe "
        f"subscription payment.\n\n"
        f"PAYMENT CONFIRMATION\n"
        f"Organization: {organization.name}\n"
        f"Plan: {payment.subscription.plan.name}\n"
        f"Amount: {currency_label} {payment.amount:.2f}\n"
        f"Payment reference: {reference}\n"
        f"Subscription status: Active\n"
        f"Subscription valid until: "
        f"{payment.subscription.current_period_end:%d %B %Y}\n\n"
        f"Your SmartServe subscription is now active.\n\n"
    )

    if owner:
        try:
            setup_url = _get_owner_setup_url(owner, request)

        except Exception:
            logger.exception(
                "Could not generate onboarding URL for payment %s.",
                payment.pk,
            )
            return False

        body += (
            f"GET STARTED WITH SMARTSERVE\n\n"
            f"Your restaurant workspace is ready to be configured.\n\n"
            f"Step 1: Open the secure link below.\n"
            f"Step 2: Create your SmartServe account password.\n"
            f"Step 3: Complete your restaurant profile and first branch.\n"
            f"Step 4: Configure your menu and staff, or skip staff setup.\n\n"
            f"SET UP MY ACCOUNT AND START ONBOARDING:\n"
            f"{setup_url}\n\n"
            f"This secure link expires after the configured "
            f"password-reset timeout and can only be used once.\n\n"
            f"After setting your password, SmartServe will sign you "
            f"in and take you directly to your restaurant onboarding "
            f"page.\n\n"
        )

    body += "SmartServe Support"

    subject = (
        f"Your SmartServe subscription is active - {organization.name}"
    )

    try:
        sent = send_mail(
            subject,
            body,
            sender,
            [recipient],
            fail_silently=False,
        )

        if sent != 1:
            logger.error(
                "Email backend did not confirm delivery acceptance "
                "for payment %s. Recipient: %s",
                payment.pk,
                recipient,
            )
            return False

        now = timezone.now()

        # Record successful backend acceptance only.
        with transaction.atomic():
            SubscriptionPayment.objects.filter(
                pk=payment.pk,
                customer_email_sent_at__isnull=True,
            ).update(
                customer_email_sent_at=now,
            )

            if owner:
                Organization.objects.filter(
                    pk=organization.pk,
                    owner_setup_email_sent_at__isnull=True,
                ).update(
                    owner_setup_email_sent_at=now,
                )

        logger.info(
            "Payment confirmation email accepted for payment %s "
            "and recipient %s.",
            payment.pk,
            recipient,
        )

        return True

    except Exception:
        logger.exception(
            "Payment %s was verified, but its customer email failed.",
            payment.pk,
        )
        return False


def activate_verified_payment(
    payment_id,
    request=None,
    verified_by=None,
    gateway_data=None,
):
    """
    Idempotently activate a verified payment and send its notification.

    An already verified payment can retry a failed email notification.
    Retrying does not extend the subscription period again.
    """
    payment_was_newly_verified = False

    with transaction.atomic():
        payment = (
            SubscriptionPayment.objects.select_for_update()
            .select_related(
                "subscription",
                "subscription__organization",
                "subscription__plan",
            )
            .get(pk=payment_id)
        )

        subscription = (
            OrganizationSubscription.objects.select_for_update()
            .get(pk=payment.subscription_id)
        )

        if payment.status == SubscriptionPayment.Status.REJECTED:
            return payment, False

        if payment.status == SubscriptionPayment.Status.PENDING:
            now = timezone.now()

            payment.status = SubscriptionPayment.Status.VERIFIED
            payment.verified_by = verified_by
            payment.verified_at = now
            payment.paid_at = payment.paid_at or now

            if gateway_data is not None:
                payment.gateway_verified_at = now
                payment.gateway_response = {
                    "status": gateway_data.get("status"),
                    "reference": gateway_data.get("reference"),
                    "channel": gateway_data.get("channel"),
                    "paid_at": gateway_data.get("paid_at"),
                    "gateway_response": gateway_data.get(
                        "gateway_response"
                    ),
                }

                payment.gateway_channel = gateway_data.get(
                    "channel",
                    "",
                )

            payment.save()

            payment_was_newly_verified = True

            subscription.status = (
                OrganizationSubscription.Status.ACTIVE
            )
            subscription.is_current = True
            subscription.trial_ends_at = None

            period_start = (
                subscription.current_period_end
                if (
                    subscription.current_period_end
                    and subscription.current_period_end > now
                )
                else now
            )

            subscription.current_period_start = period_start

            subscription.current_period_end = add_billing_period(
                period_start,
                subscription.billing_cycle,
            )

            subscription.save(
                update_fields=[
                    "status",
                    "is_current",
                    "trial_ends_at",
                    "current_period_start",
                    "current_period_end",
                    "updated_at",
                ]
            )

            organization = subscription.organization

            # Activate a first-time TRIAL organization only.
            # Never automatically reactivate suspended or cancelled accounts.
            if organization.status == Organization.Status.TRIAL:
                organization.status = Organization.Status.ACTIVE

                organization.save(
                    update_fields=[
                        "status",
                        "updated_at",
                    ]
                )

        elif payment.status == SubscriptionPayment.Status.VERIFIED:
            # Already verified: never extend the subscription again.
            pass

        else:
            return payment, False

    # Send or retry the email only after the database transaction commits.
    try:
        send_payment_confirmation_email(
            payment,
            request=request,
        )

    except Exception:
        logger.exception(
            "Payment %s was verified, but customer notification failed.",
            payment.pk,
        )

    payment.refresh_from_db()

    return payment, payment_was_newly_verified


def complete_verified_purchase_intent(
    intent_id,
    request,
    gateway_data,
):
    """
    Provision a restaurant only after a server-verified successful charge.
    """
    with transaction.atomic():
        intent = (
            SubscriptionPurchaseIntent.objects.select_for_update()
            .select_related("plan")
            .get(pk=intent_id)
        )

        if intent.status == SubscriptionPurchaseIntent.Status.EXPIRED:
            raise ValueError("This checkout has expired.")

        if intent.payment_id:
            payment_id = intent.payment_id

        else:
            User = get_user_model()

            if User.objects.filter(
                email__iexact=intent.email
            ).exists():
                raise ValueError(
                    "An account already exists for this email. "
                    "Contact SmartServe support."
                )

            owner = User.objects.create_user(
                email=intent.email,
                password=secrets.token_urlsafe(48),
                first_name=intent.owner_first_name,
                last_name=intent.owner_last_name,
                phone_number=intent.phone_number,
            )

            organization = Organization.objects.create(
                name=intent.organization_name,
                business_name=intent.business_name,
                email=intent.email,
                phone_number=intent.phone_number,
                country_code=intent.country_code,
                currency=(
                    "GHC" if intent.country_code == "GH" else "NGN"
                ),
                status=Organization.Status.TRIAL,
                onboarding_required=True,
            )

            Membership.objects.create(
                user=owner,
                organization=organization,
                branch=None,
                role=Membership.Role.OWNER,
                is_active=True,
            )

            now = timezone.now()

            subscription = OrganizationSubscription.objects.create(
                organization=organization,
                plan=intent.plan,
                status=OrganizationSubscription.Status.TRIAL,
                billing_cycle=intent.billing_cycle,
                currency=intent.currency,
                is_current=True,
                starts_at=now,
                created_by=None,
            )

            payment = SubscriptionPayment.objects.create(
                subscription=subscription,
                amount=intent.amount,
                currency=intent.currency,
                payment_method=(
                    SubscriptionPayment.PaymentMethod.PAYSTACK
                ),
                reference=intent.gateway_reference,
                gateway_reference=intent.gateway_reference,
                status=SubscriptionPayment.Status.PENDING,
                gateway_channel=gateway_data.get("channel", ""),
            )

            intent.payment = payment
            intent.status = (
                SubscriptionPurchaseIntent.Status.COMPLETED
            )
            intent.completed_at = timezone.now()

            intent.save(
                update_fields=[
                    "payment",
                    "status",
                    "completed_at",
                ]
            )

            payment_id = payment.pk

    # Provisioning commits before activation and customer notification.
    return activate_verified_payment(
        payment_id,
        request=request,
        gateway_data=gateway_data,
    )
