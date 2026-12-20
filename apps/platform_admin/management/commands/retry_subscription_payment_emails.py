from urllib.parse import urlsplit

from django.conf import settings
from django.core.management.base import BaseCommand
from django.test import RequestFactory
from django.utils import timezone

from apps.platform_admin.models import SubscriptionPayment
from apps.platform_admin.payment_services import (
    send_payment_confirmation_email, send_owner_setup_email,
)
from apps.restaurants.models import Membership, Organization


class Command(BaseCommand):
    help = "Retry verified-payment receipts and pending first-login setup emails."

    def handle(self, *args, **options):
        pending = SubscriptionPayment.objects.filter(
            status=SubscriptionPayment.Status.VERIFIED,
            customer_email_sent_at__isnull=True,
        ).select_related("subscription", "subscription__organization", "subscription__plan")
        receipt_attempted = receipt_sent = receipt_failed = 0
        for payment in pending.iterator():
            receipt_attempted += 1
            try:
                if send_payment_confirmation_email(payment):
                    receipt_sent += 1
                else:
                    receipt_failed += 1
            except Exception as exc:
                receipt_failed += 1
                self.stderr.write(f"Receipt for payment {payment.pk}: {exc}")

        base_url = getattr(settings, "SMARTSERVE_PUBLIC_BASE_URL", "")
        parsed = urlsplit(base_url) if base_url else None
        setup_attempted = setup_sent = setup_failed = 0
        if not parsed or not parsed.netloc:
            self.stderr.write(
                "SMARTSERVE_PUBLIC_BASE_URL is not configured; setup-link retries were skipped."
            )
            organizations = Organization.objects.none()
        else:
            host = parsed.netloc
            secure = parsed.scheme == "https"
            request = RequestFactory().get("/", HTTP_HOST=host, secure=secure)
            organizations = Organization.objects.filter(
                onboarding_required=True, owner_setup_email_sent_at__isnull=True,
            ).order_by("pk")
        for organization in organizations.iterator():
            owner_membership = Membership.objects.filter(
                organization=organization, role=Membership.Role.OWNER,
                is_active=True, user__is_active=True, user__last_login__isnull=True,
            ).select_related("user").order_by("id").first()
            if not owner_membership:
                continue
            setup_attempted += 1
            try:
                if send_owner_setup_email(owner_membership.user, request):
                    Organization.objects.filter(
                        pk=organization.pk, owner_setup_email_sent_at__isnull=True
                    ).update(owner_setup_email_sent_at=timezone.now())
                    setup_sent += 1
                else:
                    setup_failed += 1
            except Exception as exc:
                setup_failed += 1
                self.stderr.write(f"Setup email for organization {organization.pk}: {exc}")

        self.stdout.write(self.style.SUCCESS(
            "Email retry complete. "
            f"Receipts attempted/sent/failed: {receipt_attempted}/{receipt_sent}/{receipt_failed}. "
            f"Setup emails attempted/sent/failed: {setup_attempted}/{setup_sent}/{setup_failed}."
        ))
