
from django.contrib import admin

from .models import WhatsAppIntegration, WhatsAppMessage


@admin.register(WhatsAppIntegration)
class WhatsAppIntegrationAdmin(admin.ModelAdmin):
    list_display = (
        "organization",
        "branch",
        "phone_number_id",
        "display_phone_number",
        "is_active",
        "created_at",
    )

    list_filter = (
        "is_active",
        "organization",
    )

    search_fields = (
        "organization__name",
        "branch__name",
        "phone_number_id",
        "business_account_id",
        "display_phone_number",
    )

    readonly_fields = (
        "created_at",
        "updated_at",
    )

    list_select_related = (
        "organization",
        "branch",
    )


@admin.register(WhatsAppMessage)
class WhatsAppMessageAdmin(admin.ModelAdmin):
    list_display = (
        "sender_phone",
        "profile_name",
        "message_type",
        "status",
        "integration",
        "received_at",
    )

    list_filter = (
        "status",
        "message_type",
        "received_at",
    )

    search_fields = (
        "message_id",
        "sender_phone",
        "profile_name",
        "text_body",
        "integration__phone_number_id",
    )

    readonly_fields = (
        "integration",
        "message_id",
        "sender_phone",
        "profile_name",
        "message_type",
        "text_body",
        "whatsapp_timestamp",
        "payload",
        "status",
        "received_at",
        "processed_at",
    )

    list_select_related = (
        "integration",
        "integration__organization",
        "integration__branch",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
