
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class Organization(models.Model):
    """A restaurant business registered on SmartServe."""

    class Status(models.TextChoices):
        TRIAL = "TRIAL", "Trial"
        ACTIVE = "ACTIVE", "Active"
        SUSPENDED = "SUSPENDED", "Suspended"
        CANCELLED = "CANCELLED", "Cancelled"

    id = models.BigAutoField(primary_key=True)

    name = models.CharField(max_length=200)
    business_name = models.CharField(max_length=255, blank=True)
    email = models.EmailField(blank=True)
    phone_number = models.CharField(max_length=20, blank=True)

    country_code = models.CharField(max_length=2, default="GH")
    currency = models.CharField(max_length=3, default="GHC")
    timezone = models.CharField(max_length=50, default="Africa/Accra")

    branch_manager_qr_download_override = models.BooleanField(
        null=True,
        blank=True,
        default=None,
        help_text=(
            "Override the global branch-manager QR download policy. "
            "Leave blank to inherit the global setting."
        ),
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.TRIAL,
        db_index=True,
    )

    # Archiving is separate from operational and subscription status.
    # Archived organizations remain in the database with all related records.
    is_archived = models.BooleanField(default=False, db_index=True)
    archived_at = models.DateTimeField(null=True, blank=True)

    # First-login setup is enabled only for organizations created through
    # the Platform Owner onboarding workflow. Existing organizations are
    # not forced through the wizard.
    onboarding_required = models.BooleanField(default=False, db_index=True)
    onboarding_menu_completed = models.BooleanField(default=False)
    onboarding_staff_skipped = models.BooleanField(default=False)
    onboarding_completed_at = models.DateTimeField(null=True, blank=True)
    owner_setup_email_sent_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Restaurant organization"
        verbose_name_plural = "Restaurant organizations"

    def save(self, *args, **kwargs):
        country = (self.country_code or "GH").upper()
        if country == "GH":
            self.currency = "GHC"
        elif country == "NG":
            self.currency = "NGN"
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class QRAccessPolicy(models.Model):
    """Global policy controlling branch-manager QR downloads."""

    id = models.PositiveSmallIntegerField(
        primary_key=True,
        default=1,
        editable=False,
    )

    branch_managers_can_download = models.BooleanField(
        default=True,
        help_text=(
            "When enabled, branch managers may download QR codes "
            "for branches to which they have active assignments, "
            "unless their organization overrides this setting."
        ),
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Global QR access policy"
        verbose_name_plural = "Global QR access policy"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "The global QR access policy cannot be deleted."
        )

    def __str__(self):
        return "Global branch QR access policy"


class Branch(models.Model):
    """A physical restaurant location belonging to an organization."""

    id = models.BigAutoField(primary_key=True)

    # Unique public identifier used for customer-facing QR ordering.
    # It is not a replacement for staff authentication or permissions.
    public_order_token = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
        db_index=True,
    )

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="branches",
    )

    name = models.CharField(max_length=200)
    branch_code = models.CharField(max_length=30, blank=True)

    email = models.EmailField(blank=True)
    phone_number = models.CharField(max_length=20, blank=True)

    address = models.TextField(blank=True)
    city = models.CharField(max_length=100, blank=True)
    region = models.CharField(max_length=100, blank=True)

    country_code = models.CharField(max_length=2, default="GH")

    is_active = models.BooleanField(default=True, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["organization__name", "name"]
        verbose_name = "Restaurant branch"
        verbose_name_plural = "Restaurant branches"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"],
                name="unique_branch_name_per_organization",
            ),
            models.UniqueConstraint(
                fields=["organization", "branch_code"],
                condition=~Q(branch_code=""),
                name="unique_branch_code_per_organization",
            ),
        ]

    def __str__(self):
        return f"{self.organization.name} - {self.name}"


class Membership(models.Model):
    """Connects a user to an organization or one of its branches."""

    class Role(models.TextChoices):
        OWNER = "OWNER", "Owner"
        ADMIN = "ADMIN", "Organization administrator"
        BRANCH_MANAGER = "BRANCH_MANAGER", "Branch manager"
        CASHIER = "CASHIER", "Cashier"
        KITCHEN_STAFF = "KITCHEN_STAFF", "Kitchen staff"
        DELIVERY_STAFF = "DELIVERY_STAFF", "Delivery staff"

    id = models.BigAutoField(primary_key=True)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="restaurant_memberships",
    )

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="memberships",
    )

    branch = models.ForeignKey(
        Branch,
        on_delete=models.CASCADE,
        related_name="memberships",
        null=True,
        blank=True,
    )

    role = models.CharField(
        max_length=30,
        choices=Role.choices,
    )

    is_active = models.BooleanField(default=True, db_index=True)

    joined_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["organization__name", "user__email"]
        verbose_name = "Restaurant membership"
        verbose_name_plural = "Restaurant memberships"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "organization"],
                condition=Q(branch__isnull=True),
                name="unique_org_level_membership",
            ),
            models.UniqueConstraint(
                fields=["user", "branch"],
                condition=Q(branch__isnull=False),
                name="unique_branch_level_membership",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        role__in=["OWNER", "ADMIN"],
                        branch__isnull=True,
                    )
                    | Q(
                        role__in=[
                            "BRANCH_MANAGER",
                            "CASHIER",
                            "KITCHEN_STAFF",
                            "DELIVERY_STAFF",
                        ],
                        branch__isnull=False,
                    )
                ),
                name="membership_role_matches_branch_scope",
            ),
        ]

    def clean(self):
        super().clean()

        if self.branch_id and self.organization_id:
            if self.branch.organization_id != self.organization_id:
                raise ValidationError({
                    "branch": (
                        "The selected branch must belong to "
                        "the selected organization."
                    )
                })

        if self.role in {
            self.Role.OWNER,
            self.Role.ADMIN,
        } and self.branch_id:
            raise ValidationError({
                "branch": (
                    "Owners and organization administrators "
                    "must have organization-level membership."
                )
            })

        if self.role in {
            self.Role.BRANCH_MANAGER,
            self.Role.CASHIER,
            self.Role.KITCHEN_STAFF,
            self.Role.DELIVERY_STAFF,
        } and not self.branch_id:
            raise ValidationError({
                "branch": (
                    "This role must be assigned to a specific branch."
                )
            })

    def __str__(self):
        scope = self.branch.name if self.branch else "All branches"

        return (
            f"{self.user.email} - "
            f"{self.organization.name} - "
            f"{self.get_role_display()} - "
            f"{scope}"
        )
