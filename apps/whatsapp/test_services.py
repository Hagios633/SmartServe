
import json

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

from .services import (
    WhatsAppAPIError,
    _validate_recipient,
    send_template_message,
    send_text_message,
)


def make_integration(
    active=True,
    branch_active=True,
    organization_status="ACTIVE",
):
    return SimpleNamespace(
        pk=1,
        phone_number_id="123456789012345",
        is_active=active,
        branch=SimpleNamespace(
            is_active=branch_active,
        ),
        organization=SimpleNamespace(
            status=organization_status,
        ),
    )


class WhatsAppServiceTests(SimpleTestCase):

    def setUp(self):
        self.integration = make_integration()

    def mock_successful_response(self):
        response = MagicMock()

        response.read.return_value = json.dumps({
            "messaging_product": "whatsapp",
            "contacts": [
                {
                    "input": "233241234567",
                    "wa_id": "233241234567",
                }
            ],
            "messages": [
                {
                    "id": "wamid.test-message-id",
                }
            ],
        }).encode("utf-8")

        response.__enter__.return_value = response

        return response

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="test-access-token",
        WHATSAPP_GRAPH_API_VERSION="v25.0",
    )
    @patch("apps.whatsapp.services.urlopen")
    def test_sends_text_message(self, mocked_urlopen):
        mocked_urlopen.return_value = self.mock_successful_response()

        result = send_text_message(
            integration=self.integration,
            recipient="+233 24 123 4567",
            message="Your order has been received.",
        )

        self.assertEqual(
            result["message_id"],
            "wamid.test-message-id",
        )

        request = mocked_urlopen.call_args.args[0]

        self.assertEqual(
            request.full_url,
            "https://graph.facebook.com/v25.0/123456789012345/messages",
        )

        self.assertEqual(
            request.get_header("Authorization"),
            "Bearer test-access-token",
        )

        payload = json.loads(request.data.decode("utf-8"))

        self.assertEqual(
            payload["messaging_product"],
            "whatsapp",
        )

        self.assertEqual(
            payload["to"],
            "233241234567",
        )

        self.assertEqual(
            payload["text"]["body"],
            "Your order has been received.",
        )

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="test-access-token",
        WHATSAPP_GRAPH_API_VERSION="v25.0",
    )
    @patch("apps.whatsapp.services.urlopen")
    def test_sends_template_message(self, mocked_urlopen):
        mocked_urlopen.return_value = self.mock_successful_response()

        result = send_template_message(
            integration=self.integration,
            recipient="233241234567",
            template_name="order_confirmation",
            language_code="en",
        )

        self.assertEqual(
            result["message_id"],
            "wamid.test-message-id",
        )

        request = mocked_urlopen.call_args.args[0]

        payload = json.loads(request.data.decode("utf-8"))

        self.assertEqual(
            payload["type"],
            "template",
        )

        self.assertEqual(
            payload["template"]["name"],
            "order_confirmation",
        )

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="",
    )
    def test_missing_access_token_is_rejected(self):
        with self.assertRaises(WhatsAppAPIError):
            send_text_message(
                self.integration,
                "233241234567",
                "Hello",
            )

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="test-access-token",
    )
    def test_inactive_integration_is_rejected(self):
        integration = make_integration(active=False)

        with self.assertRaises(ValueError):
            send_text_message(
                integration,
                "233241234567",
                "Hello",
            )

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="test-access-token",
    )
    def test_inactive_branch_is_rejected(self):
        integration = make_integration(branch_active=False)

        with self.assertRaises(ValueError):
            send_text_message(
                integration,
                "233241234567",
                "Hello",
            )

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="test-access-token",
    )
    def test_suspended_organization_is_rejected(self):
        integration = make_integration(
            organization_status="SUSPENDED",
        )

        with self.assertRaises(ValueError):
            send_text_message(
                integration,
                "233241234567",
                "Hello",
            )

    def test_phone_number_normalization(self):
        self.assertEqual(
            _validate_recipient("+233 24 123 4567"),
            "233241234567",
        )

    def test_invalid_phone_number_is_rejected(self):
        with self.assertRaises(ValueError):
            _validate_recipient("not-a-phone-number")

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="test-access-token",
    )
    def test_empty_text_message_is_rejected(self):
        with self.assertRaises(ValueError):
            send_text_message(
                self.integration,
                "233241234567",
                "   ",
            )

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="test-access-token",
    )
    def test_text_message_over_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            send_text_message(
                self.integration,
                "233241234567",
                "A" * 4097,
            )

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="test-access-token",
    )
    def test_invalid_template_name_is_rejected(self):
        with self.assertRaises(ValueError):
            send_template_message(
                self.integration,
                "233241234567",
                "Invalid Template Name",
            )

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="test-access-token",
    )
    @patch("apps.whatsapp.services.urlopen")
    def test_network_failure_is_reported_as_retryable(
        self,
        mocked_urlopen,
    ):
        from urllib.error import URLError

        mocked_urlopen.side_effect = URLError("Network unavailable")

        with self.assertRaises(WhatsAppAPIError) as context:
            send_text_message(
                self.integration,
                "233241234567",
                "Hello",
            )

        self.assertTrue(context.exception.retryable)
