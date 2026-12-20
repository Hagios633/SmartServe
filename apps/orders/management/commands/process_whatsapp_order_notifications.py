import re
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.orders.models import OrderNotification


class PermanentNotificationError(Exception):
    """An error that should not be retried."""


class Command(BaseCommand):
    help = (
        "Process queued WhatsApp order lifecycle notifications "
        "using the Meta customer-service window and approved templates."
    )

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--max-attempts", type=int, default=8)
        parser.add_argument("--stale-minutes", type=int, default=15)

    def handle(self, *args, **options):
        limit = options["limit"]
        max_attempts = options["max_attempts"]
        stale_minutes = options["stale_minutes"]

        if limit < 1:
            raise CommandError("--limit must be at least 1.")
        if max_attempts < 1:
            raise CommandError("--max-attempts must be at least 1.")
        if stale_minutes < 1:
            raise CommandError("--stale-minutes must be at least 1.")

        recovered, abandoned = self.recover_stale_notifications(
            stale_minutes,
            max_attempts,
        )

        self.stdout.write(
            f"Recovered: {recovered}; exhausted stale jobs: {abandoned}"
        )

        processed = sent = retried = failed = 0

        while processed < limit:
            notification = self.claim_next_notification()
            if notification is None:
                break

            processed += 1

            try:
                provider_reference = self.deliver_notification(notification)

                notification.status = OrderNotification.Status.SENT
                notification.sent_at = timezone.now()
                notification.next_attempt_at = None
                notification.last_error = ""
                notification.provider_reference = (
                    provider_reference or ""
                )[:180]
                notification.save(update_fields=[
                    "status",
                    "sent_at",
                    "next_attempt_at",
                    "last_error",
                    "provider_reference",
                    "updated_at",
                ])

                sent += 1
                self.stdout.write(
                    self.style.SUCCESS(
                        f"Sent WhatsApp notification #{notification.pk}."
                    )
                )

            except Exception as exc:
                error_message = (
                    str(exc).strip() or exc.__class__.__name__
                )
                notification.last_error = error_message[:5000]

                from apps.whatsapp.services import WhatsAppAPIError

                retryable = (
                    isinstance(exc, WhatsAppAPIError)
                    and exc.retryable
                )

                if retryable and notification.attempts < max_attempts:
                    retry_minutes = min(
                        2 ** (notification.attempts - 1),
                        60,
                    )
                    notification.status = OrderNotification.Status.QUEUED
                    notification.next_attempt_at = (
                        timezone.now()
                        + timedelta(minutes=retry_minutes)
                    )
                    retried += 1
                    self.stdout.write(
                        self.style.WARNING(
                            f"Notification #{notification.pk} will retry "
                            f"in {retry_minutes} minute(s): {error_message}"
                        )
                    )
                else:
                    notification.status = OrderNotification.Status.FAILED
                    notification.next_attempt_at = None
                    failed += 1
                    self.stdout.write(
                        self.style.ERROR(
                            f"Notification #{notification.pk} failed: "
                            f"{error_message}"
                        )
                    )

                notification.save(update_fields=[
                    "status",
                    "next_attempt_at",
                    "last_error",
                    "updated_at",
                ])

        self.stdout.write("")
        self.stdout.write("WhatsApp order notification processing complete.")
        self.stdout.write(f"Processed: {processed}")
        self.stdout.write(f"Sent: {sent}")
        self.stdout.write(f"Scheduled for retry: {retried}")
        self.stdout.write(f"Permanently failed: {failed}")

    def recover_stale_notifications(self, stale_minutes, max_attempts):
        now = timezone.now()
        cutoff = now - timedelta(minutes=stale_minutes)

        stale = OrderNotification.objects.filter(
            channel=OrderNotification.Channel.WHATSAPP,
            status=OrderNotification.Status.PROCESSING,
        ).filter(
            Q(last_attempt_at__isnull=True)
            | Q(last_attempt_at__lt=cutoff)
        )

        with transaction.atomic():
            abandoned = stale.filter(
                attempts__gte=max_attempts,
            ).update(
                status=OrderNotification.Status.FAILED,
                next_attempt_at=None,
                last_error=(
                    "Processing was interrupted after the maximum "
                    "number of attempts."
                ),
            )

            recovered = stale.filter(
                attempts__lt=max_attempts,
            ).update(
                status=OrderNotification.Status.QUEUED,
                next_attempt_at=now,
                last_error="Recovered after interrupted processing.",
            )

        return recovered, abandoned

    def claim_next_notification(self):
        """
        Atomically claim one queued WhatsApp notification.

        The conditional UPDATE is important on SQLite, where
        select_for_update() does not provide row-level locking.
        """
        while True:
            now = timezone.now()

            eligible = OrderNotification.objects.filter(
                channel=OrderNotification.Channel.WHATSAPP,
                status=OrderNotification.Status.QUEUED,
            ).filter(
                Q(next_attempt_at__isnull=True)
                | Q(next_attempt_at__lte=now)
            ).order_by("created_at", "id")

            notification_id = eligible.values_list(
                "pk", flat=True
            ).first()

            if notification_id is None:
                return None

            with transaction.atomic():
                claimed = OrderNotification.objects.filter(
                    pk=notification_id,
                    channel=OrderNotification.Channel.WHATSAPP,
                    status=OrderNotification.Status.QUEUED,
                ).filter(
                    Q(next_attempt_at__isnull=True)
                    | Q(next_attempt_at__lte=now)
                ).update(
                    status=OrderNotification.Status.PROCESSING,
                    attempts=F("attempts") + 1,
                    last_attempt_at=now,
                )

            if claimed == 1:
                return OrderNotification.objects.get(pk=notification_id)

            # Another worker claimed this row. Try the next eligible job.

    @staticmethod
    def normalize_phone(value):
        return re.sub(r"\D", "", str(value or ""))

    def deliver_notification(self, notification):
        from apps.whatsapp.models import (
            WhatsAppIntegration,
            WhatsAppMessage,
        )
        from apps.whatsapp.services import (
            send_template_message,
            send_text_message,
        )

        recipient = self.normalize_phone(notification.recipient)
        if not recipient or not 8 <= len(recipient) <= 15:
            raise PermanentNotificationError(
                "The order does not contain a valid WhatsApp phone number."
            )

        integration_id = notification.payload.get(
            "whatsapp_integration_id"
        )
        if not integration_id:
            raise PermanentNotificationError(
                "The notification has no recorded branch WhatsApp integration."
            )

        try:
            integration = WhatsAppIntegration.objects.select_related(
                "organization",
                "branch",
            ).get(
                pk=integration_id,
                organization_id=notification.order.organization_id,
                branch_id=notification.order.branch_id,
                is_active=True,
                branch__is_active=True,
                organization__status__in=["TRIAL", "ACTIVE"],
            )
        except WhatsAppIntegration.DoesNotExist:
            raise PermanentNotificationError(
                "The original branch WhatsApp integration is unavailable "
                "or no longer active."
            )

        latest_inbound = WhatsAppMessage.objects.filter(
            integration=integration,
            sender_phone=recipient,
        ).order_by("-received_at", "-pk").first()

        now = timezone.now()
        inbound_at = None

        if latest_inbound:
            inbound_at = (
                latest_inbound.whatsapp_timestamp
                or latest_inbound.received_at
            )

        # Meta permits free-form replies only within 24 hours of the
        # customer's most recent inbound message to this integration.
        if inbound_at and inbound_at >= now - timedelta(hours=24):
            result = send_text_message(
                integration=integration,
                recipient=recipient,
                message=notification.message,
            )
            return result.get("message_id", "")

        template_name = getattr(
            settings,
            "WHATSAPP_ORDER_STATUS_TEMPLATE",
            "",
        ).strip()

        language_code = getattr(
            settings,
            "WHATSAPP_ORDER_STATUS_TEMPLATE_LANGUAGE",
            "en",
        ).strip() or "en"

        if not template_name:
            raise PermanentNotificationError(
                "The customer's 24-hour messaging window has expired "
                "and no approved order-status template is configured."
            )

        if not notification.message.strip():
            raise PermanentNotificationError(
                "The WhatsApp notification message is empty."
            )

        payload = notification.payload
        organization_name = str(
            payload.get("organization_name", "")
        ).strip()
        order_number = str(
            payload.get("order_number", "")
        ).strip()

        if not organization_name or not order_number:
            raise PermanentNotificationError(
                "The notification is missing template parameters."
            )

        event_message = notification.message.split(
            "\n\n",
            2,
        )
        status_text = (
            event_message[1].split("\n\n", 1)[0].strip()
            if len(event_message) > 1
            else notification.message.strip()
        )

        components = [{
            "type": "body",
            "parameters": [
                {"type": "text", "text": organization_name},
                {"type": "text", "text": order_number},
                {"type": "text", "text": status_text},
            ],
        }]

        result = send_template_message(
            integration=integration,
            recipient=recipient,
            template_name=template_name,
            language_code=language_code,
            components=components,
        )
        return result.get("message_id", "")
