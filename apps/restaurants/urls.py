
from django.urls import path

from . import public_views, views

app_name = "restaurants"

urlpatterns = [
    path("", public_views.public_home, name="home"),

    path(
        "r/<int:organization_id>/<slug:organization_slug>/",
        public_views.public_organization,
        name="public_organization",
    ),

    path(
        "order-qr/<uuid:public_order_token>.png",
        public_views.public_branch_qr,
        name="public_branch_qr",
    ),

    # Organization-aware entry point.
    path(
        "organizations/",
        views.organization_entry,
        name="organization_entry",
    ),

    path(
        "organizations/<str:organization_id>/setup/",
        views.onboarding_wizard,
        name="onboarding",
    ),

    path(
        "organizations/<str:organization_id>/",
        views.organization_dashboard,
        name="dashboard",
    ),

    path(
        "organizations/<str:organization_id>/branches/",
        views.branch_list,
        name="branch_list",
    ),

    path(
        "organizations/<str:organization_id>/branches/create/",
        views.branch_create,
        name="branch_create",
    ),

    path(
        "organizations/<str:organization_id>/branches/<str:branch_id>/edit/",
        views.branch_edit,
        name="branch_edit",
    ),

    path(
        "organizations/<str:organization_id>/branches/<str:branch_id>/toggle/",
        views.branch_toggle,
        name="branch_toggle",
    ),

    path(
        "organizations/<str:organization_id>/branches/<str:branch_id>/qr-code/",
        views.branch_qr_download,
        name="branch_qr_download",
    ),

    path(
        "organizations/<str:organization_id>/staff/",
        views.staff_list,
        name="staff_list",
    ),

    path(
        "organizations/<str:organization_id>/staff/assign/",
        views.staff_assign,
        name="staff_assign",
    ),
]
