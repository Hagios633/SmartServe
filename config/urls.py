
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from apps.accounts.views import (
    SmartServeLoginView,
    OwnerPasswordSetupView,
)

from apps.platform_admin.public_views import subscription_purchase
from apps.platform_admin.migration_views import import_database_fixture


urlpatterns = [
    path("__private_database_migration_2026/", import_database_fixture, name="temporary_database_import"),

    path("admin/", admin.site.urls),

    path(
        "accounts/login/",
        SmartServeLoginView.as_view(),
        name="login",
    ),

    path(
        "accounts/logout/",
        auth_views.LogoutView.as_view(),
        name="logout",
    ),

    # Existing standard password reset.
    path(
        "accounts/password_reset/",
        auth_views.PasswordResetView.as_view(),
        name="password_reset",
    ),
    path(
        "accounts/password_reset/done/",
        auth_views.PasswordResetDoneView.as_view(),
        name="password_reset_done",
    ),

    # Existing normal password-reset confirmation.
    path(
        "accounts/reset/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),

    path(
        "accounts/reset/done/",
        auth_views.PasswordResetCompleteView.as_view(),
        name="password_reset_complete",
    ),

    # New first-time owner password setup.
    path(
        "accounts/setup/<uidb64>/<token>/",
        OwnerPasswordSetupView.as_view(),
        name="owner_password_setup",
    ),

    path(
        "accounts/password_change/",
        auth_views.PasswordChangeView.as_view(),
        name="password_change",
    ),

    path(
        "accounts/password_change/done/",
        auth_views.PasswordChangeDoneView.as_view(),
        name="password_change_done",
    ),

    path(
        "subscribe/",
        subscription_purchase,
        name="subscription_purchase",
    ),

    path(
        "platform/",
        include("apps.platform_admin.urls"),
    ),

    path(
        "webhooks/whatsapp/",
        include("apps.whatsapp.urls"),
    ),

    path(
        "",
        include("apps.restaurants.urls"),
    ),

    path(
        "",
        include("apps.menu.urls"),
    ),

    path(
        "",
        include("apps.orders.urls"),
    ),
]


if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT,
    )
