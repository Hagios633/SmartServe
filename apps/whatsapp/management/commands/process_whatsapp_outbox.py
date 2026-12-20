from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.whatsapp.models import (
    WhatsAppConversation,
    WhatsAppOutboundMessage,
)
from apps.whatsapp.services import (
    WhatsAppAPIError,
    send_text_message,
)


MAX_ATTEMPTS = 8
STALE_PROCESSING_MINUTES = 15
WHATSAPP_WINDOW_HOURS = 24


class Command(BaseCommand):
    help = "Deliver queued WhatsApp replies and retry eligible failures."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=50,
            help="Maximum number of outbound messages to process.",
        )

    def handle(self, *args, **options):
        limit = options["limit"]

        if limit < 1:
            self.stderr.write("--limit must be greater than zero.")
            return

        now = timezone.now()
        stale_before = now - timedelta(
            minutes=STALE_PROCESSING_MINUTES
        )

        # Recover jobs abandoned by a stopped worker.
        # A retry can occasionally duplicate a message if Meta accepted
        # the request immediately before the previous worker crashed.
        WhatsAppOutboundMessage.objects.filter(
            status=WhatsAppOutboundMessage.Status.PROCESSING,
            last_attempt_at__lt=stale_before,
            attempts__lt=MAX_ATTEMPTS,
        ).update(
            status=WhatsAppOutboundMessage.Status.QUEUED,
            next_attempt_at=now,
            last_error="Recovered after an interrupted delivery attempt.",
        )

        WhatsAppOutboundMessage.objects.filter(
            status=WhatsAppOutboundMessage.Status.PROCESSING,
            last_attempt_at__lt=stale_before,
            attempts__gte=MAX_ATTEMPTS,
        ).update(
            status=WhatsAppOutboundMessage.Status.FAILED,
            last_error="Maximum delivery attempts reached.",
        )

        message_ids = list(
            WhatsAppOutboundMessage.objects.filter(
                status=WhatsAppOutboundMessage.Status.QUEUED,
                next_attempt_at__lte=now,
            )
            .order_by("created_at")
            .values_list("pk", flat=True)[:limit]
        )

        sent = 0
        retried = 0
        failed = 0
        skipped = 0

        for message_id in message_ids:
            attempt_time = timezone.now()

            # Conditional update ensures that two workers cannot both
            # claim the same queued record.
            with transaction.atomic():
                claimed = WhatsAppOutboundMessage.objects.filter(
                    pk=message_id,
                    status=WhatsAppOutboundMessage.Status.QUEUED,
                    next_attempt_at__lte=attempt_time,
                ).update(
                    status=WhatsAppOutboundMessage.Status.PROCESSING,
                    attempts=F("attempts") + 1,
                    last_attempt_at=attempt_time,
                )

                if not claimed:
                    skipped += 1
                    continue

                outbound = (
                    WhatsAppOutboundMessage.objects
                    .select_related(
                        "integration",
                        "integration__branch",
                        "integration__organization",
                        "inbound_message",
                    )
                    .get(pk=message_id)
                )

            try:
                conversation = WhatsAppConversation.objects.filter(
                    integration=outbound.integration,
                    customer_phone=outbound.recipient,
                ).first()

                if conversation is None:
                    raise ValueError(
                        "The WhatsApp conversation could not be verified."
                    )

                # Meta's 24-hour customer-service window belongs to
                # the specific inbound message that generated this reply.
                # A newer message in the same conversation must not extend
                # the permitted window for an older queued reply.
                inbound_at = (
                    outbound.inbound_message.whatsapp_timestamp
                    or outbound.inbound_message.received_at
                )

                window_end = (
                    inbound_at
                    + timedelta(hours=WHATSAPP_WINDOW_HOURS)
                )

                if timezone.now() >= window_end:
                    raise ValueError(
                        "The WhatsApp customer-service window has expired. "
                        "An approved template is required for a new message."
                    )

                result = send_text_message(
                    integration=outbound.integration,
                    recipient=outbound.recipient,
                    message=outbound.message,
                )

            except Exception as exc:
                retryable = (
                    isinstance(exc, WhatsAppAPIError)
                    and exc.retryable
                )

                if retryable and outbound.attempts < MAX_ATTEMPTS:
                    delay_minutes = min(
                        60,
                        2 ** outbound.attempts,
                    )

                    outbound.status = (
                        WhatsAppOutboundMessage.Status.QUEUED
                    )
                    outbound.next_attempt_at = (
                        timezone.now()
                        + timedelta(minutes=delay_minutes)
                    )
                    retried += 1
                else:
                    outbound.status = (
                        WhatsAppOutboundMessage.Status.FAILED
                    )
                    failed += 1

                outbound.last_error = str(exc)[:4000]
                outbound.save(
                    update_fields=[
                        "status",
                        "next_attempt_at",
                        "last_error",
                        "updated_at",
                    ]
                )

                self.stderr.write(
                    f"Outbound {outbound.pk}: {outbound.last_error}"
                )
                continue

            outbound.status = WhatsAppOutboundMessage.Status.SENT
            outbound.sent_at = timezone.now()
            outbound.provider_message_id = (
                result.get("message_id") or ""
            )
            outbound.last_error = ""
            outbound.save(
                update_fields=[
                    "status",
                    "sent_at",
                    "provider_message_id",
                    "last_error",
                    "updated_at",
                ]
            )
            sent += 1

        self.stdout.write(
            self.style.SUCCESS(
                "WhatsApp outbox finished: "
                f"{sent} sent, {retried} scheduled for retry, "
                f"{failed} failed, {skipped} skipped."
            )
        )
