import json
import logging
import secrets

from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.restaurants.models import Organization, Membership

from .forms import (
    OrganizationOnboardingForm,
    OrganizationStatusChangeForm,
    OrganizationSubscriptionEditForm,
    OrganizationSubscriptionForm,
    SubscriptionCancellationForm,
    SubscriptionPaymentForm,
    SubscriptionPaymentEditForm,
    SubscriptionPlanForm,
)

from .models import (
    OrganizationStatusHistory,
    OrganizationSubscription,
    SubscriptionChangeHistory,
    SubscriptionPayment,
    SubscriptionPaymentEditHistory,
    SubscriptionPlan,
    SubscriptionPurchaseIntent,
)

from .payment_services import (
    activate_verified_payment,
    complete_verified_purchase_intent,
)

from .paystack import (
    initialize_transaction,
    validate_successful_purchase_intent,
    validate_successful_transaction,
    verify_transaction,
    verify_webhook_signature,
)


User = get_user_model()


def platform_owner_required(view_func):
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(
                request.get_full_path(),
                reverse("admin:login"),
            )

        if not request.user.is_superuser:
            raise PermissionDenied(
                "Only SmartServe platform owners can access this area."
            )

        return view_func(request, *args, **kwargs)

    wrapper.__name__ = view_func.__name__
    wrapper.__doc__ = view_func.__doc__
    wrapper.__module__ = view_func.__module__

    return wrapper


def subscription_currency_for_organization(organization):
    if organization.currency == "GHC":
        return "GHS"

    if organization.currency == "NGN":
        return "NGN"

    raise ValueError(
        f"Unsupported organization currency: {organization.currency}"
    )


@platform_owner_required
def dashboard(request):
    now = timezone.now()

    organizations = Organization.objects.filter(is_archived=False)
    archived_organizations = Organization.objects.filter(is_archived=True)
    subscriptions = OrganizationSubscription.objects.all()
    payments = SubscriptionPayment.objects.all()

    pending_purchase_intents = SubscriptionPurchaseIntent.objects.filter(
        status=SubscriptionPurchaseIntent.Status.PENDING
    )

    revenue = (
        payments.filter(status=SubscriptionPayment.Status.VERIFIED)
        .values("currency")
        .annotate(total=Sum("amount"))
        .order_by("currency")
    )

    context = {
        "total_organizations": organizations.count(),
        "archived_organizations": archived_organizations.count(),
        "active_organizations": organizations.filter(
            status=Organization.Status.ACTIVE
        ).count(),
        "trial_organizations": organizations.filter(
            status=Organization.Status.TRIAL
        ).count(),
        "suspended_organizations": organizations.filter(
            status=Organization.Status.SUSPENDED
        ).count(),
        "total_subscriptions": subscriptions.count(),
        "active_subscriptions": subscriptions.filter(
            status=OrganizationSubscription.Status.ACTIVE,
            is_current=True,
        ).count(),
        "trial_subscriptions": subscriptions.filter(
            status=OrganizationSubscription.Status.TRIAL,
            is_current=True,
        ).count(),
        "overdue_subscriptions": subscriptions.filter(
            status=OrganizationSubscription.Status.PAST_DUE,
            is_current=True,
        ).count(),
        "pending_payments": payments.filter(
            status=SubscriptionPayment.Status.PENDING
        ).count(),
        "pending_purchase_intents": pending_purchase_intents.count(),
        "revenue_by_currency": revenue,
        "recent_organizations": organizations.order_by(
            "-created_at"
        )[:8],
        "recent_payments": payments.select_related(
            "subscription",
            "subscription__organization",
            "subscription__plan",
        ).order_by("-created_at")[:8],
        "expiring_subscriptions": subscriptions.filter(
            is_current=True,
            current_period_end__gte=now,
            current_period_end__lte=now + timedelta(days=30),
        ).select_related(
            "organization",
            "plan",
        ).order_by("current_period_end")[:8],
        "recent_purchase_intents": pending_purchase_intents.select_related(
            "plan"
        ).order_by("-created_at")[:8],
    }

    return render(
        request,
        "platform_admin/dashboard.html",
        context,
    )


@platform_owner_required
def organization_list(request):
    search = request.GET.get("q", "").strip()
    show_archived = request.GET.get("show_archived") == "1"

    organizations = Organization.objects.filter(
        is_archived=show_archived
    ).order_by("-created_at")

    if search:
        organizations = organizations.filter(
            name__icontains=search
        ) | organizations.filter(
            business_name__icontains=search
        ) | organizations.filter(
            email__icontains=search
        )

    return render(
        request,
        "platform_admin/organizations.html",
        {
            "organizations": organizations,
            "search": search,
            "show_archived": show_archived,
        },
    )


@platform_owner_required
def organization_create(request):
    if request.method == "POST":
        form = OrganizationOnboardingForm(request.POST)

        if form.is_valid():
            data = form.cleaned_data

            try:
                with transaction.atomic():
                    temporary_password = secrets.token_urlsafe(40)

                    owner = User.objects.create_user(
                        email=data["owner_email"],
                        password=temporary_password,
                        first_name=data["owner_first_name"],
                        last_name=data["owner_last_name"],
                        phone_number=data["phone_number"],
                    )

                    country_code = data["country_code"]
                    currency = "GHC" if country_code == "GH" else "NGN"

                    organization = Organization.objects.create(
                        name=data["organization_name"],
                        business_name=data["business_name"],
                        email=data["owner_email"],
                        phone_number=data["phone_number"],
                        country_code=country_code,
                        currency=currency,
                        status=Organization.Status.TRIAL,
                        onboarding_required=True,
                    )

                    Membership.objects.create(
                        user=owner,
                        organization=organization,
                        branch=None,
                        role=Membership.Role.OWNER,
                        is_active=True,
                    )

                messages.success(
                    request,
                    "Organization and owner account created. "
                    "Continue by creating the subscription and recording "
                    "the customer's payment. The owner will receive the "
                    "account setup email after payment verification.",
                )

                subscription_url = reverse(
                    "platform_admin:subscription_create"
                )

                return redirect(
                    f"{subscription_url}?"
                    f"{urlencode({'organization': organization.pk})}"
                )

            except IntegrityError:
                messages.error(
                    request,
                    "The organization or owner account could not be created. "
                    "Check whether the owner email is already in use.",
                )

    else:
        form = OrganizationOnboardingForm()

    return render(
        request,
        "platform_admin/organization_form.html",
        {"form": form},
    )


@platform_owner_required
def plan_list(request):
    plans = SubscriptionPlan.objects.prefetch_related(
        "prices"
    ).order_by("name")

    return render(
        request,
        "platform_admin/plans.html",
        {"plans": plans},
    )


@platform_owner_required
def plan_create(request):
    if request.method == "POST":
        form = SubscriptionPlanForm(request.POST)

        if form.is_valid():
            form.save()
            messages.success(
                request,
                "Subscription plan created successfully.",
            )
            return redirect("platform_admin:plans")

    else:
        form = SubscriptionPlanForm()

    return render(
        request,
        "platform_admin/plan_form.html",
        {
            "form": form,
            "page_title": "Create Subscription Plan",
        },
    )


@platform_owner_required
def plan_edit(request, plan_id):
    plan = get_object_or_404(
        SubscriptionPlan,
        pk=plan_id,
    )

    if request.method == "POST":
        form = SubscriptionPlanForm(
            request.POST,
            instance=plan,
        )

        if form.is_valid():
            form.save()
            messages.success(
                request,
                "Subscription plan updated successfully.",
            )
            return redirect("platform_admin:plans")

    else:
        form = SubscriptionPlanForm(instance=plan)

    return render(
        request,
        "platform_admin/plan_form.html",
        {
            "form": form,
            "plan": plan,
            "page_title": "Edit Subscription Plan",
        },
    )


@platform_owner_required
def subscription_list(request):
    subscriptions = (
        OrganizationSubscription.objects.select_related(
            "organization",
            "plan",
            "created_by",
        )
        .filter(organization__is_archived=False)
        .order_by("-created_at")
    )

    return render(
        request,
        "platform_admin/subscriptions.html",
        {"subscriptions": subscriptions},
    )


@platform_owner_required
def subscription_create(request):
    if request.method == "POST":
        form = OrganizationSubscriptionForm(request.POST)

        if form.is_valid():
            try:
                with transaction.atomic():
                    subscription = form.save(commit=False)

                    subscription.currency = (
                        subscription_currency_for_organization(
                            subscription.organization
                        )
                    )

                    subscription.created_by = request.user
                    subscription.is_current = True
                    subscription.save()

                messages.success(
                    request,
                    "Subscription created successfully. "
                    "Now record the customer's payment.",
                )

                payment_url = reverse(
                    "platform_admin:payment_create"
                )

                return redirect(
                    f"{payment_url}?"
                    f"{urlencode({'subscription': subscription.pk})}"
                )

            except IntegrityError:
                messages.error(
                    request,
                    "A current subscription already exists for this "
                    "organization.",
                )

            except ValueError as error:
                messages.error(request, str(error))

    else:
        organization_id = request.GET.get("organization")
        initial = {}

        if organization_id:
            organization = get_object_or_404(
                Organization,
                pk=organization_id,
            )
            initial["organization"] = organization.pk

        form = OrganizationSubscriptionForm(initial=initial)

    return render(
        request,
        "platform_admin/subscription_form.html",
        {
            "form": form,
            "page_title": "Create Subscription",
        },
    )


@platform_owner_required
def subscription_edit(request, subscription_id):
    subscription = get_object_or_404(
        OrganizationSubscription.objects.select_related(
            "organization",
            "plan",
        ),
        pk=subscription_id,
        organization__is_archived=False,
    )

    if request.method == "POST":
        with transaction.atomic():
            subscription = (
                OrganizationSubscription.objects.select_for_update()
                .select_related("organization", "plan")
                .get(
                    pk=subscription_id,
                    organization__is_archived=False,
                )
            )

            before_data = {
                "plan_id": subscription.plan_id,
                "plan": subscription.plan.name,
                "billing_cycle": subscription.billing_cycle,
                "notes": subscription.notes,
            }

            form = OrganizationSubscriptionEditForm(
                request.POST,
                instance=subscription,
            )

            if form.is_valid():
                updated = form.save(commit=False)

                updated.currency = subscription_currency_for_organization(
                    updated.organization
                )

                updated.save(
                    update_fields=[
                        "plan",
                        "billing_cycle",
                        "currency",
                        "notes",
                        "updated_at",
                    ]
                )

                after_data = {
                    "plan_id": updated.plan_id,
                    "plan": updated.plan.name,
                    "billing_cycle": updated.billing_cycle,
                    "notes": updated.notes,
                }

                SubscriptionChangeHistory.objects.create(
                    subscription=updated,
                    changed_by=request.user,
                    reason=form.cleaned_data["reason"],
                    before_data=before_data,
                    after_data=after_data,
                )

                messages.success(
                    request,
                    "Subscription details updated. "
                    "To process a renewal, record the customer's payment "
                    "and verify it separately. Editing does not activate "
                    "the subscription or extend its paid period.",
                )

                return redirect("platform_admin:subscriptions")

    else:
        form = OrganizationSubscriptionEditForm(
            instance=subscription
        )

    return render(
        request,
        "platform_admin/subscription_edit_form.html",
        {
            "form": form,
            "subscription": subscription,
            "page_title": "Edit Subscription",
        },
    )


@platform_owner_required
def subscription_cancel(request, subscription_id):
    if request.method == "POST":
        with transaction.atomic():
            subscription = get_object_or_404(
                OrganizationSubscription.objects.select_for_update()
                .select_related("organization", "plan"),
                pk=subscription_id,
                organization__is_archived=False,
                is_current=True,
            )

            if subscription.status in (
                OrganizationSubscription.Status.CANCELLED,
                OrganizationSubscription.Status.EXPIRED,
            ):
                messages.warning(
                    request,
                    "This subscription cannot be cancelled because it is "
                    "already cancelled or expired.",
                )
                return redirect("platform_admin:subscriptions")

            form = SubscriptionCancellationForm(request.POST)

            if form.is_valid():
                cancellation_time = timezone.now()

                before_data = {
                    "status": subscription.status,
                    "is_current": subscription.is_current,
                    "cancelled_at": (
                        subscription.cancelled_at.isoformat()
                        if subscription.cancelled_at
                        else None
                    ),
                    "current_period_end": (
                        subscription.current_period_end.isoformat()
                        if subscription.current_period_end
                        else None
                    ),
                }

                subscription.status = (
                    OrganizationSubscription.Status.CANCELLED
                )
                subscription.cancelled_at = cancellation_time
                subscription.is_current = False

                subscription.save(
                    update_fields=[
                        "status",
                        "cancelled_at",
                        "is_current",
                        "updated_at",
                    ]
                )

                after_data = {
                    "status": subscription.status,
                    "is_current": subscription.is_current,
                    "cancelled_at": cancellation_time.isoformat(),
                    "current_period_end": (
                        subscription.current_period_end.isoformat()
                        if subscription.current_period_end
                        else None
                    ),
                }

                SubscriptionChangeHistory.objects.create(
                    subscription=subscription,
                    changed_by=request.user,
                    reason=form.cleaned_data["reason"],
                    before_data=before_data,
                    after_data=after_data,
                )

                messages.success(
                    request,
                    f"Subscription for {subscription.organization.name} "
                    "has been cancelled successfully. Its payment records "
                    "have been preserved.",
                )

                return redirect("platform_admin:subscriptions")

    else:
        subscription = get_object_or_404(
            OrganizationSubscription.objects.select_related(
                "organization",
                "plan",
            ),
            pk=subscription_id,
            organization__is_archived=False,
            is_current=True,
        )

        if subscription.status in (
            OrganizationSubscription.Status.CANCELLED,
            OrganizationSubscription.Status.EXPIRED,
        ):
            messages.warning(
                request,
                "This subscription cannot be cancelled because it is "
                "already cancelled or expired.",
            )
            return redirect("platform_admin:subscriptions")

        form = SubscriptionCancellationForm()

    return render(
        request,
        "platform_admin/subscription_cancel_form.html",
        {
            "subscription": subscription,
            "form": form,
            "page_title": "Cancel Subscription",
        },
    )


@platform_owner_required
def payment_list(request):
    payments = (
        SubscriptionPayment.objects.select_related(
            "subscription",
            "subscription__organization",
            "subscription__plan",
            "recorded_by",
            "verified_by",
        ).order_by("-created_at")
    )

    return render(
        request,
        "platform_admin/payments.html",
        {"payments": payments},
    )


@platform_owner_required
def payment_edit(request, payment_id):
    if request.method == "POST":
        with transaction.atomic():
            payment = get_object_or_404(SubscriptionPayment.objects.select_for_update().select_related("subscription", "subscription__organization", "subscription__plan"), pk=payment_id)
            form = SubscriptionPaymentEditForm(request.POST, instance=payment)
            if form.is_valid():
                old_sub = OrganizationSubscription.objects.select_for_update().get(pk=payment.subscription_id)
                old_status = payment.status
                before = {"subscription_id": payment.subscription_id, "organization": payment.subscription.organization.name, "plan": payment.subscription.plan.name, "amount": str(payment.amount), "currency": payment.currency, "payment_method": payment.payment_method, "reference": payment.reference, "status": payment.status, "paid_at": payment.paid_at.isoformat() if payment.paid_at else None, "notes": payment.notes}
                reason = form.cleaned_data["reason"]
                edited = form.save(commit=False)
                edited.currency = edited.subscription.currency
                if edited.status == SubscriptionPayment.Status.VERIFIED and edited.payment_method == SubscriptionPayment.PaymentMethod.PAYSTACK:
                    form.add_error("status", "Paystack payments must be verified through Paystack.")
                    return render(request, "platform_admin/payment_edit_form.html", {"form": form, "payment": payment})
                target_status = edited.status
                if target_status == SubscriptionPayment.Status.VERIFIED and (old_status != SubscriptionPayment.Status.VERIFIED or edited.subscription_id != payment.subscription_id):
                    edited.status = SubscriptionPayment.Status.PENDING
                    edited.save()
                    payment, newly_verified = activate_verified_payment(payment.pk, request=request, verified_by=request.user)
                else:
                    edited.save()
                payment.refresh_from_db()
                if old_status == SubscriptionPayment.Status.VERIFIED and (payment.status != SubscriptionPayment.Status.VERIFIED or payment.subscription_id != old_sub.pk):
                    another_verified = SubscriptionPayment.objects.filter(subscription=old_sub, status=SubscriptionPayment.Status.VERIFIED).exclude(pk=payment.pk).exists()
                    if not another_verified:
                        old_sub.status = OrganizationSubscription.Status.PAST_DUE
                        old_sub.current_period_end = timezone.now()
                        old_sub.save(update_fields=["status", "current_period_end", "updated_at"])
                sub = payment.subscription
                after = {"subscription_id": payment.subscription_id, "organization": sub.organization.name, "plan": sub.plan.name, "amount": str(payment.amount), "currency": payment.currency, "payment_method": payment.payment_method, "reference": payment.reference, "status": payment.status, "paid_at": payment.paid_at.isoformat() if payment.paid_at else None, "notes": payment.notes}
                if before != after:
                    SubscriptionPaymentEditHistory.objects.create(payment=payment, changed_by=request.user, reason=reason, before_data=before, after_data=after)
                    messages.success(request, "Payment updated. The change and reason were recorded in the audit history.")
                else:
                    messages.info(request, "No payment fields changed; no audit entry was created.")
                return redirect("platform_admin:payments")
    else:
        payment = get_object_or_404(SubscriptionPayment.objects.select_related("subscription", "subscription__organization", "subscription__plan"), pk=payment_id)
        form = SubscriptionPaymentEditForm(instance=payment)
    return render(request, "platform_admin/payment_edit_form.html", {"form": form, "payment": payment})


@platform_owner_required
def payment_create(request):
    if request.method == "POST":
        form = SubscriptionPaymentForm(request.POST)

        if form.is_valid():
            payment = form.save(commit=False)

            payment.currency = payment.subscription.currency
            payment.status = SubscriptionPayment.Status.PENDING
            payment.recorded_by = request.user
            payment.verified_by = None
            payment.verified_at = None

            payment.save()

            messages.success(
                request,
                "Payment recorded successfully. "
                "It is awaiting verification.",
            )

            return redirect("platform_admin:payments")

    else:
        subscription_id = request.GET.get("subscription")
        initial = {}

        if subscription_id:
            subscription = get_object_or_404(
                OrganizationSubscription,
                pk=subscription_id,
                is_current=True,
            )
            initial["subscription"] = subscription.pk

        form = SubscriptionPaymentForm(initial=initial)

    return render(
        request,
        "platform_admin/payment_form.html",
        {
            "form": form,
            "page_title": "Record Payment",
        },
    )


@platform_owner_required
@require_POST
def payment_verify(request, payment_id):
    payment = get_object_or_404(
        SubscriptionPayment,
        pk=payment_id,
    )

    if payment.payment_method == SubscriptionPayment.PaymentMethod.PAYSTACK:
        messages.error(
            request,
            "Paystack payments must be verified directly with Paystack. "
            "Use the Paystack checkout and webhook verification flow.",
        )
        return redirect("platform_admin:payments")

    if payment.status not in (
        SubscriptionPayment.Status.PENDING,
        SubscriptionPayment.Status.VERIFIED,
    ):
        messages.warning(
            request,
            "This payment cannot be verified or have its notification retried.",
        )
        return redirect("platform_admin:payments")

    payment, newly_verified = activate_verified_payment(
        payment.pk,
        request=request,
        verified_by=request.user,
    )

    if payment.status == SubscriptionPayment.Status.VERIFIED:
        if newly_verified:
            messages.success(
                request,
                "Payment verified and subscription activated. "
                "The customer confirmation email was attempted.",
            )
        elif payment.customer_email_sent_at:
            messages.info(
                request,
                "This payment was already verified and its customer email "
                "was previously accepted by the email backend.",
            )
        else:
            messages.info(
                request,
                "The payment was already verified. A customer email retry "
                "was attempted without extending the subscription.",
            )

    return redirect("platform_admin:payments")


@platform_owner_required
@require_POST
def paystack_initialize(request, payment_id):
    payment = get_object_or_404(
        SubscriptionPayment.objects.select_related(
            "subscription",
            "subscription__organization",
            "subscription__plan",
        ),
        pk=payment_id,
    )

    if payment.status != SubscriptionPayment.Status.PENDING:
        messages.error(
            request,
            "Only pending payments can be sent to Paystack.",
        )
        return redirect("platform_admin:payments")

    if payment.payment_method != SubscriptionPayment.PaymentMethod.PAYSTACK:
        messages.error(
            request,
            "This payment record is not configured for Paystack.",
        )
        return redirect("platform_admin:payments")

    if not payment.subscription.organization.email:
        messages.error(
            request,
            "The organization needs a valid email before checkout.",
        )
        return redirect("platform_admin:payments")

    if payment.currency not in ("GHS", "NGN"):
        messages.error(
            request,
            "Paystack checkout currency is not supported.",
        )
        return redirect("platform_admin:payments")

    if not payment.gateway_reference:
        payment.gateway_reference = (
            f"SS-{payment.pk}-{secrets.token_hex(12)}"
        )

    callback_url = (
        getattr(settings, "PAYSTACK_CALLBACK_URL", "")
        or request.build_absolute_uri(
            reverse("platform_admin:paystack_callback")
        )
    )

    try:
        data = initialize_transaction(
            payment,
            callback_url,
            channels=[
                "card",
                "mobile_money",
                "bank_transfer",
            ],
        )

        authorization_url = data.get("authorization_url")

        if not authorization_url:
            raise ValueError(
                "Paystack did not return a checkout URL."
            )

        payment.gateway_authorization_url = authorization_url
        payment.gateway_access_code = data.get("access_code", "")
        payment.reference = payment.gateway_reference

        payment.save(
            update_fields=[
                "gateway_reference",
                "gateway_authorization_url",
                "gateway_access_code",
                "reference",
            ]
        )

        return redirect(authorization_url)

    except Exception as error:
        payment.save(
            update_fields=["gateway_reference"]
        )

        messages.error(
            request,
            f"Could not initialize Paystack checkout: {error}",
        )

        return redirect("platform_admin:payments")


def _complete_paystack_payment(reference, request):
    payment = (
        SubscriptionPayment.objects.select_related(
            "subscription",
            "subscription__organization",
            "subscription__plan",
        )
        .filter(gateway_reference=reference)
        .first()
    )

    if payment:
        if payment.status == SubscriptionPayment.Status.VERIFIED:
            return activate_verified_payment(
                payment.pk,
                request=request,
            )

        if payment.status != SubscriptionPayment.Status.PENDING:
            raise ValueError(
                "This payment is no longer pending."
            )

        transaction_data = verify_transaction(reference)

        validate_successful_transaction(
            transaction_data,
            payment,
        )

        return activate_verified_payment(
            payment.pk,
            request=request,
            gateway_data=transaction_data,
        )

    intent = (
        SubscriptionPurchaseIntent.objects.select_related("plan")
        .filter(gateway_reference=reference)
        .first()
    )

    if not intent:
        raise SubscriptionPurchaseIntent.DoesNotExist

    if intent.status == SubscriptionPurchaseIntent.Status.EXPIRED:
        raise ValueError(
            "This checkout has expired."
        )

    transaction_data = verify_transaction(reference)

    validate_successful_purchase_intent(
        transaction_data,
        intent,
    )

    return complete_verified_purchase_intent(
        intent.pk,
        request,
        transaction_data,
    )


def paystack_callback(request):
    reference = request.GET.get(
        "reference",
        "",
    ).strip()

    if not reference:
        return render(
            request,
            "platform_admin/paystack_result.html",
            {
                "payment": None,
                "verification_error": True,
            },
            status=400,
        )

    try:
        payment, newly_verified = _complete_paystack_payment(
            reference,
            request,
        )

    except Exception:
        payment = (
            SubscriptionPayment.objects.select_related(
                "subscription",
                "subscription__organization",
                "subscription__plan",
            )
            .filter(gateway_reference=reference)
            .first()
        )

        intent = (
            SubscriptionPurchaseIntent.objects.filter(
                gateway_reference=reference
            )
            .select_related(
                "plan",
                "payment",
            )
            .first()
        )

        return render(
            request,
            "platform_admin/paystack_result.html",
            {
                "payment": payment,
                "intent": intent,
                "verification_error": True,
            },
        )

    return redirect(
        "platform_admin:paystack_result",
        reference=reference,
    )


@csrf_exempt
@require_POST
def paystack_webhook(request):
    signature = request.headers.get(
        "x-paystack-signature",
        "",
    )

    if not verify_webhook_signature(
        request.body,
        signature,
    ):
        return HttpResponseBadRequest(
            "Invalid webhook signature"
        )

    try:
        event = json.loads(
            request.body.decode("utf-8")
        )

    except (UnicodeDecodeError, json.JSONDecodeError):
        return HttpResponseBadRequest(
            "Invalid JSON"
        )

    if event.get("event") != "charge.success":
        return HttpResponse(status=200)

    data = event.get("data") or {}

    reference = str(
        data.get("reference", "")
    ).strip()

    if not reference:
        return HttpResponseBadRequest(
            "Missing transaction reference"
        )

    try:
        _complete_paystack_payment(
            reference,
            request,
        )

    except (
        SubscriptionPayment.DoesNotExist,
        SubscriptionPurchaseIntent.DoesNotExist,
    ):
        logging.getLogger(__name__).warning(
            "Paystack webhook received unknown reference %s",
            reference,
        )
        return HttpResponse(status=200)

    except Exception:
        return HttpResponse(status=500)

    return HttpResponse(status=200)


@platform_owner_required
@require_POST
def payment_reject(request, payment_id):
    with transaction.atomic():
        payment = get_object_or_404(
            SubscriptionPayment.objects.select_for_update(),
            pk=payment_id,
        )

        if payment.status != SubscriptionPayment.Status.PENDING:
            messages.warning(
                request,
                "Only pending payments can be rejected.",
            )
            return redirect("platform_admin:payments")

        if (
            payment.payment_method
            == SubscriptionPayment.PaymentMethod.PAYSTACK
            and payment.gateway_reference
        ):
            messages.error(
                request,
                "This Paystack transaction has a gateway reference. "
                "Verify its status with Paystack before rejecting it.",
            )
            return redirect("platform_admin:payments")

        payment.status = SubscriptionPayment.Status.REJECTED
        payment.verified_by = request.user
        payment.verified_at = timezone.now()

        payment.save(
            update_fields=[
                "status",
                "verified_by",
                "verified_at",
            ]
        )

    messages.success(
        request,
        "Payment rejected.",
    )

    return redirect("platform_admin:payments")


@platform_owner_required
def organization_status_change(request, organization_id, action):
    if action not in ("suspend", "reactivate"):
        raise PermissionDenied(
            "Invalid organization status action."
        )

    organization = get_object_or_404(
        Organization,
        pk=organization_id,
        is_archived=False,
    )

    if request.method == "POST":
        form = OrganizationStatusChangeForm(request.POST)

        if form.is_valid():
            reason = form.cleaned_data["reason"]

            with transaction.atomic():
                organization = Organization.objects.select_for_update().get(
                    pk=organization_id
                )

                if organization.is_archived:
                    messages.warning(
                        request,
                        "Restore this organization before changing its "
                        "operational status.",
                    )
                    return redirect("platform_admin:organizations")

                if action == "suspend":
                    if organization.status == Organization.Status.SUSPENDED:
                        messages.warning(
                            request,
                            "This organization is already suspended.",
                        )
                        return redirect("platform_admin:organizations")

                    if organization.status == Organization.Status.CANCELLED:
                        messages.error(
                            request,
                            "A cancelled organization cannot be suspended.",
                        )
                        return redirect("platform_admin:organizations")

                    previous_status = organization.status
                    organization.status = Organization.Status.SUSPENDED

                    organization.save(
                        update_fields=["status", "updated_at"]
                    )

                    OrganizationStatusHistory.objects.create(
                        organization=organization,
                        action=OrganizationStatusHistory.Action.SUSPENDED,
                        status_before=previous_status,
                        status_after=Organization.Status.SUSPENDED,
                        reason=reason,
                        performed_by=request.user,
                    )

                    success_message = (
                        f"{organization.name} has been suspended."
                    )

                else:
                    if organization.status != Organization.Status.SUSPENDED:
                        messages.warning(
                            request,
                            "This organization is not suspended.",
                        )
                        return redirect("platform_admin:organizations")

                    previous_suspension = (
                        OrganizationStatusHistory.objects.filter(
                            organization=organization,
                            action=OrganizationStatusHistory.Action.SUSPENDED,
                        )
                        .order_by("-created_at")
                        .first()
                    )

                    restored_status = (
                        previous_suspension.status_before
                        if previous_suspension
                        else Organization.Status.ACTIVE
                    )

                    if restored_status not in (
                        Organization.Status.TRIAL,
                        Organization.Status.ACTIVE,
                    ):
                        restored_status = Organization.Status.ACTIVE

                    organization.status = restored_status

                    organization.save(
                        update_fields=["status", "updated_at"]
                    )

                    OrganizationStatusHistory.objects.create(
                        organization=organization,
                        action=OrganizationStatusHistory.Action.REACTIVATED,
                        status_before=Organization.Status.SUSPENDED,
                        status_after=restored_status,
                        reason=reason,
                        performed_by=request.user,
                    )

                    success_message = (
                        f"{organization.name} has been reactivated. "
                        "Subscription validity is checked separately."
                    )

            messages.success(request, success_message)
            return redirect("platform_admin:organizations")

    else:
        form = OrganizationStatusChangeForm()

    return render(
        request,
        "platform_admin/organization_status_form.html",
        {
            "organization": organization,
            "action": action,
            "form": form,
            "page_title": (
                "Suspend Organization"
                if action == "suspend"
                else "Reactivate Organization"
            ),
        },
    )


@platform_owner_required
def organization_archive_change(request, organization_id, action):
    """Archive or restore an organization without deleting any records."""

    if action not in ("archive", "restore"):
        raise PermissionDenied(
            "Invalid organization archive action."
        )

    organization = get_object_or_404(
        Organization,
        pk=organization_id,
    )

    if request.method == "POST":
        form = OrganizationStatusChangeForm(request.POST)

        if form.is_valid():
            reason = form.cleaned_data["reason"]

            with transaction.atomic():
                organization = Organization.objects.select_for_update().get(
                    pk=organization_id
                )

                if action == "archive":
                    if organization.is_archived:
                        messages.warning(
                            request,
                            "This organization is already archived.",
                        )
                        return redirect(
                            f"{reverse('platform_admin:organizations')}?show_archived=1"
                        )

                    organization.is_archived = True
                    organization.archived_at = timezone.now()

                    organization.save(
                        update_fields=[
                            "is_archived",
                            "archived_at",
                            "updated_at",
                        ]
                    )

                    OrganizationStatusHistory.objects.create(
                        organization=organization,
                        action=OrganizationStatusHistory.Action.ARCHIVED,
                        status_before=organization.status,
                        status_after=organization.status,
                        reason=reason,
                        performed_by=request.user,
                    )

                    success_message = (
                        f"{organization.name} has been archived. "
                        "Its subscription, payment, staff, branch and audit "
                        "records have been preserved."
                    )

                else:
                    if not organization.is_archived:
                        messages.warning(
                            request,
                            "This organization is not archived.",
                        )
                        return redirect(
                            "platform_admin:organizations"
                        )

                    organization.is_archived = False
                    organization.archived_at = None

                    organization.save(
                        update_fields=[
                            "is_archived",
                            "archived_at",
                            "updated_at",
                        ]
                    )

                    OrganizationStatusHistory.objects.create(
                        organization=organization,
                        action=OrganizationStatusHistory.Action.RESTORED,
                        status_before=organization.status,
                        status_after=organization.status,
                        reason=reason,
                        performed_by=request.user,
                    )

                    success_message = (
                        f"{organization.name} has been restored. "
                        "Its operational and subscription statuses were "
                        "left unchanged; access is still subject to those "
                        "existing statuses."
                    )

            messages.success(request, success_message)
            return redirect("platform_admin:organizations")

    else:
        form = OrganizationStatusChangeForm()

    return render(
        request,
        "platform_admin/organization_archive_form.html",
        {
            "organization": organization,
            "action": action,
            "form": form,
            "page_title": (
                "Archive Organization"
                if action == "archive"
                else "Restore Organization"
            ),
        },
    )


@platform_owner_required
def organization_status_history(request, organization_id):
    organization = get_object_or_404(
        Organization,
        pk=organization_id,
    )

    history = (
        OrganizationStatusHistory.objects
        .filter(organization=organization)
        .select_related("performed_by")
        .order_by("-created_at")
    )

    return render(
        request,
        "platform_admin/organization_history.html",
        {
            "organization": organization,
            "history": history,
        },
    )
