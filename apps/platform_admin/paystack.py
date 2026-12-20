"""Paystack API client and verified subscription-payment processing."""
import hashlib
import hmac
import json
import logging
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError

logger = logging.getLogger(__name__)
PAYSTACK_API = "https://api.paystack.co"


def _request(path, payload=None):
    secret = getattr(settings, "PAYSTACK_SECRET_KEY", "")
    if not secret:
        raise ImproperlyConfigured("PAYSTACK_SECRET_KEY is not configured.")
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"{PAYSTACK_API}{path}",
        data=data,
        headers={
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="GET" if payload is None else "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.PAYSTACK_TIMEOUT) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        logger.error("Paystack API returned HTTP %s: %s", exc.code, body[:1000])
        raise ValidationError("Paystack could not process this request. Please try again.") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        logger.exception("Paystack connection failed")
        raise ValidationError("Could not connect to Paystack. Please try again.") from exc
    if not result.get("status"):
        raise ValidationError(result.get("message") or "Paystack request failed.")
    return result.get("data") or {}


def initialize_transaction(payment, callback_url, channels=None):
    amount = int((Decimal(payment.amount) * 100).quantize(Decimal("1")))
    if hasattr(payment, "subscription_id"):
        organization = payment.subscription.organization
        customer_email = organization.email
        metadata = {
            "payment_id": payment.pk,
            "organization_id": payment.subscription.organization_id,
            "subscription_id": payment.subscription_id,
            "plan": payment.subscription.plan.name,
            "custom_fields": [
                {"display_name": "Organization", "variable_name": "organization",
                 "value": organization.name},
                {"display_name": "Subscription", "variable_name": "subscription",
                 "value": str(payment.subscription_id)},
            ],
        }
    else:
        customer_email = payment.email
        metadata = {
            "purchase_intent_id": payment.pk,
            "plan": payment.plan.name,
            "organization_name": payment.organization_name,
        }
    payload = {
        "email": customer_email,
        "amount": amount,
        "currency": payment.currency,
        "reference": payment.gateway_reference,
        "callback_url": callback_url,
        "metadata": metadata,
    }
    if channels:
        payload["channels"] = channels
    return _request("/transaction/initialize", payload)


def verify_transaction(reference):
    if not reference or len(reference) > 100:
        raise ValidationError("Invalid Paystack transaction reference.")
    return _request(f"/transaction/verify/{reference}")


def verify_webhook_signature(raw_body, signature):
    secret = getattr(settings, "PAYSTACK_SECRET_KEY", "")
    if not secret or not signature:
        return False
    expected = hmac.new(
        secret.encode("utf-8"), raw_body, hashlib.sha512
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def validate_successful_transaction(data, payment):
    if data.get("status") != "success":
        raise ValidationError("Paystack has not marked this transaction successful.")
    if str(data.get("reference", "")) != payment.gateway_reference:
        raise ValidationError("Paystack transaction reference does not match.")
    try:
        actual_amount = Decimal(str(data.get("amount"))) / Decimal("100")
    except (InvalidOperation, TypeError):
        raise ValidationError("Paystack returned an invalid transaction amount.")
    if actual_amount != payment.amount:
        raise ValidationError("Paystack transaction amount does not match the payment record.")
    if (data.get("currency") or "").upper() != payment.currency:
        raise ValidationError("Paystack transaction currency does not match the payment record.")
    customer = (data.get("customer") or {}).get("email", "").strip().lower()
    expected_email = payment.subscription.organization.email.strip().lower()
    if not expected_email or customer != expected_email:
        raise ValidationError("Paystack customer email does not match the organization email.")


def validate_successful_purchase_intent(data, intent):
    """Validate a Paystack charge against the unprovisioned checkout record."""
    if data.get("status") != "success":
        raise ValidationError("Paystack has not marked this transaction successful.")
    if str(data.get("reference", "")) != intent.gateway_reference:
        raise ValidationError("Paystack transaction reference does not match.")
    try:
        actual_amount = Decimal(str(data.get("amount"))) / Decimal("100")
    except (InvalidOperation, TypeError):
        raise ValidationError("Paystack returned an invalid transaction amount.")
    if actual_amount != intent.amount:
        raise ValidationError("Paystack transaction amount does not match the purchase.")
    if (data.get("currency") or "").upper() != intent.currency:
        raise ValidationError("Paystack transaction currency does not match the purchase.")
    customer = (data.get("customer") or {}).get("email", "").strip().lower()
    if not customer or customer != intent.email.strip().lower():
        raise ValidationError("Paystack customer email does not match the purchase email.")
