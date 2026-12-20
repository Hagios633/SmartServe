
from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q

from apps.restaurants.models import Organization

from .models import (
    OrganizationStatusHistory,
    OrganizationSubscription,
    SubscriptionPayment,
    SubscriptionPlan,
    SubscriptionPlanPrice,
    SubscriptionPurchaseIntent,
)


User = get_user_model()


class SubscriptionPlanForm(forms.ModelForm):
    ghana_monthly_price = forms.DecimalField(
        label="Ghana monthly price (GHC)",
        min_value=0,
        max_digits=12,
        decimal_places=2,
        required=True,
    )

    ghana_annual_price = forms.DecimalField(
        label="Ghana annual price (GHC)",
        min_value=0,
        max_digits=12,
        decimal_places=2,
        required=True,
    )

    nigeria_monthly_price = forms.DecimalField(
        label="Nigeria monthly price (NGN)",
        min_value=0,
        max_digits=12,
        decimal_places=2,
        required=True,
    )

    nigeria_annual_price = forms.DecimalField(
        label="Nigeria annual price (NGN)",
        min_value=0,
        max_digits=12,
        decimal_places=2,
        required=True,
    )

    class Meta:
        model = SubscriptionPlan
        fields = [
            "name",
            "code",
            "description",
            "trial_days",
            "max_branches",
            "max_staff",
            "has_pos",
            "has_qr_ordering",
            "has_kitchen_display",
            "has_whatsapp",
            "is_active",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if self.instance and self.instance.pk:
            ghana_price = self.instance.prices.filter(
                currency="GHS"
            ).first()

            nigeria_price = self.instance.prices.filter(
                currency="NGN"
            ).first()

            if ghana_price:
                self.fields["ghana_monthly_price"].initial = (
                    ghana_price.monthly_price
                )
                self.fields["ghana_annual_price"].initial = (
                    ghana_price.annual_price
                )

            if nigeria_price:
                self.fields["nigeria_monthly_price"].initial = (
                    nigeria_price.monthly_price
                )
                self.fields["nigeria_annual_price"].initial = (
                    nigeria_price.annual_price
                )

    def save(self, commit=True):
        plan = super().save(commit=commit)

        if commit:
            SubscriptionPlanPrice.objects.update_or_create(
                plan=plan,
                currency="GHS",
                defaults={
                    "monthly_price": self.cleaned_data[
                        "ghana_monthly_price"
                    ],
                    "annual_price": self.cleaned_data[
                        "ghana_annual_price"
                    ],
                },
            )

            SubscriptionPlanPrice.objects.update_or_create(
                plan=plan,
                currency="NGN",
                defaults={
                    "monthly_price": self.cleaned_data[
                        "nigeria_monthly_price"
                    ],
                    "annual_price": self.cleaned_data[
                        "nigeria_annual_price"
                    ],
                },
            )

        return plan


class OrganizationOnboardingForm(forms.Form):
    organization_name = forms.CharField(
        max_length=200,
        label="Organization name",
    )

    business_name = forms.CharField(
        max_length=255,
        label="Business name",
        required=False,
    )

    owner_first_name = forms.CharField(
        max_length=150,
        label="Owner first name",
    )

    owner_last_name = forms.CharField(
        max_length=150,
        label="Owner last name",
    )

    owner_email = forms.EmailField(
        label="Owner email address"
    )

    phone_number = forms.CharField(
        max_length=20,
        required=False,
    )

    country_code = forms.ChoiceField(
        choices=[
            ("GH", "Ghana"),
            ("NG", "Nigeria"),
        ],
        initial="GH",
    )

    def clean_owner_email(self):
        email = self.cleaned_data["owner_email"].strip().lower()

        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                "An account with this email address already exists."
            )

        if SubscriptionPurchaseIntent.objects.filter(
            email__iexact=email,
            status=SubscriptionPurchaseIntent.Status.PENDING,
        ).exists():
            raise forms.ValidationError(
                "A customer checkout is already pending for this email. "
                "Reconcile it before creating an account manually."
            )

        return email


class OrganizationSubscriptionForm(forms.ModelForm):
    class Meta:
        model = OrganizationSubscription
        fields = [
            "organization",
            "plan",
            "status",
            "billing_cycle",
            "starts_at",
            "trial_ends_at",
            "current_period_start",
            "current_period_end",
            "grace_period_ends_at",
            "notes",
        ]
        widgets = {
            "starts_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"}
            ),
            "trial_ends_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"}
            ),
            "current_period_start": forms.DateTimeInput(
                attrs={"type": "datetime-local"}
            ),
            "current_period_end": forms.DateTimeInput(
                attrs={"type": "datetime-local"}
            ),
            "grace_period_ends_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"}
            ),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["organization"].queryset = (
            Organization.objects.order_by("name")
        )

        self.fields["plan"].queryset = (
            SubscriptionPlan.objects.filter(
                is_active=True,
            ).order_by("name")
        )

    def clean(self):
        cleaned_data = super().clean()
        organization = cleaned_data.get("organization")

        if organization:
            existing = OrganizationSubscription.objects.filter(
                organization=organization,
                is_current=True,
            )

            if self.instance and self.instance.pk:
                existing = existing.exclude(
                    pk=self.instance.pk
                )

            if existing.exists():
                raise forms.ValidationError(
                    "This organization already has a current subscription. "
                    "End or update that subscription before creating another."
                )

        return cleaned_data


class SubscriptionPaymentForm(forms.ModelForm):
    class Meta:
        model = SubscriptionPayment
        fields = [
            "subscription",
            "amount",
            "payment_method",
            "reference",
            "paid_at",
            "notes",
        ]
        widgets = {
            "paid_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"}
            ),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["subscription"].queryset = (
            OrganizationSubscription.objects
            .select_related("organization", "plan")
            .filter(is_current=True)
            .order_by("organization__name")
        )


class OrganizationStatusChangeForm(forms.Form):
    reason = forms.CharField(
        label="Reason",
        min_length=5,
        max_length=2000,
        widget=forms.Textarea(
            attrs={
                "rows": 4,
                "placeholder": (
                    "Explain why this organization is being archived, "
                    "restored, suspended or reactivated."
                ),
            }
        ),
    )


class OrganizationSubscriptionEditForm(forms.ModelForm):
    reason = forms.CharField(
        label="Reason for change",
        min_length=5,
        max_length=2000,
        widget=forms.Textarea(
            attrs={
                "rows": 3,
                "placeholder": (
                    "For example: Customer renewed and selected "
                    "the annual plan."
                ),
            }
        ),
    )

    class Meta:
        model = OrganizationSubscription
        fields = [
            "plan",
            "billing_cycle",
            "notes",
        ]
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Keep the currently assigned plan available even if it has
        # subsequently been deactivated. Other selectable plans must
        # be active.
        current_plan_id = (
            self.instance.plan_id
            if self.instance and self.instance.pk
            else None
        )

        self.fields["plan"].queryset = (
            SubscriptionPlan.objects.filter(
                Q(is_active=True) | Q(pk=current_plan_id)
            ).order_by("name")
        )

    def clean_plan(self):
        plan = self.cleaned_data["plan"]

        current_plan_id = (
            self.instance.plan_id
            if self.instance and self.instance.pk
            else None
        )

        if not plan.is_active and plan.pk != current_plan_id:
            raise forms.ValidationError(
                "You cannot move a subscription to an inactive plan."
            )

        return plan

class SubscriptionCancellationForm(forms.Form):
    reason = forms.CharField(
        label="Reason for cancellation",
        min_length=5,
        max_length=2000,
        widget=forms.Textarea(
            attrs={
                "rows": 4,
                "placeholder": (
                    "Explain why this subscription is being cancelled."
                ),
            }
        ),
    )



class SubscriptionPaymentEditForm(forms.ModelForm):
    reason = forms.CharField(label="Reason for change", min_length=5, max_length=2000, widget=forms.Textarea(attrs={"rows": 3}))
    class Meta:
        model = SubscriptionPayment
        fields = ["subscription", "amount", "payment_method", "reference", "status", "paid_at", "notes"]
        widgets = {"paid_at": forms.DateTimeInput(attrs={"type": "datetime-local"}), "notes": forms.Textarea(attrs={"rows": 3})}
        labels = {"subscription": "Organization / Plan"}
        help_texts = {"subscription": "Select the organization and plan this payment belongs to. The subscription itself is not edited."}
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["subscription"].queryset = OrganizationSubscription.objects.select_related("organization", "plan").order_by("organization__name", "plan__name")
        self.fields["subscription"].label_from_instance = lambda sub: f"{sub.organization.name} — {sub.plan.name} ({sub.get_billing_cycle_display()})"
    def clean(self):
        cleaned = super().clean()
        if self.instance and self.instance.pk and self.instance.gateway_reference:
            protected = ("subscription", "amount", "payment_method", "reference", "status", "paid_at")
            if any(name in cleaned and cleaned[name] != getattr(self.instance, name) for name in protected):
                raise forms.ValidationError("This Paystack-linked payment cannot have gateway-validated details manually changed. Use Paystack verification.")
        return cleaned
