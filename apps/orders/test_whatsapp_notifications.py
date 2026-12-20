from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.menu.models import MenuCategory, MenuItem
from apps.orders.models import Order, OrderNotification
from apps.orders.services import (change_order_status, create_order, NOTIFICATION_EVENT_BY_STATUS)
from apps.restaurants.models import Branch, Membership, Organization
from apps.whatsapp.models import WhatsAppIntegration, WhatsAppMessage

from django.contrib.auth import get_user_model


User = get_user_model()


class WhatsAppOrderNotificationTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            email="wa-notification-owner@smartserve.test",
            password="TestPassword123!",
        )

        self.organization = Organization.objects.create(
            name="WhatsApp Notification Restaurant",
            business_name="WhatsApp Notification Restaurant",
        )

        self.branch = Branch.objects.create(
            organization=self.organization,
            name="Main Branch",
            branch_code="WA-NOTIFY",
        )

        Membership.objects.create(
            user=self.owner,
            organization=self.organization,
            branch=None,
            role=Membership.Role.OWNER,
        )

        self.category = MenuCategory.objects.create(
            organization=self.organization,
            name="Main Meals",
        )

        self.menu_item = MenuItem.objects.create(
            organization=self.organization,
            category=self.category,
            name="Test Jollof",
            sku="WA-NOTIFY-001",
            price=Decimal("50.00"),
        )

        self.integration = WhatsAppIntegration.objects.create(
            organization=self.organization,
            branch=self.branch,
            phone_number_id="123456789012345",
            business_account_id="123456789012345",
            is_active=True,
        )

    def create_order(self):
        return create_order(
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
            idempotency_key="wa-notification-order-001",
            created_by=self.owner,
            customer_name="Test Customer",
            customer_phone="233241234567",
        )

    def get_received_notification(self, order):
        return OrderNotification.objects.get(
            order=order,
            event=OrderNotification.Event.ORDER_RECEIVED,
            channel=OrderNotification.Channel.WHATSAPP,
        )

    def add_inbound_message(self, received_at):
        return WhatsAppMessage.objects.create(
            integration=self.integration,
            message_id=f"wamid-{received_at.timestamp()}",
            sender_phone="233241234567",
            message_type="text",
            text_body="Hello",
            whatsapp_timestamp=received_at,
            received_at=received_at,
        )

    def test_order_creation_queues_branch_whatsapp_notification(self):
        order = self.create_order()
        notification = self.get_received_notification(order)

        self.assertEqual(
            notification.status,
            OrderNotification.Status.QUEUED,
        )
        self.assertEqual(notification.recipient, "233241234567")
        self.assertEqual(
            notification.payload["whatsapp_integration_id"],
            self.integration.pk,
        )

    def test_status_change_queues_whatsapp_notification(self):
        order = self.create_order()

        change_order_status(
            order_id=order.pk,
            organization_id=self.organization.pk,
            new_status=Order.Status.ACCEPTED,
            changed_by=self.owner,
        )

        notification = OrderNotification.objects.get(
            order=order,
            event=OrderNotification.Event.ORDER_ACCEPTED,
            channel=OrderNotification.Channel.WHATSAPP,
        )

        self.assertEqual(
            notification.status,
            OrderNotification.Status.QUEUED,
        )

    def test_order_without_active_branch_integration_is_not_queued(self):
        self.integration.is_active = False
        self.integration.save(update_fields=["is_active"])

        order = self.create_order()

        self.assertFalse(
            OrderNotification.objects.filter(
                order=order,
                channel=OrderNotification.Channel.WHATSAPP,
            ).exists()
        )

    @patch("apps.whatsapp.services.send_text_message")
    def test_worker_sends_free_form_message_inside_24_hour_window(
        self,
        mocked_send,
    ):
        mocked_send.return_value = {
            "message_id": "wamid.sent-test",
        }

        order = self.create_order()
        notification = self.get_received_notification(order)
        self.add_inbound_message(timezone.now() - timedelta(hours=2))

        output = StringIO()
        call_command(
            "process_whatsapp_order_notifications",
            stdout=output,
        )

        notification.refresh_from_db()

        self.assertEqual(
            notification.status,
            OrderNotification.Status.SENT,
        )
        self.assertEqual(
            notification.provider_reference,
            "wamid.sent-test",
        )
        mocked_send.assert_called_once()

    @override_settings(
        WHATSAPP_ORDER_STATUS_TEMPLATE="smartserve_order_update",
        WHATSAPP_ORDER_STATUS_TEMPLATE_LANGUAGE="en",
    )
    @patch("apps.whatsapp.services.send_template_message")
    def test_worker_uses_approved_template_outside_24_hour_window(
        self,
        mocked_send,
    ):
        mocked_send.return_value = {
            "message_id": "wamid.template-test",
        }

        order = self.create_order()
        notification = self.get_received_notification(order)
        self.add_inbound_message(timezone.now() - timedelta(hours=25))

        output = StringIO()
        call_command(
            "process_whatsapp_order_notifications",
            stdout=output,
        )

        notification.refresh_from_db()

        self.assertEqual(
            notification.status,
            OrderNotification.Status.SENT,
        )
        mocked_send.assert_called_once()

        kwargs = mocked_send.call_args.kwargs
        self.assertEqual(
            kwargs["template_name"],
            "smartserve_order_update",
        )
        self.assertEqual(
            kwargs["components"][0]["type"],
            "body",
        )
        self.assertEqual(
            len(kwargs["components"][0]["parameters"]),
            3,
        )

    @patch("apps.whatsapp.services.send_text_message")
    @patch("apps.whatsapp.services.send_template_message")
    def test_worker_does_not_send_free_form_outside_window_without_template(
        self,
        mocked_template,
        mocked_text,
    ):
        order = self.create_order()
        notification = self.get_received_notification(order)
        self.add_inbound_message(timezone.now() - timedelta(hours=25))

        output = StringIO()
        call_command(
            "process_whatsapp_order_notifications",
            stdout=output,
        )

        notification.refresh_from_db()

        self.assertEqual(
            notification.status,
            OrderNotification.Status.FAILED,
        )
        mocked_text.assert_not_called()
        mocked_template.assert_not_called()
        self.assertIn("approved order-status template", notification.last_error)


    def test_worker_does_not_claim_the_same_notification_twice(self):
        from apps.orders.management.commands.process_whatsapp_order_notifications import (
            Command,
        )

        order = self.create_order()
        notification = self.get_received_notification(order)
        command = Command()

        claimed = command.claim_next_notification()
        second_claim = command.claim_next_notification()

        self.assertEqual(claimed.pk, notification.pk)
        self.assertEqual(claimed.status, OrderNotification.Status.PROCESSING)
        self.assertIsNone(second_claim)

        notification.refresh_from_db()
        self.assertEqual(notification.attempts, 1)

    def test_worker_recovers_stale_processing_notification(self):
        from apps.orders.management.commands.process_whatsapp_order_notifications import (
            Command,
        )

        order = self.create_order()
        notification = self.get_received_notification(order)
        notification.status = OrderNotification.Status.PROCESSING
        notification.attempts = 1
        notification.last_attempt_at = timezone.now() - timedelta(minutes=20)
        notification.save()

        recovered, abandoned = Command().recover_stale_notifications(
            stale_minutes=15,
            max_attempts=8,
        )

        notification.refresh_from_db()
        self.assertEqual(recovered, 1)
        self.assertEqual(abandoned, 0)
        self.assertEqual(notification.status, OrderNotification.Status.QUEUED)
        self.assertIn("Recovered", notification.last_error)

    @patch("apps.whatsapp.services.send_text_message")
    def test_worker_retries_retryable_meta_error(self, mocked_send):
        from apps.whatsapp.services import WhatsAppAPIError

        mocked_send.side_effect = WhatsAppAPIError(
            "Temporary Meta API failure",
            retryable=True,
        )

        order = self.create_order()
        notification = self.get_received_notification(order)
        self.add_inbound_message(timezone.now() - timedelta(hours=1))

        call_command(
            "process_whatsapp_order_notifications",
            stdout=StringIO(),
        )

        notification.refresh_from_db()
        self.assertEqual(notification.status, OrderNotification.Status.QUEUED)
        self.assertEqual(notification.attempts, 1)
        self.assertIsNotNone(notification.next_attempt_at)
        self.assertGreater(notification.next_attempt_at, timezone.now())
        self.assertIn("Temporary Meta API failure", notification.last_error)

    def test_all_order_statuses_have_lifecycle_notification_mappings(self):
        expected = {
            Order.Status.ACCEPTED: OrderNotification.Event.ORDER_ACCEPTED,
            Order.Status.PREPARING: OrderNotification.Event.ORDER_PREPARING,
            Order.Status.READY: OrderNotification.Event.ORDER_READY,
            Order.Status.COMPLETED: OrderNotification.Event.ORDER_COMPLETED,
            Order.Status.CANCELLED: OrderNotification.Event.ORDER_CANCELLED,
            Order.Status.REJECTED: OrderNotification.Event.ORDER_REJECTED,
        }

        for status, event in expected.items():
            with self.subTest(status=status):
                self.assertEqual(NOTIFICATION_EVENT_BY_STATUS[status], event)
