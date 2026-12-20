
from django import forms
from django.contrib.auth import get_user_model

from .models import Branch, Membership


class BranchForm(forms.ModelForm):
    class Meta:
        model = Branch
        fields = [
            "name",
            "branch_code",
            "phone_number",
            "email",
            "address",
            "city",
            "region",
            "country_code",
            "is_active",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "e.g. Accra Central"}),
            "branch_code": forms.TextInput(attrs={"placeholder": "e.g. ACC-001"}),
            "phone_number": forms.TextInput(attrs={"placeholder": "+233..."}),
            "email": forms.EmailInput(attrs={"placeholder": "branch@example.com"}),
            "address": forms.TextInput(attrs={"placeholder": "Street address"}),
            "city": forms.TextInput(attrs={"placeholder": "City"}),
            "region": forms.TextInput(attrs={"placeholder": "Region"}),
        }

    def __init__(self, *args, organization=None, **kwargs):
        self.organization = organization
        super().__init__(*args, **kwargs)

    def clean_branch_code(self):
        code = self.cleaned_data.get("branch_code", "").strip()
        if not code:
            return code

        queryset = Branch.objects.filter(
            organization=self.organization,
            branch_code__iexact=code,
        )

        if self.instance.pk:
            queryset = queryset.exclude(pk=self.instance.pk)

        if queryset.exists():
            raise forms.ValidationError(
                "This branch code is already being used by this organization."
            )

        return code

    def clean_name(self):
        name = self.cleaned_data["name"].strip()

        queryset = Branch.objects.filter(
            organization=self.organization,
            name__iexact=name,
        )

        if self.instance.pk:
            queryset = queryset.exclude(pk=self.instance.pk)

        if queryset.exists():
            raise forms.ValidationError(
                "A branch with this name already exists."
            )

        return name


class StaffMembershipForm(forms.Form):
    email = forms.EmailField(
        label="Staff account email",
        widget=forms.EmailInput(
            attrs={"placeholder": "staff@example.com"}
        ),
    )

    branch = forms.ModelChoiceField(
        queryset=Branch.objects.none(),
        empty_label="Select a branch",
    )

    role = forms.ChoiceField(
        choices=[
            (Membership.Role.BRANCH_MANAGER, "Branch Manager"),
            (Membership.Role.CASHIER, "Cashier"),
            (Membership.Role.KITCHEN_STAFF, "Kitchen Staff"),
            (Membership.Role.DELIVERY_STAFF, "Delivery Staff"),
        ]
    )

    def __init__(self, *args, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.organization = organization

        self.fields["branch"].queryset = Branch.objects.filter(
            organization=organization,
            is_active=True,
        ).order_by("name")

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        User = get_user_model()

        try:
            self.staff_user = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            raise forms.ValidationError(
                "No SmartServe account exists with this email. "
                "The staff member must create an account first."
            )

        return email

    def clean(self):
        cleaned_data = super().clean()
        user = getattr(self, "staff_user", None)
        branch = cleaned_data.get("branch")

        if user and branch:
            if Membership.objects.filter(
                user=user,
                organization=self.organization,
                branch__isnull=True,
                is_active=True,
            ).exists():
                raise forms.ValidationError(
                    "This user already has organization-wide membership."
                )

        return cleaned_data


class RestaurantFirstRunForm(forms.Form):
    """Collect the restaurant profile and its first operating branch."""

    business_name = forms.CharField(
        max_length=255,
        label="Restaurant / business name",
    )
    organization_email = forms.EmailField(
        label="Business email",
        required=False,
    )
    organization_phone = forms.CharField(
        max_length=20,
        label="Business phone",
        required=False,
    )
    branch_name = forms.CharField(
        max_length=200,
        label="First branch name",
        required=False,
    )
    branch_code = forms.CharField(
        max_length=30,
        label="Branch code",
        required=False,
    )
    branch_phone = forms.CharField(
        max_length=20,
        label="Branch phone",
        required=False,
    )
    branch_email = forms.EmailField(
        label="Branch email",
        required=False,
    )
    branch_address = forms.CharField(
        label="Street address",
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Street address"}),
    )
    branch_city = forms.CharField(
        max_length=100,
        label="City",
        required=False,
    )
    branch_region = forms.CharField(
        max_length=100,
        label="Region",
        required=False,
    )

    def __init__(self, *args, organization=None, require_branch=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.organization = organization
        self.require_branch = require_branch
        if organization:
            self.fields["business_name"].initial = (
                organization.business_name or organization.name
            )
            self.fields["organization_email"].initial = organization.email
            self.fields["organization_phone"].initial = organization.phone_number
        self.fields["branch_name"].required = require_branch

    def clean_branch_code(self):
        code = self.cleaned_data.get("branch_code", "").strip()
        if code and self.organization:
            exists = Branch.objects.filter(
                organization=self.organization,
                branch_code__iexact=code,
            ).exists()
            if exists:
                raise forms.ValidationError(
                    "This branch code is already in use by this organization."
                )
        return code

    def clean_branch_name(self):
        name = self.cleaned_data.get("branch_name", "").strip()
        if name and self.organization and Branch.objects.filter(
            organization=self.organization, name__iexact=name
        ).exists():
            raise forms.ValidationError(
                "A branch with this name already exists."
            )
        return name
