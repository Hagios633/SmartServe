
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings


class WhatsAppAPIError(Exception):
    """
    Represents an error returned by Meta or a connection failure.
    """

    def __init__(
        self,
        message,
        http_status=None,
        error_code=None,
        retryable=False,
        details=None,
        fbtrace_id=None,
    ):
        super().__init__(message)

        self.http_status = http_status
        self.error_code = error_code
        self.retryable = retryable
        self.details = details
        self.fbtrace_id = fbtrace_id


def _validate_recipient(recipient):
    """
    Normalize an international phone number.

    The WhatsApp API expects the country code and number without
    spaces, brackets, or a leading plus sign.
    """
    if not isinstance(recipient, str):
        raise ValueError("Recipient phone number must be text.")

    normalized = re.sub(r"[\s()+-]", "", recipient)

    if not normalized.isdigit():
        raise ValueError(
            "Recipient must contain a valid international phone number."
        )

    if not 8 <= len(normalized) <= 15:
        raise ValueError(
            "Recipient phone number must contain between 8 and 15 digits."
        )

    return normalized


def _get_api_configuration(integration, access_token=None):
    """
    Resolve the API configuration without storing secrets in the database.
    """
    if integration is None:
        raise ValueError("A WhatsApp integration is required.")

    if not integration.pk:
        raise ValueError(
            "The WhatsApp integration must be saved before sending messages."
        )

    if not integration.is_active:
        raise ValueError("This WhatsApp integration is inactive.")

    if not integration.branch.is_active:
        raise ValueError("The associated branch is inactive.")

    if getattr(integration.organization, "is_archived", False) or integration.organization.status not in ("TRIAL", "ACTIVE"):
        raise ValueError(
            "This organization's subscription does not allow messaging."
        )

    token = access_token or getattr(
        settings,
        "WHATSAPP_ACCESS_TOKEN",
        "",
    )

    if not token:
        raise WhatsAppAPIError(
            "WhatsApp access token is not configured."
        )

    phone_number_id = str(integration.phone_number_id).strip()

    if not phone_number_id.isdigit():
        raise ValueError(
            "The integration has an invalid WhatsApp phone number ID."
        )

    version = getattr(
        settings,
        "WHATSAPP_GRAPH_API_VERSION",
        "v25.0",
    )

    if not re.fullmatch(r"v\d+\.\d+", version):
        raise ValueError("Invalid WhatsApp Graph API version.")

    return token, phone_number_id, version


def _extract_api_error(response_data):
    """
    Extract useful error information without exposing access tokens.
    """
    error = response_data.get("error", {})

    if not isinstance(error, dict):
        error = {}

    code = error.get("code")
    error_data = error.get("error_data", {})

    if not isinstance(error_data, dict):
        error_data = {}

    message = error.get(
        "message",
        "WhatsApp API request failed.",
    )

    details = error_data.get("details")

    retryable_codes = {
        80007,
        130429,
        131056,
    }

    retryable = (
        code in retryable_codes
        if isinstance(code, int)
        else False
    )

    return (
        message,
        code,
        retryable,
        details,
        error.get("fbtrace_id"),
    )


def _send_message(
    integration,
    payload,
    access_token=None,
    timeout=20,
):
    """
    Send a message through the Meta WhatsApp Cloud API.

    Returns the Meta message ID and recipient information.

    access_token is optional. If omitted, the application-level
    WHATSAPP_ACCESS_TOKEN setting is used.
    """
    token, phone_number_id, version = _get_api_configuration(
        integration,
        access_token=access_token,
    )

    url = (
        f"https://graph.facebook.com/"
        f"{version}/{phone_number_id}/messages"
    )

    request_payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        **payload,
    }

    body = json.dumps(
        request_payload,
        ensure_ascii=False,
    ).encode("utf-8")

    request = Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )

    try:
        with urlopen(request, timeout=timeout) as response:
            response_body = response.read().decode("utf-8")

            response_data = json.loads(response_body)

    except HTTPError as exc:
        try:
            response_body = exc.read().decode("utf-8")
            response_data = json.loads(response_body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            response_data = {}

        (
            message,
            error_code,
            retryable,
            details,
            fbtrace_id,
        ) = _extract_api_error(response_data)

        if exc.code in (429, 500, 502, 503, 504):
            retryable = True

        raise WhatsAppAPIError(
            message=message,
            http_status=exc.code,
            error_code=error_code,
            retryable=retryable,
            details=details,
            fbtrace_id=fbtrace_id,
        ) from exc

    except (URLError, TimeoutError, OSError) as exc:
        raise WhatsAppAPIError(
            message="Could not connect to the WhatsApp API.",
            retryable=True,
        ) from exc

    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WhatsAppAPIError(
            message="WhatsApp returned an invalid API response.",
        ) from exc

    messages = response_data.get("messages", [])

    if not isinstance(messages, list) or not messages:
        (
            message,
            error_code,
            retryable,
            details,
            fbtrace_id,
        ) = _extract_api_error(response_data)

        raise WhatsAppAPIError(
            message=message,
            error_code=error_code,
            retryable=retryable,
            details=details,
            fbtrace_id=fbtrace_id,
        )

    message_id = messages[0].get("id")

    if not message_id:
        raise WhatsAppAPIError(
            "WhatsApp API did not return a message ID."
        )

    contacts = response_data.get("contacts", [])

    recipient_wa_id = None

    if isinstance(contacts, list) and contacts:
        recipient_wa_id = contacts[0].get("wa_id")

    return {
        "message_id": message_id,
        "recipient": recipient_wa_id,
    }


def send_text_message(
    integration,
    recipient,
    message,
    access_token=None,
    preview_url=False,
):
    """
    Send a normal text message to a WhatsApp customer.

    Free-form text is subject to Meta's customer-service messaging
    window and messaging policies.
    """
    if not isinstance(message, str) or not message.strip():
        raise ValueError("Message text cannot be empty.")

    if len(message) > 4096:
        raise ValueError(
            "WhatsApp text messages cannot exceed 4096 characters."
        )

    recipient = _validate_recipient(recipient)

    payload = {
        "to": recipient,
        "type": "text",
        "text": {
            "preview_url": bool(preview_url),
            "body": message.strip(),
        },
    }

    return _send_message(
        integration=integration,
        payload=payload,
        access_token=access_token,
    )


def send_template_message(
    integration,
    recipient,
    template_name,
    language_code="en",
    components=None,
    access_token=None,
):
    """
    Send an approved WhatsApp message template.

    Templates are used when initiating conversations or when
    messaging outside the customer-service window.
    """
    recipient = _validate_recipient(recipient)

    if not isinstance(template_name, str):
        raise ValueError("Template name must be text.")

    if not re.fullmatch(r"[a-z0-9_]+", template_name):
        raise ValueError(
            "Template name must contain lowercase letters, "
            "numbers, and underscores only."
        )

    if not isinstance(language_code, str) or not language_code.strip():
        raise ValueError("Template language code is required.")

    if components is not None and not isinstance(components, list):
        raise ValueError("Template components must be a list.")

    template = {
        "name": template_name,
        "language": {
            "code": language_code.strip(),
        },
    }

    if components is not None:
        template["components"] = components

    payload = {
        "to": recipient,
        "type": "template",
        "template": template,
    }

    return _send_message(
        integration=integration,
        payload=payload,
        access_token=access_token,
    )
