
import hashlib
import hmac
import json
from datetime import datetime, timezone as datetime_timezone

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .models import WhatsAppIntegration, WhatsAppMessage


MAX_WEBHOOK_BODY_SIZE = 1_000_000


def _verify_webhook_signature(request):
    """
    Verify the X-Hub-Signature-256 header sent by Meta.

    The signature is calculated over the original raw request body.
    """
    app_secret = getattr(settings, "WHATSAPP_APP_SECRET", "")

    if not app_secret:
        return False

    signature = request.headers.get("X-Hub-Signature-256", "")

    if not signature.startswith("sha256="):
        return False

    supplied_signature = signature.removeprefix("sha256=")

    expected_signature = hmac.new(
        key=app_secret.encode("utf-8"),
        msg=request.body,
        digestmod=hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(
        supplied_signature,
        expected_signature,
    )


def _extract_message_text(message):
    """
    Extract readable text from supported WhatsApp message types.
    """
    message_type = message.get("type", "")

    if message_type == "text":
        return message.get("text", {}).get("body", "")

    if message_type == "interactive":
        interactive = message.get("interactive", {})

        interactive_type = interactive.get("type", "")

        if interactive_type == "button_reply":
            return interactive.get(
                "button_reply",
                {},
            ).get("title", "")

        if interactive_type == "list_reply":
            return interactive.get(
                "list_reply",
                {},
            ).get("title", "")

    if message_type == "button":
        return message.get("button", {}).get("text", "")

    return ""


def _parse_whatsapp_timestamp(value):
    """
    Convert a Meta Unix timestamp into an aware datetime.
    """
    if not value:
        return None

    try:
        timestamp = int(value)

        return datetime.fromtimestamp(
            timestamp,
            tz=datetime_timezone.utc,
        )
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _store_incoming_message(
    integration,
    message,
    profile_name="",
    metadata=None,
):
    """
    Store one incoming WhatsApp message.

    The globally unique Meta message ID prevents duplicate storage
    when Meta retries webhook deliveries.

    Returns:
        (WhatsAppMessage instance, created)
    """
    message_id = message.get("id")
    sender_phone = message.get("from")

    if not message_id or not sender_phone:
        return None, False

    message_type = message.get("type", "unknown")

    defaults = {
        "sender_phone": str(sender_phone),
        "profile_name": profile_name or "",
        "message_type": message_type,
        "text_body": _extract_message_text(message),
        "whatsapp_timestamp": _parse_whatsapp_timestamp(
            message.get("timestamp")
        ),
        "payload": {
            "message": message,
            "metadata": metadata or {},
        },
        "status": WhatsAppMessage.Status.RECEIVED,
    }

    with transaction.atomic():
        stored_message, created = (
            WhatsAppMessage.objects.get_or_create(
                message_id=str(message_id),
                defaults={
                    "integration": integration,
                    **defaults,
                },
            )
        )

    return stored_message, created


def _dispatch_incoming_message(stored_message):
    """
    Claim and process one inbound message exactly once at the database
    transaction level.

    Conversation changes, order creation, outbound reply creation and
    the PROCESSED status commit together. No Meta API request is made
    inside this transaction.
    """
    try:
        with transaction.atomic():
            claimed = WhatsAppMessage.objects.filter(
                pk=stored_message.pk,
                status__in=[
                    WhatsAppMessage.Status.RECEIVED,
                    WhatsAppMessage.Status.FAILED,
                ],
            ).update(
                status=WhatsAppMessage.Status.PROCESSING,
            )

            if not claimed:
                return False

            from .conversation_service import process_incoming_message

            current_message = (
                WhatsAppMessage.objects
                .select_related(
                    "integration",
                    "integration__branch",
                    "integration__organization",
                )
                .get(pk=stored_message.pk)
            )

            process_incoming_message(
                integration=current_message.integration,
                sender_phone=current_message.sender_phone,
                message_text=current_message.text_body,
                profile_name=current_message.profile_name,
                inbound_message=current_message,
            )

            WhatsAppMessage.objects.filter(
                pk=current_message.pk,
                status=WhatsAppMessage.Status.PROCESSING,
            ).update(
                status=WhatsAppMessage.Status.PROCESSED,
                processed_at=timezone.now(),
            )

    except Exception:
        # The transaction above rolls back the claim and all conversation,
        # order and outbox writes. Mark the original inbound record failed
        # outside that rolled-back transaction.
        WhatsAppMessage.objects.filter(
            pk=stored_message.pk,
            status__in=[
                WhatsAppMessage.Status.RECEIVED,
                WhatsAppMessage.Status.FAILED,
            ],
        ).update(
            status=WhatsAppMessage.Status.FAILED,
        )
        raise

    return True


def _process_webhook_payload(payload):
    """
    Process incoming message notifications from Meta.

    Only active integrations registered in SmartServe are accepted.

    Incoming messages are:
    1. Stored using their unique Meta message IDs.
    2. Dispatched to the conversational ordering service.
    3. Marked PROCESSED only after successful handling.

    Delivery/read status notifications are acknowledged but are not
    treated as incoming customer messages.
    """
    received = 0
    duplicates = 0
    ignored = 0

    entries = payload.get("entry", [])

    if not isinstance(entries, list):
        return received, duplicates, ignored

    for entry in entries:
        if not isinstance(entry, dict):
            ignored += 1
            continue

        changes = entry.get("changes", [])

        if not isinstance(changes, list):
            ignored += 1
            continue

        for change in changes:
            if not isinstance(change, dict):
                ignored += 1
                continue

            value = change.get("value", {})

            if not isinstance(value, dict):
                ignored += 1
                continue

            metadata = value.get("metadata", {})

            if not isinstance(metadata, dict):
                ignored += 1
                continue

            phone_number_id = metadata.get("phone_number_id")

            if not phone_number_id:
                ignored += 1
                continue

            integration = (
                WhatsAppIntegration.objects
                .select_related("organization", "branch")
                .filter(
                    phone_number_id=str(phone_number_id),
                    is_active=True,
                    branch__is_active=True,
                    organization__status__in=[
                        "TRIAL",
                        "ACTIVE",
                    ],
                )
                .first()
            )

            if integration is None:
                ignored += 1
                continue

            contacts = value.get("contacts", [])

            if not isinstance(contacts, list):
                contacts = []

            contact_names = {}

            for contact in contacts:
                if not isinstance(contact, dict):
                    continue

                wa_id = contact.get("wa_id")

                if not wa_id:
                    continue

                profile = contact.get("profile", {})

                if not isinstance(profile, dict):
                    profile = {}

                contact_names[str(wa_id)] = profile.get(
                    "name",
                    "",
                )

            messages = value.get("messages", [])

            if not isinstance(messages, list):
                continue

            for message in messages:
                if not isinstance(message, dict):
                    ignored += 1
                    continue

                sender_phone = message.get("from")

                if not sender_phone or not message.get("id"):
                    ignored += 1
                    continue

                stored_message, created = _store_incoming_message(
                    integration=integration,
                    message=message,
                    profile_name=contact_names.get(
                        str(sender_phone),
                        "",
                    ),
                    metadata=metadata,
                )

                if stored_message is None:
                    ignored += 1
                    continue

                if not created:
                    duplicates += 1

                _dispatch_incoming_message(stored_message)

                if created:
                    received += 1

    return received, duplicates, ignored


@csrf_exempt
@require_http_methods(["GET", "POST"])
def whatsapp_webhook(request):
    """
    Meta WhatsApp Business Cloud API webhook endpoint.

    GET:
        Verifies the webhook subscription.

    POST:
        Validates Meta's signature, stores incoming messages,
        and dispatches them to the conversational ordering service.
    """
    if request.method == "GET":
        mode = request.GET.get("hub.mode", "")

        supplied_token = request.GET.get(
            "hub.verify_token",
            "",
        )

        challenge = request.GET.get(
            "hub.challenge",
            "",
        )

        expected_token = getattr(
            settings,
            "WHATSAPP_VERIFY_TOKEN",
            "",
        )

        if not expected_token:
            return HttpResponse(
                "WhatsApp webhook verification is not configured.",
                status=503,
            )

        if (
            mode == "subscribe"
            and supplied_token
            and hmac.compare_digest(
                supplied_token,
                expected_token,
            )
        ):
            return HttpResponse(
                challenge,
                content_type="text/plain",
                status=200,
            )

        return HttpResponse(
            "Webhook verification failed.",
            status=403,
        )

    if request.method == "POST":
        if len(request.body) > MAX_WEBHOOK_BODY_SIZE:
            return JsonResponse(
                {"error": "Webhook payload is too large."},
                status=413,
            )

        if not _verify_webhook_signature(request):
            return JsonResponse(
                {"error": "Invalid webhook signature."},
                status=403,
            )

        try:
            payload = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JsonResponse(
                {"error": "Invalid JSON payload."},
                status=400,
            )

        if not isinstance(payload, dict):
            return JsonResponse(
                {"error": "Invalid webhook payload."},
                status=400,
            )

        if payload.get("object") != "whatsapp_business_account":
            return JsonResponse(
                {"error": "Unsupported webhook object."},
                status=400,
            )

        try:
            received, duplicates, ignored = (
                _process_webhook_payload(payload)
            )
        except Exception:
            # Do not acknowledge failed processing.
            # Meta can retry the webhook delivery.
            return JsonResponse(
                {"error": "Webhook processing failed."},
                status=500,
            )

        return JsonResponse(
            {
                "status": "ok",
                "received": received,
                "duplicates": duplicates,
                "ignored": ignored,
            },
            status=200,
        )

    return JsonResponse(
        {"error": "Method not allowed."},
        status=405,
    )
