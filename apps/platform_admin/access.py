
from django.utils import timezone

from .models import OrganizationSubscription


def get_organization_access_issue(organization):
    """
    Return the reason an organization cannot accept public QR orders.

    Returns None when the organization has valid subscription access.
    """

    if getattr(organization, "is_archived", False):
        return {
            "code": "organization_archived",
            "title": "Restaurant unavailable",
            "message": (
                "This restaurant is no longer available on SmartServe."
            ),
            "action": "Please contact SmartServe support",
        }

    if organization.status == "SUSPENDED":
        return {
            "code": "organization_suspended",
            "title": "Restaurant temporarily unavailable",
            "message": (
                "This restaurant's access has been temporarily suspended. "
                "Please contact the restaurant directly for assistance."
            ),
            "action": "Contact the restaurant",
        }

    if organization.status == "CANCELLED":
        return {
            "code": "organization_cancelled",
            "title": "Restaurant currently unavailable",
            "message": (
                "This restaurant is currently not accepting online orders."
            ),
            "action": "Please try again later",
        }

    if organization.status not in ("TRIAL", "ACTIVE"):
        return {
            "code": "organization_unavailable",
            "title": "Restaurant currently unavailable",
            "message": (
                "This restaurant is not currently accepting online orders."
            ),
            "action": "Please try again later",
        }

    subscription = (
        OrganizationSubscription.objects
        .filter(
            organization=organization,
            is_current=True,
        )
        .select_related("plan")
        .first()
    )

    if subscription is None:
        return {
            "code": "subscription_missing",
            "title": "Online ordering temporarily unavailable",
            "message": (
                "This restaurant's online ordering service has not yet "
                "been activated. Please contact the restaurant directly."
            ),
            "action": "Contact the restaurant",
        }

    now = timezone.now()

    if subscription.status == OrganizationSubscription.Status.TRIAL:
        expiry = (
            subscription.trial_ends_at
            or subscription.current_period_end
        )

        if expiry and expiry > now:
            return None

        return {
            "code": "trial_expired",
            "title": "Free trial has ended",
            "message": (
                "This restaurant's SmartServe trial period has ended. "
                "Online ordering will become available again when "
                "the subscription is renewed."
            ),
            "action": "Contact the restaurant",
        }

    if subscription.status == OrganizationSubscription.Status.ACTIVE:
        expiry = subscription.current_period_end

        if expiry and expiry > now:
            return None

        return {
            "code": "subscription_expired",
            "title": "Subscription expired",
            "message": (
                "This restaurant's SmartServe subscription has expired. "
                "Online ordering will return once the subscription "
                "has been renewed."
            ),
            "action": "Contact the restaurant",
        }

    if subscription.status == OrganizationSubscription.Status.PAST_DUE:
        grace_end = subscription.grace_period_ends_at

        if grace_end and grace_end > now:
            return None

        return {
            "code": "payment_overdue",
            "title": "Subscription payment overdue",
            "message": (
                "This restaurant's subscription payment is overdue "
                "and its grace period has ended."
            ),
            "action": "Contact the restaurant",
        }

    if subscription.status == OrganizationSubscription.Status.SUSPENDED:
        return {
            "code": "subscription_suspended",
            "title": "Online ordering unavailable",
            "message": (
                "This restaurant's subscription is currently suspended."
            ),
            "action": "Contact the restaurant",
        }

    if subscription.status == OrganizationSubscription.Status.CANCELLED:
        return {
            "code": "subscription_cancelled",
            "title": "Subscription cancelled",
            "message": (
                "This restaurant's SmartServe subscription has been "
                "cancelled. Online ordering is currently unavailable."
            ),
            "action": "Contact the restaurant",
        }

    return {
        "code": "subscription_unavailable",
        "title": "Online ordering unavailable",
        "message": (
            "This restaurant's subscription is not currently active."
        ),
        "action": "Contact the restaurant",
    }


def organization_has_subscription_access(organization):
    """
    Backward-compatible boolean access check.
    """

    return get_organization_access_issue(organization) is None
