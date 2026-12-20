from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q


class SubscriptionPlan(models.Model):
    name = models.CharField(max_length=100)
    code = models.SlugField(max_length=100, unique=True)
    description = models.TextField(blank=True)

    trial_days = models.PositiveSmallIntegerField(default=14)

    max_branches = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Leave blank for unlimited branches.",
    )
    max_staff = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Leave blank for unlimited staff.",
    )

    has_pos = models.BooleanField(default=True)
    has_qr_ordering = models.BooleanField(default=True)
    has_kitchen_display = models.BooleanField(default=True)
    has_whatsapp = models.BooleanField(default=False)

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class SubscriptionPlanPrice(models.Model):
    class Currency(models.TextChoices):
        GHS = "GHS", "GHC (Ghana)"
        NGN = "NGN", "NGN (Nigeria)"

    plan = models.ForeignKey(
        SubscriptionPlan,
        on_delete=models.CASCADE,
        related_name="prices",
    )

    currency = models.CharField(
        max_length=3,
        choices=Currency.choices,
    )

    monthly_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )

    annual_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["currency"]
        constraints = [
            models.UniqueConstraint(
                fields=["plan", "currency"],
                name="unique_plan_currency_price",
            ),
        ]

    def __str__(self):
        return f"{self.plan.name} - {self.currency}"


class OrganizationSubscription(models.Model):
    class Status(models.TextChoices):
        TRIAL = "TRIAL", "Trial"
        ACTIVE = "ACTIVE", "Active"
        PAST_DUE = "PAST_DUE", "Past Due"
        EXPIRED = "EXPIRED", "Expired"
        SUSPENDED = "SUSPENDED", "Suspended"
        CANCELLED = "CANCELLED", "Cancelled"

    class BillingCycle(models.TextChoices):
        MONTHLY = "MONTHLY", "Monthly"
        ANNUAL = "ANNUAL", "Annual"

    class Currency(models.TextChoices):
        GHS = "GHS", "GHC (Ghana)"
        NGN = "NGN", "NGN (Nigeria)"

    organization = models.ForeignKey(
        "restaurants.Organization",
        on_delete=models.PROTECT,
        related_name="subscriptions",
    )

    plan = models.ForeignKey(
        SubscriptionPlan,
        on_delete=models.PROTECT,
        related_name="subscriptions",
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.TRIAL,
    )

    billing_cycle = models.CharField(
        max_length=10,
        choices=BillingCycle.choices,
        default=BillingCycle.MONTHLY,
    )

    currency = models.CharField(
        max_length=3,
        choices=Currency.choices,
    )

    is_current = models.BooleanField(default=True)

    starts_at = models.DateTimeField()
    trial_ends_at = models.DateTimeField(null=True, blank=True)
    current_period_start = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    grace_period_ends_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    notes = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_platform_subscriptions",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization"],
                condition=Q(is_current=True),
                name="unique_current_org_subscription",
            ),
        ]
        indexes = [
            models.Index(
                fields=["status", "current_period_end"],
                name="subscription_status_period_idx",
            ),
            models.Index(
                fields=["organization", "is_current"],
                name="subscription_org_current_idx",
            ),
        ]

    def __str__(self):
        return f"{self.organization} - {self.plan.name}"


class SubscriptionPayment(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending Verification"
        VERIFIED = "VERIFIED", "Verified"
        REJECTED = "REJECTED", "Rejected"

    class PaymentMethod(models.TextChoices):
        CASH = "CASH", "Cash"
        BANK_TRANSFER = "BANK_TRANSFER", "Bank Transfer"
        MOBILE_MONEY = "MOBILE_MONEY", "Mobile Money"
        OTHER = "OTHER", "Other"
        PAYSTACK = "PAYSTACK", "Paystack (MoMo / Card / Bank Transfer)"

    subscription = models.ForeignKey(
        OrganizationSubscription,
        on_delete=models.PROTECT,
        related_name="payments",
    )

    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )

    currency = models.CharField(
        max_length=3,
        choices=OrganizationSubscription.Currency.choices,
    )

    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
    )

    reference = models.CharField(max_length=150, blank=True)

    gateway_reference = models.CharField(
        max_length=100,
        unique=True,
        null=True,
        blank=True,
    )
    gateway_authorization_url = models.URLField(blank=True)
    gateway_access_code = models.CharField(max_length=100, blank=True)
    gateway_channel = models.CharField(max_length=40, blank=True)
    gateway_response = models.JSONField(default=dict, blank=True)
    gateway_verified_at = models.DateTimeField(null=True, blank=True)
    customer_email_sent_at = models.DateTimeField(null=True, blank=True)

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
    )

    paid_at = models.DateTimeField(null=True, blank=True)

    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="recorded_subscription_payments",
    )

    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_subscription_payments",
    )

    verified_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["status", "created_at"],
                name="payment_status_created_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.subscription.organization} - "
            f"{self.amount} {self.currency}"
        )


class SubscriptionPurchaseIntent(models.Model):
    """Unprovisioned customer checkout; organization creation waits for verified payment."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending payment"
        COMPLETED = "COMPLETED", "Completed"
        EXPIRED = "EXPIRED", "Expired"

    organization_name = models.CharField(max_length=200)
    business_name = models.CharField(max_length=255, blank=True)
    owner_first_name = models.CharField(max_length=150)
    owner_last_name = models.CharField(max_length=150)
    email = models.EmailField(db_index=True)
    phone_number = models.CharField(max_length=20)
    country_code = models.CharField(max_length=2)
    plan = models.ForeignKey(
        SubscriptionPlan, on_delete=models.PROTECT, related_name="purchase_intents"
    )
    billing_cycle = models.CharField(
        max_length=10, choices=OrganizationSubscription.BillingCycle.choices
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(
        max_length=3, choices=OrganizationSubscription.Currency.choices
    )
    gateway_reference = models.CharField(max_length=100, unique=True)
    gateway_authorization_url = models.URLField(blank=True)
    gateway_access_code = models.CharField(max_length=100, blank=True)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    payment = models.OneToOneField(
        SubscriptionPayment, on_delete=models.PROTECT, null=True, blank=True,
        related_name="purchase_intent",
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "created_at"], name="purchase_intent_status_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["email"], condition=Q(status="PENDING"),
                name="unique_pending_purchase_email",
            ),
        ]

    def __str__(self):
        return f"{self.organization_name} - {self.gateway_reference}"


class OrganizationStatusHistory(models.Model):
    class Action(models.TextChoices):
        SUSPENDED = "SUSPENDED", "Suspended"
        REACTIVATED = "REACTIVATED", "Reactivated"
        ARCHIVED = "ARCHIVED", "Archived"
        RESTORED = "RESTORED", "Restored"

    organization = models.ForeignKey(
        "restaurants.Organization",
        on_delete=models.PROTECT,
        related_name="status_history",
    )

    action = models.CharField(
        max_length=20,
        choices=Action.choices,
    )

    status_before = models.CharField(max_length=20)
    status_after = models.CharField(max_length=20)

    reason = models.TextField()

    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="organization_status_actions",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["organization", "-created_at"],
                name="org_status_history_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.organization.name} - "
            f"{self.get_action_display()}"
        )

class SubscriptionPaymentEditHistory(models.Model):
    # Immutable audit record for manual Platform Owner payment corrections.
    payment = models.ForeignKey(SubscriptionPayment, on_delete=models.PROTECT, related_name="edit_history")
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="subscription_payment_edits")
    reason = models.TextField()
    before_data = models.JSONField(default=dict, blank=True)
    after_data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["payment", "-created_at"], name="pay_edit_history_idx")]
    def __str__(self):
        return f"Payment {self.payment_id} edited at {self.created_at}"


class SubscriptionChangeHistory(models.Model):
    """Audit trail for Platform Owner edits to subscription configuration."""

    subscription = models.ForeignKey(
        OrganizationSubscription,
        on_delete=models.PROTECT,
        related_name="change_history",
    )
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subscription_changes",
    )
    reason = models.TextField()
    before_data = models.JSONField(default=dict, blank=True)
    after_data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["subscription", "-created_at"],
                name="sub_change_history_idx",
            ),
        ]

    def __str__(self):
        return f"Subscription {self.subscription_id} updated at {self.created_at}"

class OrganizationDeletionLog(models.Model):
    """
    Permanent audit record for a Software Owner's deletion of a
    test organization. This model deliberately has no FK to Organization.
    """

    organization_id_snapshot = models.CharField(max_length=64)
    organization_name = models.CharField(max_length=200)
    business_name = models.CharField(max_length=255, blank=True)
    organization_email = models.EmailField(blank=True)

    reason = models.TextField()

    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="organization_deletions",
    )

    deleted_by_email = models.EmailField(blank=True)

    deletion_summary = models.JSONField(default=dict, blank=True)

    deleted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-deleted_at"]
        verbose_name = "Organization deletion log"
        verbose_name_plural = "Organization deletion logs"
        indexes = [
            models.Index(
                fields=["organization_id_snapshot", "-deleted_at"],
                name="org_deletion_snapshot_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.organization_name} "
            f"(ID: {self.organization_id_snapshot}) "
            f"deleted at {self.deleted_at}"
        )
