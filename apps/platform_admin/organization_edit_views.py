
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from apps.restaurants.models import Organization


class OrganizationEditForm(forms.ModelForm):
    country_code = forms.ChoiceField(
        choices=(
            ("GH", "Ghana"),
            ("NG", "Nigeria"),
        ),
        help_text=(
            "Currency is maintained automatically "
            "from the selected country."
        ),
    )

    class Meta:
        model = Organization
        fields = [
            "name",
            "business_name",
            "email",
            "phone_number",
            "country_code",
            "timezone",
        ]

        widgets = {
            "name": forms.TextInput(attrs={
                "placeholder": "Restaurant / organization name",
            }),
            "business_name": forms.TextInput(attrs={
                "placeholder": "Registered or trading business name",
            }),
            "email": forms.EmailInput(attrs={
                "placeholder": "customer@example.com",
            }),
            "phone_number": forms.TextInput(attrs={
                "placeholder": "+233...",
            }),
            "timezone": forms.TextInput(attrs={
                "placeholder": "Africa/Accra",
            }),
        }

        help_texts = {
            "email": (
                "Customer contact email used for SmartServe "
                "payment confirmations and important account "
                "communication. Leave blank if the customer "
                "has not supplied one."
            ),
            "phone_number": "The restaurant's main contact number.",
        }

    def clean_name(self):
        return self.cleaned_data["name"].strip()

    def clean_business_name(self):
        return self.cleaned_data["business_name"].strip()

    def clean_email(self):
        return self.cleaned_data.get("email", "").strip().lower()

    def clean_phone_number(self):
        return self.cleaned_data.get("phone_number", "").strip()

    def clean_timezone(self):
        return self.cleaned_data["timezone"].strip()


def platform_owner_required(view_func):
    @wraps(view_func)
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

    return wrapper


@platform_owner_required
@require_http_methods(["GET", "POST"])
def organization_edit(request, organization_id):
    organization = get_object_or_404(
        Organization,
        pk=organization_id,
    )

    if request.method == "POST":
        form = OrganizationEditForm(
            request.POST,
            instance=organization,
        )

        if form.is_valid():
            updated_organization = form.save()

            messages.success(
                request,
                (
                    f"Organization details for "
                    f"{updated_organization.name} "
                    "were updated successfully."
                ),
            )

            return redirect("platform_admin:organizations")

    else:
        form = OrganizationEditForm(
            instance=organization,
        )

    return render(
        request,
        "platform_admin/organization_edit_form.html",
        {
            "form": form,
            "organization": organization,
            "page_title": "Edit Organization",
        },
    )
