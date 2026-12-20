
from django.contrib import admin

from .models import Organization, QRAccessPolicy


@admin.register(QRAccessPolicy)
class QRAccessPolicyAdmin(admin.ModelAdmin):
    list_display = (
        "branch_managers_can_download",
        "updated_at",
    )

    fields = (
        "branch_managers_can_download",
        "updated_at",
    )

    readonly_fields = ("updated_at",)

    def has_module_permission(self, request):
        return (
            request.user.is_active
            and request.user.is_superuser
        )

    def has_view_permission(self, request, obj=None):
        return (
            request.user.is_active
            and request.user.is_superuser
        )

    def has_add_permission(self, request):
        if not request.user.is_active or not request.user.is_superuser:
            return False

        return not QRAccessPolicy.objects.exists()

    def has_change_permission(self, request, obj=None):
        return (
            request.user.is_active
            and request.user.is_superuser
        )

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "status",
        "branch_manager_qr_download_override",
    )

    search_fields = (
        "name",
        "business_name",
        "email",
    )

    list_filter = (
        "status",
        "branch_manager_qr_download_override",
    )

    fields = (
        "name",
        "business_name",
        "email",
        "phone_number",
        "country_code",
        "currency",
        "timezone",
        "status",
        "branch_manager_qr_download_override",
    )

    def has_module_permission(self, request):
        return (
            request.user.is_active
            and request.user.is_superuser
        )

    def has_view_permission(self, request, obj=None):
        return (
            request.user.is_active
            and request.user.is_superuser
        )

    def has_add_permission(self, request):
        return (
            request.user.is_active
            and request.user.is_superuser
        )

    def has_change_permission(self, request, obj=None):
        return (
            request.user.is_active
            and request.user.is_superuser
        )

    def has_delete_permission(self, request, obj=None):
        # Organizations must be archived through the Platform Owner Portal.
        # Permanent deletion would destroy business and audit history.
        return False
