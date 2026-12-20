
from apps.restaurants.models import Membership


def smartserve_navigation(request):
    """
    Provide organization-aware navigation permissions to templates.

    Navigation visibility is supplementary only. Existing view-level
    permission checks remain responsible for authorization.
    """
    defaults = {
        "organization": None,
        "is_organization_manager": False,
        "can_view_restaurants": False,
        "can_manage_central_menu": False,
        "can_manage_branch_menu": False,
        "can_access_pos": False,
        "can_access_kitchen": False,
    }

    user = getattr(request, "user", None)

    if not user or not user.is_authenticated:
        return {"smartserve_nav": defaults}

    resolver_match = getattr(request, "resolver_match", None)

    if resolver_match is None:
        return {"smartserve_nav": defaults}

    organization_id = resolver_match.kwargs.get("organization_id")

    if not organization_id:
        return {"smartserve_nav": defaults}

    memberships = list(
        Membership.objects.filter(
            user=user,
            organization_id=organization_id,
            is_active=True,
        ).select_related(
            "organization",
            "branch",
        )
    )

    if not memberships:
        return {"smartserve_nav": defaults}

    organization = memberships[0].organization

    organization_managers = {
        Membership.Role.OWNER,
        Membership.Role.ADMIN,
    }

    roles = {membership.role for membership in memberships}

    is_organization_manager = any(
        membership.role in organization_managers
        and membership.branch_id is None
        for membership in memberships
    )

    has_branch_manager = Membership.Role.BRANCH_MANAGER in roles

    can_access_pos = bool(
        roles.intersection({
            Membership.Role.OWNER,
            Membership.Role.ADMIN,
            Membership.Role.BRANCH_MANAGER,
            Membership.Role.CASHIER,
        })
    )

    can_access_kitchen = bool(
        roles.intersection({
            Membership.Role.OWNER,
            Membership.Role.ADMIN,
            Membership.Role.BRANCH_MANAGER,
            Membership.Role.KITCHEN_STAFF,
        })
    )

    navigation = {
        "organization": organization,
        "is_organization_manager": is_organization_manager,
        "can_view_restaurants": True,
        "can_manage_central_menu": is_organization_manager,
        "can_manage_branch_menu": (
            is_organization_manager or has_branch_manager
        ),
        "can_access_pos": can_access_pos,
        "can_access_kitchen": can_access_kitchen,
    }

    return {"smartserve_nav": navigation}
