
import hashlib
import hmac
import json

from datetime import datetime, timezone as datetime_timezone
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from .views import (
    MAX_WEBHOOK_BODY_SIZE,
    _extract_message_text,
    _parse_whatsapp_timestamp,
)


WEBHOOK_URL = "/webhooks/whatsapp/webhook/"


@override_settings(
    WHATSAPP_VERIFY_TOKEN="smartserve-test-verification-token",
    WHATSAPP_APP_SECRET="smartserve-test-app-secret",
)
class WhatsAppWebhookTests(SimpleTestCase):
    def setUp(self):
        self.payload = {
            "object": "whatsapp_business_account",
            "entry": [],
        }

    def sign_payload(self, body):
        signature = hmac.new(
            key=b"smartserve-test-app-secret",
            msg=body,
            digestmod=hashlib.sha256,
        ).hexdigest()

        return f"sha256={signature}"

    def post_signed_payload(self, payload):
        body = json.dumps(payload).encode("utf-8")

        return self.client.post(
            WEBHOOK_URL,
            data=body,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256=self.sign_payload(body),
        )

    # --------------------------------------------------
    # WEBHOOK SUBSCRIPTION VERIFICATION
    # --------------------------------------------------

    def test_valid_meta_verification_returns_challenge(self):
        response = self.client.get(
            WEBHOOK_URL,
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "smartserve-test-verification-token",
                "hub.challenge": "123456789",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode(), "123456789")

    def test_invalid_verification_token_is_rejected(self):
        response = self.client.get(
            WEBHOOK_URL,
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "incorrect-token",
                "hub.challenge": "123456789",
            },
        )

        self.assertEqual(response.status_code, 403)

    def test_invalid_verification_mode_is_rejected(self):
        response = self.client.get(
            WEBHOOK_URL,
            {
                "hub.mode": "invalid",
                "hub.verify_token": "smartserve-test-verification-token",
                "hub.challenge": "123456789",
            },
        )

        self.assertEqual(response.status_code, 403)

    def test_missing_verification_configuration_returns_503(self):
        with override_settings(WHATSAPP_VERIFY_TOKEN=""):
            response = self.client.get(
                WEBHOOK_URL,
                {
                    "hub.mode": "subscribe",
                    "hub.verify_token": "smartserve-test-verification-token",
                    "hub.challenge": "123456789",
                },
            )

        self.assertEqual(response.status_code, 503)

    # --------------------------------------------------
    # SIGNATURE VALIDATION
    # --------------------------------------------------

    def test_post_without_signature_is_rejected(self):
        response = self.client.post(
            WEBHOOK_URL,
            data=json.dumps(self.payload),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)

    def test_post_with_invalid_signature_is_rejected(self):
        response = self.client.post(
            WEBHOOK_URL,
            data=json.dumps(self.payload),
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256="sha256=invalid-signature",
        )

        self.assertEqual(response.status_code, 403)

    def test_post_with_valid_signature_is_accepted(self):
        with patch(
            "apps.whatsapp.views._process_webhook_payload",
            return_value=(1, 0, 0),
        ) as process_payload:
            response = self.post_signed_payload(self.payload)

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            response.json(),
            {
                "status": "ok",
                "received": 1,
                "duplicates": 0,
                "ignored": 0,
            },
        )

        process_payload.assert_called_once_with(self.payload)

    def test_duplicate_message_response_is_reported(self):
        with patch(
            "apps.whatsapp.views._process_webhook_payload",
            return_value=(0, 1, 0),
        ):
            response = self.post_signed_payload(self.payload)

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            response.json()["duplicates"],
            1,
        )

    def test_processing_failure_returns_500(self):
        with patch(
            "apps.whatsapp.views._process_webhook_payload",
            side_effect=RuntimeError("Database unavailable"),
        ):
            response = self.post_signed_payload(self.payload)

        self.assertEqual(response.status_code, 500)

    def test_missing_app_secret_rejects_webhook(self):
        with override_settings(WHATSAPP_APP_SECRET=""):
            response = self.post_signed_payload(self.payload)

        self.assertEqual(response.status_code, 403)

    # --------------------------------------------------
    # PAYLOAD VALIDATION
    # --------------------------------------------------

    def test_invalid_json_is_rejected(self):
        body = b"{invalid-json"

        response = self.client.post(
            WEBHOOK_URL,
            data=body,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256=self.sign_payload(body),
        )

        self.assertEqual(response.status_code, 400)

    def test_non_object_json_is_rejected(self):
        body = json.dumps(["not", "an", "object"]).encode("utf-8")

        response = self.client.post(
            WEBHOOK_URL,
            data=body,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256=self.sign_payload(body),
        )

        self.assertEqual(response.status_code, 400)

    def test_unsupported_webhook_object_is_rejected(self):
        payload = {
            "object": "unsupported_object",
            "entry": [],
        }

        response = self.post_signed_payload(payload)

        self.assertEqual(response.status_code, 400)

    def test_oversized_webhook_payload_is_rejected(self):
        body = b"x" * (MAX_WEBHOOK_BODY_SIZE + 1)

        response = self.client.post(
            WEBHOOK_URL,
            data=body,
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 413)

    def test_get_and_post_are_the_only_supported_methods(self):
        response = self.client.put(
            WEBHOOK_URL,
            data="{}",
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 405)

    # --------------------------------------------------
    # MESSAGE EXTRACTION
    # --------------------------------------------------

    def test_extracts_text_message(self):
        message = {
            "type": "text",
            "text": {
                "body": "I want to order food.",
            },
        }

        self.assertEqual(
            _extract_message_text(message),
            "I want to order food.",
        )

    def test_extracts_interactive_button_reply(self):
        message = {
            "type": "interactive",
            "interactive": {
                "type": "button_reply",
                "button_reply": {
                    "title": "Place order",
                },
            },
        }

        self.assertEqual(
            _extract_message_text(message),
            "Place order",
        )

    def test_extracts_interactive_list_reply(self):
        message = {
            "type": "interactive",
            "interactive": {
                "type": "list_reply",
                "list_reply": {
                    "title": "View menu",
                },
            },
        }

        self.assertEqual(
            _extract_message_text(message),
            "View menu",
        )

    def test_unknown_message_type_returns_empty_text(self):
        message = {
            "type": "image",
            "image": {
                "id": "image-id",
            },
        }

        self.assertEqual(
            _extract_message_text(message),
            "",
        )

    # --------------------------------------------------
    # WHATSAPP TIMESTAMP
    # --------------------------------------------------

    def test_parses_valid_whatsapp_timestamp(self):
        result = _parse_whatsapp_timestamp("1700000000")

        self.assertIsNotNone(result)

        self.assertEqual(
            result,
            datetime.fromtimestamp(
                1700000000,
                tz=datetime_timezone.utc,
            ),
        )

    def test_invalid_whatsapp_timestamp_returns_none(self):
        self.assertIsNone(
            _parse_whatsapp_timestamp("invalid-timestamp")
        )

    def test_missing_whatsapp_timestamp_returns_none(self):
        self.assertIsNone(
            _parse_whatsapp_timestamp(None)
        )
