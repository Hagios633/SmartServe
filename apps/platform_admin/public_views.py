import secrets

from django.conf import settings
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from .models import SubscriptionPayment, SubscriptionPurchaseIntent, SubscriptionPlan
from .paystack import initialize_transaction
from .public_forms import PublicSubscriptionPurchaseForm


def subscription_purchase(request):
    if request.method == "POST":
        form = PublicSubscriptionPurchaseForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            try:
                with transaction.atomic():
                    intent = SubscriptionPurchaseIntent.objects.create(
                        organization_name=data["organization_name"],
                        business_name=data["business_name"],
                        owner_first_name=data["owner_first_name"],
                        owner_last_name=data["owner_last_name"],
                        email=data["email"],
                        phone_number=data["phone_number"],
                        country_code=data["country_code"],
                        plan=data["plan"],
                        billing_cycle=data["billing_cycle"],
                        amount=data["amount"],
                        currency=data["currency"],
                        gateway_reference=f"SS-{secrets.token_hex(16)}",
                    )
                    callback_url = getattr(settings, "PAYSTACK_CALLBACK_URL", "") or request.build_absolute_uri(
                        reverse("platform_admin:paystack_callback")
                    )
                    checkout = initialize_transaction(
                        intent, callback_url,
                        channels=["card", "mobile_money", "bank_transfer"],
                    )
                    authorization_url = checkout.get("authorization_url")
                    if not authorization_url:
                        raise ValueError("Paystack did not return a checkout URL.")
                    intent.gateway_authorization_url = authorization_url
                    intent.gateway_access_code = checkout.get("access_code", "")
                    intent.save(update_fields=[
                        "gateway_authorization_url", "gateway_access_code"
                    ])
                return redirect(authorization_url)
            except IntegrityError:
                form.add_error(
                    "email",
                    "A checkout is already pending for this email. Please contact SmartServe support.",
                )
            except Exception:
                messages.error(
                    request,
                    "We could not start checkout. No payment has been completed. "
                    "Please try again or contact SmartServe support.",
                )
    else:
        form = PublicSubscriptionPurchaseForm()

    plans = SubscriptionPlan.objects.filter(is_active=True).prefetch_related("prices").order_by("name")
    return render(request, "platform_admin/public_subscription_purchase.html", {
        "form": form, "plans": plans,
    })


def paystack_result(request, reference):
    intent = SubscriptionPurchaseIntent.objects.select_related(
        "plan", "payment"
    ).filter(gateway_reference=reference).first()
    payment = None
    if intent and intent.payment_id:
        payment = SubscriptionPayment.objects.select_related(
            "subscription", "subscription__organization", "subscription__plan"
        ).get(pk=intent.payment_id)
    if not intent:
        payment = get_object_or_404(
            SubscriptionPayment.objects.select_related(
                "subscription", "subscription__organization", "subscription__plan"
            ), gateway_reference=reference,
        )
    return render(request, "platform_admin/paystack_result.html", {
        "intent": intent, "payment": payment,
    })
