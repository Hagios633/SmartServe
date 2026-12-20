from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.management import call_command
import uuid

from django.test import TestCase
from django.utils import timezone

from apps.menu.models import MenuCategory, MenuItem
from apps.orders.models import Order, OrderStatusHistory, StaffNotification
from apps.orders.services import create_order
from apps.restaurants.models import Branch, Organization
from apps.whatsapp.conversation_service import process_incoming_message
from apps.whatsapp.models import (
    WhatsAppConversation,
    WhatsAppIntegration,
    WhatsAppMessage,
    WhatsAppOutboundMessage,
)


class WhatsAppCustomerCancellationTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Cancellation Test Restaurant",
            business_name="Cancellation Test Restaurant",
            status=Organization.Status.ACTIVE,
        )
        self.branch = Branch.objects.create(
            organization=self.organization,
            name="Main Branch",
            branch_code="CANCEL",
        )
        self.integration = WhatsAppIntegration.objects.create(
            organization=self.organization,
            branch=self.branch,
            phone_number_id="123456789012345",
            business_account_id="123456789012345",
            is_active=True,
        )
        self.category = MenuCategory.objects.create(
            organization=self.organization,
            name="Main Meals",
        )
        self.menu_item = MenuItem.objects.create(
            organization=self.organization,
            category=self.category,
            name="Jollof Rice",
            sku="CANCEL-JOLLOF-001",
            price=Decimal("50.00"),
            is_active=True,
        )
        self.phone = "233241234567"

    def create_conversation(self, **overrides):
        values = {
            "integration": self.integration,
            "customer_phone": self.phone,
            "profile_name": "Cancellation Customer",
            "status": WhatsAppConversation.Status.ACTIVE,
            "current_step": WhatsAppConversation.Step.CART,
            "context": {
                "cart": [
                    {
                        "menu_item_id": self.menu_item.pk,
                        "quantity": 1,
                        "modifier_option_ids": [],
                    }
                ]
            },
            "last_inbound_at": timezone.now(),
        }
        values.update(overrides)
        return WhatsAppConversation.objects.create(**values)

    def create_order(self, status=Order.Status.PENDING):
        order = create_order(
            organization_id=self.organization.pk,
            branch_id=self.branch.pk,
            channel=Order.Channel.WHATSAPP,
            order_type=Order.OrderType.TAKEAWAY,
            items=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": 1,
                }
            ],
            idempotency_key=f"wa-cancel-{uuid.uuid4().hex}",
            customer_name="Cancellation Customer",
            customer_phone=self.phone,
            created_by=None,
        )
        if status != Order.Status.PENDING:
            Order.objects.filter(pk=order.pk).update(status=status)
            order.refresh_from_db()
        return order

    def create_inbound(self, text):
        return WhatsAppMessage.objects.create(
            integration=self.integration,
            message_id=f"wamid-{uuid.uuid4().hex}",
            sender_phone=self.phone,
            profile_name="Cancellation Customer",
            message_type="text",
            text_body=text,
            status=WhatsAppMessage.Status.RECEIVED,
        )

    def send(self, text, conversation=None):
        conversation = conversation or self.create_conversation()
        inbound = self.create_inbound(text)
        process_incoming_message(
            integration=self.integration,
            sender_phone=self.phone,
            message_text=text,
            profile_name="Cancellation Customer",
            inbound_message=inbound,
        )
        conversation.refresh_from_db()
        return conversation, inbound

    def test_customer_cancels_before_order_and_cart_is_cleared(self):
        conversation = self.create_conversation(
            current_step=WhatsAppConversation.Step.MENU_ITEM,
        )

        conversation, inbound = self.send("I changed my mind, cancel", conversation)

        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(
            conversation.status,
            WhatsAppConversation.Status.CANCELLED,
        )
        self.assertEqual(conversation.context, {"cart": []})
        self.assertEqual(
            inbound.outbound_reply.status,
            WhatsAppOutboundMessage.Status.QUEUED,
        )
        self.assertIn("no order was placed", inbound.outbound_reply.message)

    def test_customer_cancels_during_checkout_without_creating_order(self):
        conversation = self.create_conversation(
            current_step=WhatsAppConversation.Step.CUSTOMER_DETAILS,
            context={
                "cart": [{"menu_item_id": self.menu_item.pk, "quantity": 1}],
                "order_type": Order.OrderType.TAKEAWAY,
            },
        )

        conversation, inbound = self.send("cancel my order", conversation)

        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(
            conversation.status,
            WhatsAppConversation.Status.CANCELLED,
        )
        self.assertEqual(conversation.context, {"cart": []})
        self.assertIn("no order was placed", inbound.outbound_reply.message)

    def test_confirmation_option_two_cancels_before_order_creation(self):
        conversation = self.create_conversation(
            current_step=WhatsAppConversation.Step.CONFIRMATION,
            context={
                "cart": [{"menu_item_id": self.menu_item.pk, "quantity": 1}],
                "customer_name": "Cancellation Customer",
                "order_type": Order.OrderType.TAKEAWAY,
            },
        )

        conversation, inbound = self.send("2", conversation)

        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(
            conversation.status,
            WhatsAppConversation.Status.CANCELLED,
        )
        self.assertEqual(conversation.context, {"cart": []})
        self.assertTrue(inbound.outbound_reply.message)

    def test_pending_order_is_cancelled_and_status_history_is_recorded(self):
        order = self.create_order()
        conversation = self.create_conversation(
            status=WhatsAppConversation.Status.COMPLETED,
            current_step=WhatsAppConversation.Step.COMPLETED,
            context={},
            order=order,
        )

        conversation, inbound = self.send("please cancel", conversation)

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        history = OrderStatusHistory.objects.filter(
            order=order,
            new_status=Order.Status.CANCELLED,
        ).order_by("-pk").first()
        self.assertIsNone(history.changed_by)
        self.assertIn("Customer cancelled through WhatsApp", history.note)
        self.assertFalse(StaffNotification.objects.filter(order=order).exists())
        self.assertIn("cancelled successfully", inbound.outbound_reply.message)
        self.assertEqual(conversation.order_id, order.pk)

    def test_accepted_preparing_and_ready_orders_create_staff_alerts(self):
        statuses = [
            Order.Status.ACCEPTED,
            Order.Status.PREPARING,
            Order.Status.READY,
        ]

        for status in statuses:
            with self.subTest(status=status):
                order = self.create_order(status=status)
                conversation = self.create_conversation(
                    status=WhatsAppConversation.Status.COMPLETED,
                    current_step=WhatsAppConversation.Step.COMPLETED,
                    context={},
                    order=order,
                )

                conversation, inbound = self.send("cancel this order", conversation)

                order.refresh_from_db()
                self.assertEqual(order.status, status)
                alert = StaffNotification.objects.get(
                    order=order,
                    event=StaffNotification.Event.CUSTOMER_CANCELLATION_REQUEST,
                )
                self.assertEqual(alert.status, StaffNotification.Status.OPEN)
                self.assertEqual(alert.branch_id, self.branch.pk)
                self.assertIn(order.order_number, alert.message)
                self.assertIn("staff review", inbound.outbound_reply.message)
                self.assertEqual(conversation.order_id, order.pk)
                conversation.delete()

    def test_completed_order_cannot_be_cancelled_and_does_not_create_alert(self):
        order = self.create_order(status=Order.Status.COMPLETED)
        conversation = self.create_conversation(
            status=WhatsAppConversation.Status.COMPLETED,
            current_step=WhatsAppConversation.Step.COMPLETED,
            context={},
            order=order,
        )

        conversation, inbound = self.send("cancel", conversation)

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertFalse(StaffNotification.objects.filter(order=order).exists())
        self.assertIn("can no longer be cancelled", inbound.outbound_reply.message)

    def test_cancel_suppresses_older_queued_replies(self):
        older_inbound = self.create_inbound("Hello")
        older_inbound.received_at = timezone.now() - timedelta(seconds=10)
        older_inbound.save(update_fields=["received_at"])
        older_outbound = WhatsAppOutboundMessage.objects.create(
            inbound_message=older_inbound,
            integration=self.integration,
            recipient=self.phone,
            message="An outdated menu prompt",
        )
        conversation = self.create_conversation()

        conversation, cancellation_inbound = self.send(
            "cancel everything",
            conversation,
        )

        older_outbound.refresh_from_db()
        self.assertEqual(
            older_outbound.status,
            WhatsAppOutboundMessage.Status.SUPPRESSED,
        )
        self.assertEqual(
            cancellation_inbound.outbound_reply.status,
            WhatsAppOutboundMessage.Status.QUEUED,
        )

    @patch(
        "apps.whatsapp.management.commands."
        "process_whatsapp_outbox.send_text_message"
    )
    def test_outbox_worker_does_not_send_suppressed_replies(self, send_message):
        older_inbound = self.create_inbound("Old prompt")
        outbound = WhatsAppOutboundMessage.objects.create(
            inbound_message=older_inbound,
            integration=self.integration,
            recipient=self.phone,
            message="Obsolete prompt",
            status=WhatsAppOutboundMessage.Status.SUPPRESSED,
        )

        call_command("process_whatsapp_outbox")

        outbound.refresh_from_db()
        self.assertEqual(
            outbound.status,
            WhatsAppOutboundMessage.Status.SUPPRESSED,
        )
        send_message.assert_not_called()

    def test_customer_can_restart_after_cancellation(self):
        conversation = self.create_conversation()
        conversation, _ = self.send("cancel", conversation)

        restart_inbound = self.create_inbound("Hello again")
        process_incoming_message(
            integration=self.integration,
            sender_phone=self.phone,
            message_text="Hello again",
            profile_name="Cancellation Customer",
            inbound_message=restart_inbound,
        )

        conversation.refresh_from_db()
        self.assertEqual(
            conversation.status,
            WhatsAppConversation.Status.ACTIVE,
        )
        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.CATEGORY,
        )
        self.assertIsNone(conversation.order_id)
