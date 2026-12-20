
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.menu.models import MenuCategory, MenuItem
from apps.orders.models import Order, OrderNotification
from apps.orders.services import create_order
from apps.restaurants.models import Branch, Membership, Organization


User = get_user_model()


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="SmartServe Test <test@smartserve.local>",
)
class NotificationWorkerTests(TestCase):

    def setUp(self):
        self.owner = User.objects.create_user(
            email="notification-owner@smartserve.test",
            password="TestPassword123!",
        )

        self.organization = Organization.objects.create(
            name="Notification Test Restaurant",
            business_name="Notification Test Restaurant",
        )

        self.branch = Branch.objects.create(
            organization=self.organization,
            name="Notification Test Branch",
            branch_code="NOTIFY",
        )

        Membership.objects.create(
            user=self.owner,
            organization=self.organization,
            branch=None,
            role=Membership.Role.OWNER,
        )

        self.category = MenuCategory.objects.create(
            organization=self.organization,
            name="Test Meals",
        )

        self.menu_item = MenuItem.objects.create(
            organization=self.organization,
            category=self.category,
            name="Test Jollof Rice",
            sku="NOTIFY-JOLLOF-001",
            price=Decimal("50.00"),
        )

    def create_notification(self):
        order = create_order(
            organization_id=self.organization.pk,
            branch_id=self.branch.pk,
            channel=Order.Channel.POS,
            order_type=Order.OrderType.TAKEAWAY,
            items=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": 1,
                }
            ],
            idempotency_key="notification-worker-test-001",
            created_by=self.owner,
            customer_name="Test Customer",
            customer_email="customer@smartserve.test",
        )

        notification = OrderNotification.objects.get(
            order=order,
            event=OrderNotification.Event.ORDER_RECEIVED,
            channel=OrderNotification.Channel.EMAIL,
        )

        return order, notification

    def test_worker_sends_email_and_marks_notification_sent(self):
        order, notification = self.create_notification()

        output = StringIO()

        call_command(
            "process_notifications",
            stdout=output,
        )

        notification.refresh_from_db()

        self.assertEqual(
            notification.status,
            OrderNotification.Status.SENT,
        )

        self.assertEqual(notification.attempts, 1)
        self.assertIsNotNone(notification.sent_at)
        self.assertIsNone(notification.next_attempt_at)
        self.assertEqual(notification.last_error, "")

        self.assertEqual(len(mail.outbox), 1)

        sent_email = mail.outbox[0]

        self.assertEqual(
            sent_email.to,
            ["customer@smartserve.test"],
        )

        self.assertEqual(
            sent_email.subject,
            notification.subject,
        )

        self.assertEqual(
            sent_email.body,
            notification.message,
        )

        self.assertIn(
            "Sent: 1",
            output.getvalue(),
        )

        self.assertEqual(notification.order_id, order.pk)

    @patch(
        "apps.orders.management.commands.process_notifications.send_mail"
    )
    def test_worker_schedules_retry_when_email_delivery_fails(
        self,
        mocked_send_mail,
    ):
        mocked_send_mail.side_effect = RuntimeError(
            "Simulated email delivery failure."
        )

        order, notification = self.create_notification()

        output = StringIO()

        call_command(
            "process_notifications",
            stdout=output,
        )

        notification.refresh_from_db()

        self.assertEqual(
            notification.status,
            OrderNotification.Status.QUEUED,
        )

        self.assertEqual(notification.attempts, 1)

        self.assertIsNone(notification.sent_at)

        self.assertIsNotNone(notification.next_attempt_at)

        self.assertGreater(
            notification.next_attempt_at,
            timezone.now(),
        )

        self.assertIn(
            "Simulated email delivery failure.",
            notification.last_error,
        )

        self.assertEqual(len(mail.outbox), 0)

        self.assertIn(
            "Scheduled for retry: 1",
            output.getvalue(),
        )

        self.assertEqual(notification.order_id, order.pk)

    @patch(
        "apps.orders.management.commands.process_notifications.send_mail"
    )
    def test_worker_marks_notification_failed_after_maximum_attempts(
        self,
        mocked_send_mail,
    ):
        mocked_send_mail.side_effect = RuntimeError(
            "Permanent test delivery failure."
        )

        order, notification = self.create_notification()

        output = StringIO()

        call_command(
            "process_notifications",
            max_attempts=1,
            stdout=output,
        )

        notification.refresh_from_db()

        self.assertEqual(
            notification.status,
            OrderNotification.Status.FAILED,
        )

        self.assertEqual(notification.attempts, 1)

        self.assertIsNone(notification.next_attempt_at)
        self.assertIsNone(notification.sent_at)

        self.assertIn(
            "Permanent test delivery failure.",
            notification.last_error,
        )

        self.assertIn(
            "Permanently failed: 1",
            output.getvalue(),
        )

        self.assertEqual(notification.order_id, order.pk)
