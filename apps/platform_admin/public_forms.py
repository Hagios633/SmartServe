from django import forms
from django.contrib.auth import get_user_model

from .models import (
    SubscriptionPlan, SubscriptionPlanPrice, OrganizationSubscription,
    SubscriptionPurchaseIntent,
)

User = get_user_model()


class PublicSubscriptionPurchaseForm(forms.Form):
    organization_name = forms.CharField(max_length=200, label="Restaurant / organization name")
    business_name = forms.CharField(max_length=255, required=False, label="Trading name (optional)")
    owner_first_name = forms.CharField(max_length=150, label="First name")
    owner_last_name = forms.CharField(max_length=150, label="Last name")
    email = forms.EmailField(label="Business email")
    phone_number = forms.CharField(max_length=20, label="Mobile number")
    country_code = forms.ChoiceField(
        choices=[("GH", "Ghana"), ("NG", "Nigeria")],
        initial="GH", label="Country",
    )
    plan = forms.ModelChoiceField(
        queryset=SubscriptionPlan.objects.none(), label="Subscription plan"
    )
    billing_cycle = forms.ChoiceField(
        choices=OrganizationSubscription.BillingCycle.choices,
        initial=OrganizationSubscription.BillingCycle.MONTHLY,
        label="Billing cycle",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = SubscriptionPlan.objects.filter(
            is_active=True
        ).order_by("name")
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                "An account already exists with this email. Please sign in or contact SmartServe support."
            )
        pending = SubscriptionPurchaseIntent.objects.filter(
            email__iexact=email,
            status=SubscriptionPurchaseIntent.Status.PENDING,
        ).exists()
        if pending:
            raise forms.ValidationError(
                "A checkout is already pending for this email. Please contact SmartServe support to resume or reconcile it."
            )
        return email

    def clean(self):
        cleaned = super().clean()
        plan = cleaned.get("plan")
        country = cleaned.get("country_code")
        cycle = cleaned.get("billing_cycle")
        if plan and country and cycle:
            currency = "GHS" if country == "GH" else "NGN"
            price = SubscriptionPlanPrice.objects.filter(
                plan=plan, currency=currency
            ).first()
            if not price:
                raise forms.ValidationError(
                    "This plan is not currently priced for the selected country."
                )
            amount = (
                price.monthly_price
                if cycle == OrganizationSubscription.BillingCycle.MONTHLY
                else price.annual_price
            )
            if amount <= 0:
                raise forms.ValidationError(
                    "Online checkout is not available for a zero-priced plan. Please contact SmartServe."
                )
            cleaned["currency"] = currency
            cleaned["amount"] = amount
        return cleaned
