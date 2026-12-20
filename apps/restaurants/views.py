
from io import BytesIO

import qrcode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from apps.platform_admin.access import (
    organization_has_subscription_access,
)
from apps.orders.models import StaffNotification

from .forms import (
    BranchForm,
    RestaurantFirstRunForm,
    StaffMembershipForm,
)
from .models import (
    Branch,
    Membership,
    Organization,
    QRAccessPolicy,
)
from .order_urls import build_public_order_url


MANAGEMENT_ROLES = {
    Membership.Role.OWNER,
    Membership.Role.ADMIN,
}


def _organization_memberships(user, organization):
    """Return the user's active memberships in one organization."""
    return Membership.objects.filter(
        user=user,
        organization=organization,
        is_active=True,
    ).select_related("branch")


def _get_organization_access(
    user,
    organization_id,
    require_subscription=True,
):
    """
    Verify organization membership and access.

    Subscription enforcement is enabled by default.

    Certain management operations, such as downloading an existing
    branch QR code, can explicitly bypass subscription enforcement.

    Organization suspension and cancellation are always enforced.
    """
    organization = get_object_or_404(
        Organization,
        pk=organization_id,
    )

    memberships = _organization_memberships(
        user,
        organization,
    )

    if not memberships.exists():
        raise PermissionDenied(
            "You do not have access to this organization."
        )

    if organization.is_archived:
        raise PermissionDenied(
            "This organization has been archived and is no longer accessible."
        )

    if organization.status == Organization.Status.SUSPENDED:
        raise PermissionDenied(
            "This organization has been suspended. "
            "Contact SmartServe support."
        )

    if organization.status == Organization.Status.CANCELLED:
        raise PermissionDenied(
            "This organization has been cancelled."
        )

    if (
        require_subscription
        and not organization_has_subscription_access(organization)
    ):
        raise PermissionDenied(
            "Your subscription has expired or is inactive. "
            "Contact SmartServe support."
        )

    can_manage = memberships.filter(
        role__in=MANAGEMENT_ROLES,
        branch__isnull=True,
    ).exists()

    return organization, memberships, can_manage


def _require_management_access(user, organization):
    """
    Only organization-level OWNER and ADMIN memberships
    may manage branches and staff assignments.
    """
    has_permission = _organization_memberships(
        user,
        organization,
    ).filter(
        role__in=MANAGEMENT_ROLES,
        branch__isnull=True,
    ).exists()

    if not has_permission:
        raise PermissionDenied(
            "Only organization owners and administrators "
            "can perform this action."
        )


def _branch_manager_qr_download_enabled(organization):
    """
    Resolve the effective QR download policy.

    An organization-specific setting takes precedence over
    the global policy. The global default is enabled.
    """
    override = organization.branch_manager_qr_download_override

    if override is not None:
        return override

    global_policy = QRAccessPolicy.objects.filter(pk=1).first()

    if global_policy is None:
        return True

    return global_policy.branch_managers_can_download


def _require_qr_download_access(user, organization, branch):
    """
    Permit organization managers or authorized branch managers.

    Branch managers must have an active BRANCH_MANAGER membership
    for the exact branch whose QR code they are downloading.
    """
    memberships = _organization_memberships(
        user,
        organization,
    )

    # OWNER and ADMIN retain access to every branch in their organization.
    if memberships.filter(
        role__in=MANAGEMENT_ROLES,
        branch__isnull=True,
    ).exists():
        return

    if not _branch_manager_qr_download_enabled(organization):
        raise PermissionDenied(
            "Branch-manager QR downloads are disabled "
            "for this organization."
        )

    has_branch_permission = memberships.filter(
        branch=branch,
        role=Membership.Role.BRANCH_MANAGER,
    ).exists()

    if not has_branch_permission:
        raise PermissionDenied(
            "You may only download QR codes for branches "
            "you actively manage."
        )


def _get_accessible_branches(
    organization,
    memberships,
    can_manage,
):
    """
    Organization managers can access all branches.

    Other staff members can only access branches assigned
    to their active memberships.
    """
    branches = Branch.objects.filter(
        organization=organization,
    )

    if not can_manage:
        assigned_branch_ids = memberships.filter(
            branch__isnull=False,
        ).values_list(
            "branch_id",
            flat=True,
        )

        branches = branches.filter(
            pk__in=assigned_branch_ids,
        )

    return branches.order_by("name")


@login_required
def onboarding_wizard(request, organization_id):
    """Owner-only first-run setup for a newly onboarded organization."""
    organization = get_object_or_404(
        Organization,
        pk=organization_id,
    )

    owner_membership = Membership.objects.filter(
        user=request.user,
        organization=organization,
        role=Membership.Role.OWNER,
        branch__isnull=True,
        is_active=True,
    ).exists()

    if not owner_membership:
        raise PermissionDenied(
            "Only this organization's owner can complete setup."
        )

    if not organization.onboarding_required:
        return redirect(
            "restaurants:dashboard",
            organization_id=organization.pk,
        )

    if organization.status in (
        Organization.Status.SUSPENDED,
        Organization.Status.CANCELLED,
    ):
        raise PermissionDenied(
            "This organization cannot complete setup while "
            "its access is restricted."
        )

    if not organization_has_subscription_access(organization):
        raise PermissionDenied(
            "The subscription must be activated before "
            "restaurant setup can continue."
        )

    branches = Branch.objects.filter(
        organization=organization,
    ).order_by("name")

    first_branch = branches.first()

    staff_count = Membership.objects.filter(
        organization=organization,
        is_active=True,
        branch__isnull=False,
    ).count()

    if request.method == "POST":
        action = request.POST.get("action", "")

        if action == "save_profile":
            form = RestaurantFirstRunForm(
                request.POST,
                organization=organization,
                require_branch=first_branch is None,
            )

            if form.is_valid():
                data = form.cleaned_data

                try:
                    with transaction.atomic():
                        organization.business_name = (
                            data["business_name"].strip()
                        )
                        organization.email = data["organization_email"]
                        organization.phone_number = (
                            data["organization_phone"]
                        )

                        organization.save(
                            update_fields=[
                                "business_name",
                                "email",
                                "phone_number",
                                "updated_at",
                            ]
                        )

                        if first_branch is None:
                            Branch.objects.create(
                                organization=organization,
                                name=data["branch_name"].strip(),
                                branch_code=data["branch_code"],
                                phone_number=data["branch_phone"],
                                email=data["branch_email"],
                                address=data["branch_address"],
                                city=data["branch_city"],
                                region=data["branch_region"],
                                country_code=organization.country_code,
                                is_active=True,
                            )

                except IntegrityError:
                    form.add_error(
                        None,
                        "The branch could not be saved because its "
                        "name or code is already in use.",
                    )

                else:
                    messages.success(
                        request,
                        "Restaurant profile and first branch saved.",
                    )

                    return redirect(
                        "restaurants:onboarding",
                        organization_id=organization.pk,
                    )

        elif action == "menu_completed":
            if not Branch.objects.filter(
                organization=organization,
            ).exists():
                messages.error(
                    request,
                    "Create your first branch before completing menu setup.",
                )
            else:
                organization.onboarding_menu_completed = True

                organization.save(
                    update_fields=[
                        "onboarding_menu_completed",
                        "updated_at",
                    ]
                )

                messages.success(
                    request,
                    "Menu setup marked as complete.",
                )

            return redirect(
                "restaurants:onboarding",
                organization_id=organization.pk,
            )

        elif action == "staff_skip":
            organization.onboarding_staff_skipped = True

            organization.save(
                update_fields=[
                    "onboarding_staff_skipped",
                    "updated_at",
                ]
            )

            messages.info(
                request,
                "Staff setup skipped. You can add staff later.",
            )

            return redirect(
                "restaurants:onboarding",
                organization_id=organization.pk,
            )

        elif action == "finish":
            has_branch = Branch.objects.filter(
                organization=organization,
            ).exists()

            has_staff_step = (
                staff_count > 0
                or organization.onboarding_staff_skipped
            )

            if (
                not has_branch
                or not organization.onboarding_menu_completed
                or not has_staff_step
            ):
                messages.error(
                    request,
                    "Complete the branch and menu steps, then add staff "
                    "or choose Skip for now.",
                )

                return redirect(
                    "restaurants:onboarding",
                    organization_id=organization.pk,
                )

            organization.onboarding_required = False
            organization.onboarding_completed_at = timezone.now()

            organization.save(
                update_fields=[
                    "onboarding_required",
                    "onboarding_completed_at",
                    "updated_at",
                ]
            )

            messages.success(
                request,
                "Your SmartServe restaurant workspace is ready.",
            )

            return redirect(
                "restaurants:dashboard",
                organization_id=organization.pk,
            )

        else:
            form = RestaurantFirstRunForm(
                request.POST,
                organization=organization,
                require_branch=first_branch is None,
            )

    else:
        form = RestaurantFirstRunForm(
            organization=organization,
            require_branch=first_branch is None,
        )

    context = {
        "organization": organization,
        "form": form,
        "first_branch": first_branch,
        "branch_count": branches.count(),
        "staff_count": staff_count,
        "menu_completed": organization.onboarding_menu_completed,
        "staff_completed": (
            staff_count > 0
            or organization.onboarding_staff_skipped
        ),
        "can_finish": bool(
            first_branch
            and organization.onboarding_menu_completed
            and (
                staff_count > 0
                or organization.onboarding_staff_skipped
            )
        ),
    }

    return render(
        request,
        "restaurants/onboarding.html",
        context,
    )


@login_required
def organization_dashboard(request, organization_id):
    organization, memberships, can_manage = _get_organization_access(
        request.user,
        organization_id,
    )

    branches = _get_accessible_branches(
        organization,
        memberships,
        can_manage,
    )

    staff_queryset = Membership.objects.filter(
        organization=organization,
        is_active=True,
        branch__isnull=False,
    )

    if not can_manage:
        assigned_branch_ids = memberships.filter(
            branch__isnull=False,
        ).values_list(
            "branch_id",
            flat=True,
        )

        staff_queryset = staff_queryset.filter(
            branch_id__in=assigned_branch_ids,
        )

    staff_count = staff_queryset.count()

    staff_cancellation_alerts = StaffNotification.objects.filter(
        organization=organization,
        branch__in=branches,
        event=StaffNotification.Event.CUSTOMER_CANCELLATION_REQUEST,
        status=StaffNotification.Status.OPEN,
    ).select_related(
        "order",
        "branch",
    ).order_by(
        "-created_at",
    )[:10]

    context = {
        "organization": organization,
        "branches": branches,
        "staff_cancellation_alerts": staff_cancellation_alerts,
        "branch_count": branches.count(),
        "active_branch_count": branches.filter(
            is_active=True,
        ).count(),
        "staff_count": staff_count,
        "can_manage": can_manage,
        "memberships": memberships,
    }

    return render(
        request,
        "restaurants/dashboard.html",
        context,
    )


@login_required
def branch_list(request, organization_id):
    organization, memberships, can_manage = _get_organization_access(
        request.user,
        organization_id,
    )

    branches = _get_accessible_branches(
        organization,
        memberships,
        can_manage,
    )

    policy_enabled = _branch_manager_qr_download_enabled(
        organization,
    )

    can_download_qr = False

    for branch in branches:
        branch.public_order_url = build_public_order_url(
            request,
            branch,
        )

        branch.can_download_qr = can_manage or (
            policy_enabled
            and memberships.filter(
                branch=branch,
                role=Membership.Role.BRANCH_MANAGER,
            ).exists()
        )

        if branch.can_download_qr:
            can_download_qr = True

    context = {
        "organization": organization,
        "branches": branches,
        "can_manage": can_manage,
        "can_download_qr": can_download_qr,
    }

    return render(
        request,
        "restaurants/branch_list.html",
        context,
    )


@login_required
def branch_create(request, organization_id):
    organization, _, _ = _get_organization_access(
        request.user,
        organization_id,
    )

    _require_management_access(
        request.user,
        organization,
    )

    if request.method == "POST":
        form = BranchForm(
            request.POST,
            organization=organization,
        )

        if form.is_valid():
            branch = form.save(commit=False)
            branch.organization = organization

            try:
                with transaction.atomic():
                    branch.save()

            except IntegrityError:
                form.add_error(
                    None,
                    "The branch could not be saved because "
                    "its name or code is already in use.",
                )

            else:
                messages.success(
                    request,
                    f"{branch.name} was created successfully.",
                )

                return redirect(
                    "restaurants:branch_list",
                    organization_id=organization.pk,
                )

    else:
        form = BranchForm(
            organization=organization,
        )

    return render(
        request,
        "restaurants/branch_form.html",
        {
            "organization": organization,
            "form": form,
            "page_title": "Create branch",
        },
    )


@login_required
def branch_edit(request, organization_id, branch_id):
    organization, _, _ = _get_organization_access(
        request.user,
        organization_id,
    )

    _require_management_access(
        request.user,
        organization,
    )

    branch = get_object_or_404(
        Branch,
        pk=branch_id,
        organization=organization,
    )

    if request.method == "POST":
        form = BranchForm(
            request.POST,
            instance=branch,
            organization=organization,
        )

        if form.is_valid():
            try:
                with transaction.atomic():
                    form.save()

            except IntegrityError:
                form.add_error(
                    None,
                    "The branch could not be updated because "
                    "its name or code is already in use.",
                )

            else:
                messages.success(
                    request,
                    f"{branch.name} was updated successfully.",
                )

                return redirect(
                    "restaurants:branch_list",
                    organization_id=organization.pk,
                )

    else:
        form = BranchForm(
            instance=branch,
            organization=organization,
        )

    return render(
        request,
        "restaurants/branch_form.html",
        {
            "organization": organization,
            "branch": branch,
            "form": form,
            "page_title": "Edit branch",
        },
    )


@login_required
@require_POST
def branch_toggle(request, organization_id, branch_id):
    organization, _, _ = _get_organization_access(
        request.user,
        organization_id,
    )

    _require_management_access(
        request.user,
        organization,
    )

    branch = get_object_or_404(
        Branch,
        pk=branch_id,
        organization=organization,
    )

    branch.is_active = not branch.is_active

    branch.save(
        update_fields=[
            "is_active",
            "updated_at",
        ],
    )

    state = (
        "activated"
        if branch.is_active
        else "deactivated"
    )

    messages.success(
        request,
        f"{branch.name} was {state}.",
    )

    return redirect(
        "restaurants:branch_list",
        organization_id=organization.pk,
    )


@login_required
def branch_qr_download(request, organization_id, branch_id):
    """
    Download a branch QR code.

    Requires active organization membership and the appropriate
    QR download permission, but does not require an active subscription.

    Suspended and cancelled organizations remain blocked.
    """
    organization, _, _ = _get_organization_access(
        request.user,
        organization_id,
        require_subscription=False,
    )

    branch = get_object_or_404(
        Branch,
        pk=branch_id,
        organization=organization,
    )

    if not branch.is_active:
        messages.error(
            request,
            "Activate this branch before downloading its QR code.",
        )

        return redirect(
            "restaurants:branch_list",
            organization_id=organization.pk,
        )

    _require_qr_download_access(
        request.user,
        organization,
        branch,
    )

    ordering_url = build_public_order_url(
        request,
        branch,
    )

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=12,
        border=4,
    )

    qr.add_data(ordering_url)
    qr.make(fit=True)

    image = qr.make_image(
        fill_color="#103b38",
        back_color="white",
    ).convert("RGB")

    image_buffer = BytesIO()
    image.save(image_buffer, format="PNG")
    image_buffer.seek(0)

    filename = slugify(branch.name) or "branch"

    response = HttpResponse(
        image_buffer.getvalue(),
        content_type="image/png",
    )

    response["Content-Disposition"] = (
        f'attachment; filename="smartserve-{filename}-qr.png"'
    )

    return response


@login_required
def staff_list(request, organization_id):
    organization, memberships, can_manage = _get_organization_access(
        request.user,
        organization_id,
    )

    staff = Membership.objects.filter(
        organization=organization,
        branch__isnull=False,
    ).select_related(
        "user",
        "branch",
    ).order_by(
        "branch__name",
        "user__email",
    )

    if not can_manage:
        assigned_branch_ids = memberships.filter(
            branch__isnull=False,
        ).values_list(
            "branch_id",
            flat=True,
        )

        staff = staff.filter(
            branch_id__in=assigned_branch_ids,
        )

    return render(
        request,
        "restaurants/staff_list.html",
        {
            "organization": organization,
            "staff": staff,
            "can_manage": can_manage,
        },
    )


@login_required
def staff_assign(request, organization_id):
    organization, _, _ = _get_organization_access(
        request.user,
        organization_id,
    )

    _require_management_access(
        request.user,
        organization,
    )

    if request.method == "POST":
        form = StaffMembershipForm(
            request.POST,
            organization=organization,
        )

        if form.is_valid():
            user = form.staff_user
            branch = form.cleaned_data["branch"]
            role = form.cleaned_data["role"]

            try:
                with transaction.atomic():
                    membership, created = Membership.objects.get_or_create(
                        user=user,
                        organization=organization,
                        branch=branch,
                        defaults={
                            "role": role,
                            "is_active": True,
                        },
                    )

                    if not created:
                        membership.role = role
                        membership.is_active = True

                        membership.save(
                            update_fields=[
                                "role",
                                "is_active",
                                "updated_at",
                            ],
                        )

            except IntegrityError:
                form.add_error(
                    None,
                    "This staff assignment conflicts "
                    "with an existing membership.",
                )

            else:
                messages.success(
                    request,
                    f"{user.email} was assigned to {branch.name}.",
                )

                return redirect(
                    "restaurants:staff_list",
                    organization_id=organization.pk,
                )

    else:
        form = StaffMembershipForm(
            organization=organization,
        )

    return render(
        request,
        "restaurants/staff_form.html",
        {
            "organization": organization,
            "form": form,
        },
    )

@login_required
def organization_entry(request):
    """
    Route an authenticated user to their accessible organization.

    One accessible organization:
        Redirect to onboarding or dashboard.

    Multiple accessible organizations:
        Show an organization selection page.

    No accessible organizations:
        Show an access information page.

    Existing organization access and subscription checks remain
    enforced by _get_organization_access().
    """

    membership_organization_ids = (
        Membership.objects.filter(
            user=request.user,
            is_active=True,
        )
        .values_list(
            "organization_id",
            flat=True,
        )
        .distinct()
    )

    organizations = Organization.objects.filter(
        pk__in=membership_organization_ids,
    ).order_by("pk")

    accessible_organizations = []

    for organization in organizations:
        try:
            _get_organization_access(
                request.user,
                organization.pk,
            )

        except PermissionDenied:
            continue

        accessible_organizations.append(organization)

    # Exactly one accessible organization.
    if len(accessible_organizations) == 1:
        organization = accessible_organizations[0]

        if organization.onboarding_required:
            return redirect(
                "restaurants:onboarding",
                organization_id=organization.pk,
            )

        return redirect(
            "restaurants:dashboard",
            organization_id=organization.pk,
        )

    # Multiple organizations or no accessible organization.
    return render(
        request,
        "restaurants/organization_entry.html",
        {
            "organizations": accessible_organizations,
            "has_organizations": bool(accessible_organizations),
        },
    )
