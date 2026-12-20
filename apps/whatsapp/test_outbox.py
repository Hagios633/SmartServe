from datetime import timedelta
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.orders.models import Order
from apps.whatsapp.models import (
    WhatsAppConversation,
    WhatsAppIntegration,
    WhatsAppMessage,
    WhatsAppOutboundMessage,
)
from apps.whatsapp.services import WhatsAppAPIError
from apps.whatsapp.test_conversations import (
    WhatsAppConversationServiceTests,
)
from apps.whatsapp.views import _dispatch_incoming_message


class WhatsAppOutboxReliabilityTests(TestCase):
    """
    Reliability tests reuse the existing conversation fixtures.
    The existing conversation test class is not subclassed, so its
    tests are not discovered or executed a second time.
    """

    def setUp(self):
        WhatsAppConversationServiceTests.setUp(self)

        self.integration = self.integration
        self.phone = "+233240000001"

    def create_inbound(self, message_id, text="Hello"):
        return WhatsAppMessage.objects.create(
            integration=self.integration,
            message_id=message_id,
            sender_phone=self.phone,
            profile_name="Outbox Test",
            message_type="text",
            text_body=text,
            status=WhatsAppMessage.Status.RECEIVED,
        )

    def create_conversation(self, last_inbound_at=None):
        return WhatsAppConversation.objects.create(
            integration=self.integration,
            customer_phone=self.phone,
            profile_name="Outbox Test",
            last_inbound_at=last_inbound_at or timezone.now(),
            expires_at=timezone.now() + timedelta(hours=24),
        )

    def create_outbound(self, inbound, message="Test reply"):
        return WhatsAppOutboundMessage.objects.create(
            inbound_message=inbound,
            integration=self.integration,
            recipient=self.phone,
            message=message,
        )

    @patch("apps.whatsapp.conversation_service.process_incoming_message")
    def test_duplicate_inbound_delivery_is_claimed_only_once(
        self,
        process_message,
    ):
        inbound = self.create_inbound("wamid-outbox-duplicate")

        first_result = _dispatch_incoming_message(inbound)
        second_result = _dispatch_incoming_message(inbound)

        inbound.refresh_from_db()

        self.assertTrue(first_result)
        self.assertFalse(second_result)
        self.assertEqual(process_message.call_count, 1)
        self.assertEqual(
            inbound.status,
            WhatsAppMessage.Status.PROCESSED,
        )

    @patch(
        "apps.whatsapp.management.commands."
        "process_whatsapp_outbox.send_text_message"
    )
    def test_queued_reply_is_sent_and_provider_id_is_saved(
        self,
        send_message,
    ):
        send_message.return_value = {
            "message_id": "wamid-provider-success",
            "recipient": self.phone,
        }

        self.create_conversation()
        inbound = self.create_inbound("wamid-outbox-success")
        outbound = self.create_outbound(inbound)

        call_command("process_whatsapp_outbox")

        outbound.refresh_from_db()

        self.assertEqual(
            outbound.status,
            WhatsAppOutboundMessage.Status.SENT,
        )
        self.assertEqual(
            outbound.provider_message_id,
            "wamid-provider-success",
        )
        self.assertIsNotNone(outbound.sent_at)
        send_message.assert_called_once()

    @patch(
        "apps.whatsapp.management.commands."
        "process_whatsapp_outbox.send_text_message"
    )
    def test_transient_send_failure_is_scheduled_for_retry(
        self,
        send_message,
    ):
        error = WhatsAppAPIError("Temporary Meta API failure")
        error.retryable = True
        send_message.side_effect = error

        self.create_conversation()
        inbound = self.create_inbound("wamid-outbox-retry")
        outbound = self.create_outbound(inbound)

        call_command("process_whatsapp_outbox")

        outbound.refresh_from_db()

        self.assertEqual(
            outbound.status,
            WhatsAppOutboundMessage.Status.QUEUED,
        )
        self.assertEqual(outbound.attempts, 1)
        self.assertIsNotNone(outbound.last_attempt_at)
        self.assertGreater(
            outbound.next_attempt_at,
            timezone.now(),
        )
        self.assertIn("Temporary Meta API failure", outbound.last_error)

    @patch(
        "apps.whatsapp.management.commands."
        "process_whatsapp_outbox.send_text_message"
    )
    def test_stale_processing_message_is_recovered(
        self,
        send_message,
    ):
        send_message.return_value = {
            "message_id": "wamid-recovered",
            "recipient": self.phone,
        }

        self.create_conversation()
        inbound = self.create_inbound("wamid-outbox-stale")

        outbound = self.create_outbound(inbound)
        outbound.status = WhatsAppOutboundMessage.Status.PROCESSING
        outbound.attempts = 1
        outbound.last_attempt_at = (
            timezone.now() - timedelta(minutes=20)
        )
        outbound.save()

        call_command("process_whatsapp_outbox")

        outbound.refresh_from_db()

        self.assertEqual(
            outbound.status,
            WhatsAppOutboundMessage.Status.SENT,
        )
        self.assertEqual(outbound.attempts, 2)
        send_message.assert_called_once()

    @patch(
        "apps.whatsapp.management.commands."
        "process_whatsapp_outbox.send_text_message"
    )
    def test_expired_customer_service_window_blocks_free_form_send(
        self,
        send_message,
    ):
        # The conversation has a newer inbound activity, but this
        # particular queued reply was generated by an older message.
        self.create_conversation(last_inbound_at=timezone.now())
        inbound = self.create_inbound("wamid-outbox-expired")
        inbound.whatsapp_timestamp = (
            timezone.now() - timedelta(hours=25)
        )
        inbound.save(update_fields=["whatsapp_timestamp"])
        outbound = self.create_outbound(inbound)

        call_command("process_whatsapp_outbox")

        outbound.refresh_from_db()

        self.assertEqual(
            outbound.status,
            WhatsAppOutboundMessage.Status.FAILED,
        )
        self.assertIn(
            "window has expired",
            outbound.last_error,
        )
        send_message.assert_not_called()

    @patch(
        "apps.whatsapp.management.commands."
        "process_whatsapp_outbox.send_text_message"
    )
    def test_send_failure_does_not_create_another_order(
        self,
        send_message,
    ):
        send_message.side_effect = RuntimeError(
            "Simulated outbound delivery failure"
        )

        self.create_conversation()
        inbound = self.create_inbound("wamid-outbox-no-duplicate-order")
        outbound = self.create_outbound(inbound)

        orders_before = Order.objects.count()

        call_command("process_whatsapp_outbox")

        outbound.refresh_from_db()

        self.assertEqual(
            outbound.status,
            WhatsAppOutboundMessage.Status.FAILED,
        )
        self.assertEqual(Order.objects.count(), orders_before)
        send_message.assert_called_once()
