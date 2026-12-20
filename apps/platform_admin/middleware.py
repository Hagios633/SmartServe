
from django.http import Http404
from django.shortcuts import render
from django.utils.deprecation import MiddlewareMixin

from apps.restaurants.models import Branch

from .access import get_organization_access_issue


class OrganizationSubscriptionAccessMiddleware(MiddlewareMixin):
    """
    Protect public QR ordering URLs.

    Archived organizations are hidden with a genuine 404.
    Organizations with expired subscriptions, missing subscriptions,
    or suspended access receive a branded restriction page.
    """

    def process_view(self, request, view_func, view_args, view_kwargs):
        public_order_token = view_kwargs.get("public_order_token")

        # This middleware only checks routes containing a public QR token.
        if not public_order_token:
            return None

        branch = (
            Branch.objects
            .select_related("organization")
            .filter(
                public_order_token=public_order_token,
                is_active=True,
            )
            .first()
        )

        # Invalid tokens and inactive branches remain genuine 404s.
        if branch is None:
            raise Http404("This restaurant is not currently available.")

        organization = branch.organization

        # Archived organizations must never expose public QR routes.
        # Check this before subscription access to prevent an incorrect 403.
        if organization.is_archived:
            raise Http404("This restaurant is not currently available.")

        # Preserve existing subscription and operational restrictions.
        issue = get_organization_access_issue(organization)

        if issue:
            return render(
                request,
                "orders/subscription_restricted.html",
                {
                    "branch": branch,
                    "organization": organization,
                    "issue": issue,
                },
                status=403,
            )

        return None
