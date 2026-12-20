
from django.conf import settings
from django.contrib.auth import login as auth_login
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.views import LoginView, PasswordResetConfirmView
from django.urls import reverse
from django.shortcuts import redirect

from apps.platform_admin.access import organization_has_subscription_access
from apps.restaurants.models import Membership


class SmartServeLoginView(LoginView):
    """Route newly invited restaurant owners into first-run setup."""

    template_name = "registration/login.html"

    def get_success_url(self):
        memberships = (
            Membership.objects.filter(
                user=self.request.user,
                is_active=True,
                organization__is_archived=False,
            )
            .select_related("organization")
            .order_by("joined_at", "id")
        )

        for membership in memberships:
            organization = membership.organization

            if (
                membership.role == Membership.Role.OWNER
                and membership.branch_id is None
                and organization.onboarding_required
                and organization.status in ("TRIAL", "ACTIVE")
                and organization_has_subscription_access(organization)
            ):
                return reverse(
                    "restaurants:onboarding",
                    kwargs={"organization_id": organization.pk},
                )

        requested = self.get_redirect_url()

        if requested:
            return requested

        first_membership = memberships.first()

        if first_membership:
            return reverse(
                "restaurants:dashboard",
                kwargs={
                    "organization_id": first_membership.organization_id,
                },
            )

        return "/"


class OwnerPasswordSetupView(PasswordResetConfirmView):
    """
    Secure first-login password creation.

    Uses Django's built-in password-reset token validation, including
    expiry and single-use token invalidation.
    """

    template_name = "registration/password_reset_confirm.html"
    success_url = "/"

    def form_valid(self, form):
        response = super().form_valid(form)

        if not getattr(self, "user", None):
            return response

        # The password has been saved successfully by Django.
        # Authenticate the owner immediately.
        backend = settings.AUTHENTICATION_BACKENDS[0]

        auth_login(
            self.request,
            self.user,
            backend=backend,
        )

        update_session_auth_hash(
            self.request,
            self.user,
        )

        membership = (
            Membership.objects.filter(
                user=self.user,
                role=Membership.Role.OWNER,
                branch__isnull=True,
                is_active=True,
                organization__is_archived=False,
            )
            .select_related("organization")
            .order_by("id")
            .first()
        )

        if membership:
            organization = membership.organization

            if (
                organization.onboarding_required
                and organization.status in ("TRIAL", "ACTIVE")
                and organization_has_subscription_access(organization)
            ):
                return redirect(
                    "restaurants:onboarding",
                    organization_id=organization.pk,
                )

            return redirect(
                "restaurants:dashboard",
                organization_id=organization.pk,
            )

        return redirect("login")
