
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from apps.orders.models import OrderNotification


class Command(BaseCommand):
    help = (
        "Process queued SmartServe customer email notifications "
        "and retry temporary delivery failures."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=100,
            help="Maximum notifications to process in this run.",
        )

        parser.add_argument(
            "--max-attempts",
            type=int,
            default=5,
            help="Maximum delivery attempts per notification.",
        )

        parser.add_argument(
            "--stale-minutes",
            type=int,
            default=30,
            help=(
                "Minutes after which an abandoned PROCESSING "
                "notification can be recovered."
            ),
        )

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
            stale_minutes=stale_minutes,
            max_attempts=max_attempts,
        )

        if recovered:
            self.stdout.write(
                self.style.WARNING(
                    f"Recovered {recovered} abandoned notification(s)."
                )
            )

        if abandoned:
            self.stdout.write(
                self.style.ERROR(
                    f"Marked {abandoned} notification(s) as failed "
                    "because they had exhausted their attempts."
                )
            )

        processed = 0
        sent = 0
        retried = 0
        failed = 0

        while processed < limit:
            notification = self.claim_next_notification()

            if notification is None:
                break

            processed += 1

            try:
                self.deliver_notification(notification)

                notification.status = OrderNotification.Status.SENT
                notification.sent_at = timezone.now()
                notification.next_attempt_at = None
                notification.last_error = ""
                notification.save(
                    update_fields=[
                        "status",
                        "sent_at",
                        "next_attempt_at",
                        "last_error",
                        "updated_at",
                    ]
                )

                sent += 1

                self.stdout.write(
                    self.style.SUCCESS(
                        f"Sent notification #{notification.pk} "
                        f"to {notification.recipient}."
                    )
                )

            except Exception as exc:
                error_message = str(exc).strip() or exc.__class__.__name__

                notification.last_error = error_message[:5000]

                if notification.attempts < max_attempts:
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
                            f"Notification #{notification.pk} failed. "
                            f"Retry scheduled in {retry_minutes} minute(s). "
                            f"Error: {error_message}"
                        )
                    )
                else:
                    notification.status = OrderNotification.Status.FAILED
                    notification.next_attempt_at = None
                    failed += 1

                    self.stdout.write(
                        self.style.ERROR(
                            f"Notification #{notification.pk} permanently "
                            f"failed after {notification.attempts} attempt(s). "
                            f"Error: {error_message}"
                        )
                    )

                notification.save(
                    update_fields=[
                        "status",
                        "next_attempt_at",
                        "last_error",
                        "updated_at",
                    ]
                )

        self.stdout.write("")
        self.stdout.write(
            self.style.SUCCESS(
                "Notification processing complete."
            )
        )
        self.stdout.write(f"Processed: {processed}")
        self.stdout.write(f"Sent: {sent}")
        self.stdout.write(f"Scheduled for retry: {retried}")
        self.stdout.write(f"Permanently failed: {failed}")

        if processed == 0:
            self.stdout.write(
                "No due email notifications were waiting in the queue."
            )

    def recover_stale_notifications(self, stale_minutes, max_attempts):
        now = timezone.now()
        cutoff = now - timedelta(minutes=stale_minutes)

        stale_notifications = OrderNotification.objects.filter(
            channel=OrderNotification.Channel.EMAIL,
            status=OrderNotification.Status.PROCESSING,
        ).filter(
            Q(last_attempt_at__isnull=True)
            | Q(last_attempt_at__lt=cutoff)
        )

        with transaction.atomic():
            abandoned = stale_notifications.filter(
                attempts__gte=max_attempts,
            ).update(
                status=OrderNotification.Status.FAILED,
                next_attempt_at=None,
                last_error=(
                    "Processing was interrupted and the maximum "
                    "number of attempts had already been reached."
                ),
            )

            recovered = stale_notifications.filter(
                attempts__lt=max_attempts,
            ).update(
                status=OrderNotification.Status.QUEUED,
                next_attempt_at=now,
                last_error=(
                    "Recovered after an interrupted notification "
                    "processing attempt."
                ),
            )

        return recovered, abandoned

    def claim_next_notification(self):
        now = timezone.now()

        eligible = OrderNotification.objects.filter(
            channel=OrderNotification.Channel.EMAIL,
            status=OrderNotification.Status.QUEUED,
        ).filter(
            Q(next_attempt_at__isnull=True)
            | Q(next_attempt_at__lte=now)
        ).order_by(
            "created_at",
            "id",
        )

        with transaction.atomic():
            if connection.features.has_select_for_update_skip_locked:
                eligible = eligible.select_for_update(skip_locked=True)
            else:
                eligible = eligible.select_for_update()

            notification = eligible.first()

            if notification is None:
                return None

            notification.status = OrderNotification.Status.PROCESSING
            notification.attempts += 1
            notification.last_attempt_at = now

            notification.save(
                update_fields=[
                    "status",
                    "attempts",
                    "last_attempt_at",
                    "updated_at",
                ]
            )

        return notification

    def deliver_notification(self, notification):
        recipient = notification.recipient.strip()

        if not recipient:
            raise ValueError(
                "Notification has no recipient email address."
            )

        if not notification.subject.strip():
            raise ValueError(
                "Notification has an empty email subject."
            )

        if not notification.message.strip():
            raise ValueError(
                "Notification has an empty email message."
            )

        sent_count = send_mail(
            subject=notification.subject,
            message=notification.message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient],
            fail_silently=False,
        )

        if sent_count != 1:
            raise RuntimeError(
                "The email backend did not confirm delivery."
            )
