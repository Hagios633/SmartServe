
from django.urls import path

from . import deletion_views, organization_edit_views, public_views, views

app_name = "platform_admin"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),

    # Organizations
    path(
        "organizations/",
        views.organization_list,
        name="organizations",
    ),
    path(
        "organizations/create/",
        views.organization_create,
        name="organization_create",
    ),
    path(
        "organizations/<int:organization_id>/edit/",
        organization_edit_views.organization_edit,
        name="organization_edit",
    ),
    path(
        "organizations/<int:organization_id>/status/<str:action>/",
        views.organization_status_change,
        name="organization_status_change",
    ),
    path(
        "organizations/<int:organization_id>/archive/<str:action>/",
        views.organization_archive_change,
        name="organization_archive_change",
    ),
    path(
        "organizations/<int:organization_id>/history/",
        views.organization_status_history,
        name="organization_status_history",
    ),
    path(
        "organizations/<int:organization_id>/permanent-delete/",
        deletion_views.organization_permanent_delete,
        name="organization_permanent_delete",
    ),

    # Subscription plans
    path("plans/", views.plan_list, name="plans"),
    path("plans/create/", views.plan_create, name="plan_create"),
    path(
        "plans/<int:plan_id>/edit/",
        views.plan_edit,
        name="plan_edit",
    ),

    # Subscriptions
    path("subscriptions/", views.subscription_list, name="subscriptions"),
    path(
        "subscriptions/create/",
        views.subscription_create,
        name="subscription_create",
    ),
    path(
        "subscriptions/<int:subscription_id>/edit/",
        views.subscription_edit,
        name="subscription_edit",
    ),
    path(
        "subscriptions/<int:subscription_id>/cancel/",
        views.subscription_cancel,
        name="subscription_cancel",
    ),

    # Payments
    path("payments/", views.payment_list, name="payments"),
    path("payments/<int:payment_id>/edit/", views.payment_edit, name="payment_edit"),
    path(
        "payments/create/",
        views.payment_create,
        name="payment_create",
    ),
    path(
        "payments/<int:payment_id>/verify/",
        views.payment_verify,
        name="payment_verify",
    ),
    path(
        "payments/<int:payment_id>/reject/",
        views.payment_reject,
        name="payment_reject",
    ),
    path(
        "payments/<int:payment_id>/paystack/",
        views.paystack_initialize,
        name="paystack_initialize",
    ),
    path(
        "payments/paystack/callback/",
        views.paystack_callback,
        name="paystack_callback",
    ),
    path(
        "payments/paystack/result/<str:reference>/",
        public_views.paystack_result,
        name="paystack_result",
    ),
    path(
        "webhooks/paystack/",
        views.paystack_webhook,
        name="paystack_webhook",
    ),
]
