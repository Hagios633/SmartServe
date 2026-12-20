from io import BytesIO

import qrcode

from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.text import slugify
from django.db.models import Prefetch

from apps.platform_admin.access import organization_has_subscription_access

from .models import Branch, Organization
from .order_urls import build_public_order_url


def _attach_branch_public_urls(request, branches):
    """Attach the public ordering and QR URLs to each branch instance."""
    for branch in branches:
        branch.customer_order_url = build_public_order_url(request, branch)
        branch.customer_qr_url = reverse(
            "restaurants:public_branch_qr",
            kwargs={"public_order_token": branch.public_order_token},
        )
        branch.customer_qr_download_url = f"{branch.customer_qr_url}?download=1"
    return branches


def _public_organizations():
    """Return organizations that are not archived and are operationally eligible."""
    active_branches = (
        Branch.objects.filter(is_active=True)
        .order_by("name")
    )

    return (
        Organization.objects.filter(
            is_archived=False,
            status__in=("TRIAL", "ACTIVE"),
        )
        .prefetch_related(
            Prefetch(
                "branches",
                queryset=active_branches,
                to_attr="active_public_branches",
            )
        )
        .order_by("name")
    )


def public_home(request):
    """SmartServe public homepage with one directory card per restaurant."""
    public_restaurants = []

    for organization in _public_organizations():
        branches = organization.active_public_branches

        if not branches or not organization_has_subscription_access(organization):
            continue

        _attach_branch_public_urls(request, branches)
        public_restaurants.append({
            "organization": organization,
            "branches": branches,
            "branch_count": len(branches),
            "public_page_url": reverse(
                "restaurants:public_organization",
                kwargs={
                    "organization_id": organization.pk,
                    "organization_slug": slugify(organization.name) or f"restaurant-{organization.pk}",
                },
            ),
        })

    return render(
        request,
        "restaurants/public_home.html",
        {"public_restaurants": public_restaurants},
    )


def public_organization(request, organization_id, organization_slug):
    """Public ordering directory page for one restaurant organization."""
    organization = get_object_or_404(
        Organization,
        pk=organization_id,
        is_archived=False,
        status__in=("TRIAL", "ACTIVE"),
    )

    if not organization_has_subscription_access(organization):
        raise Http404("This restaurant is not currently available.")

    canonical_slug = slugify(organization.name) or f"restaurant-{organization.pk}"
    if organization_slug != canonical_slug:
        return redirect(
            "restaurants:public_organization",
            organization_id=organization.pk,
            organization_slug=canonical_slug,
            permanent=True,
        )

    branches = list(
        Branch.objects.filter(
            organization=organization,
            is_active=True,
        ).order_by("name")
    )

    if not branches:
        raise Http404("This restaurant has no active ordering branches.")

    _attach_branch_public_urls(request, branches)

    return render(
        request,
        "restaurants/public_organization.html",
        {
            "organization": organization,
            "public_order_branches": branches,
        },
    )


def public_branch_qr(request, public_order_token):
    branch = get_object_or_404(
        Branch.objects.select_related("organization"),
        public_order_token=public_order_token,
        is_active=True,
    )

    # Archived and operationally ineligible organizations must return 404.
    if branch.organization.is_archived:
        raise Http404("This restaurant is not available.")

    if branch.organization.status not in ("TRIAL", "ACTIVE"):
        raise Http404("This restaurant is not available.")

    if not organization_has_subscription_access(branch.organization):
        raise Http404("This restaurant is not currently available.")

    ordering_url = build_public_order_url(request, branch)

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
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

    response = HttpResponse(image_buffer.getvalue(), content_type="image/png")
    if request.GET.get("download") == "1":
        response["Content-Disposition"] = (
            f'attachment; filename="smartserve-branch-{branch.pk}-qr.png"'
        )

    response["Cache-Control"] = "private, max-age=300"
    return response
