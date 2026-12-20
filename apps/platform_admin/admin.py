
from django.contrib import admin

from .models import (
    OrganizationSubscription,
    SubscriptionPayment,
    SubscriptionPlan,
    SubscriptionPlanPrice,
    SubscriptionPurchaseIntent,
)


class SubscriptionPlanPriceInline(admin.TabularInline):
    model = SubscriptionPlanPrice
    extra = 1


@admin.register(SubscriptionPlan)
class SubscriptionPlanAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "code",
        "trial_days",
        "max_branches",
        "max_staff",
        "is_active",
    )
    list_filter = ("is_active",)
    search_fields = ("name", "code")
    prepopulated_fields = {"code": ("name",)}
    inlines = [SubscriptionPlanPriceInline]


@admin.register(OrganizationSubscription)
class OrganizationSubscriptionAdmin(admin.ModelAdmin):
    list_display = (
        "organization",
        "plan",
        "status",
        "billing_cycle",
        "currency",
        "is_current",
        "current_period_end",
    )
    list_filter = (
        "status",
        "billing_cycle",
        "currency",
        "is_current",
    )
    search_fields = (
        "organization__name",
        "organization__business_name",
        "plan__name",
    )
    readonly_fields = ("created_at", "updated_at")


@admin.register(SubscriptionPayment)
class SubscriptionPaymentAdmin(admin.ModelAdmin):
    list_display = (
        "subscription",
        "amount",
        "currency",
        "payment_method",
        "status",
        "paid_at",
        "verified_by",
        "gateway_reference",
        "customer_email_sent_at",
    )
    list_filter = (
        "status",
        "payment_method",
        "currency",
    )
    search_fields = (
        "reference",
        "gateway_reference",
        "subscription__organization__name",
        "subscription__organization__business_name",
    )
    readonly_fields = (
        "created_at", "gateway_reference", "gateway_authorization_url",
        "gateway_access_code", "gateway_channel", "gateway_response",
        "gateway_verified_at", "customer_email_sent_at",
    )


@admin.register(SubscriptionPurchaseIntent)
class SubscriptionPurchaseIntentAdmin(admin.ModelAdmin):
    list_display = (
        "organization_name", "email", "plan", "amount", "currency",
        "billing_cycle", "status", "gateway_reference", "created_at",
    )
    list_filter = ("status", "currency", "billing_cycle", "country_code")
    search_fields = ("organization_name", "email", "gateway_reference")
    readonly_fields = (
        "gateway_reference", "gateway_authorization_url", "gateway_access_code",
        "payment", "completed_at", "created_at",
    )
