
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower, Trim

from apps.restaurants.models import Branch, Organization


class MenuCategory(models.Model):
    """A category used to organize a restaurant's menu."""

    id = models.BigAutoField(primary_key=True)

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="menu_categories",
    )

    name = models.CharField(max_length=120)

    description = models.TextField(blank=True)

    sort_order = models.PositiveIntegerField(default=0)

    is_active = models.BooleanField(default=True, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "Menu category"
        verbose_name_plural = "Menu categories"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"],
                name="unique_menu_category_per_org",
            ),
        ]



    def __str__(self):
        return self.name


class MenuItem(models.Model):
    """A food or drink product offered by a restaurant."""

    id = models.BigAutoField(primary_key=True)

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="menu_items",
    )

    category = models.ForeignKey(
        MenuCategory,
        on_delete=models.PROTECT,
        related_name="items",
    )

    name = models.CharField(max_length=180)

    description = models.TextField(blank=True)

    sku = models.CharField(
        max_length=60,
        blank=True,
    )

    price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )

    single_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    medium_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    family_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    image_url = models.URLField(blank=True)

    preparation_time_minutes = models.PositiveSmallIntegerField(
        default=0,
        help_text="Estimated preparation time in minutes.",
    )

    is_active = models.BooleanField(default=True, db_index=True)

    sort_order = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "Menu item"
        verbose_name_plural = "Menu items"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "sku"],
                condition=~Q(sku=""),
                name="unique_menu_item_sku_per_org",
            ),
            models.UniqueConstraint(
                "organization",
                Lower(Trim("name")),
                condition=Q(is_active=True),
                name="unique_active_menu_item_name_per_org",
            ),
            models.CheckConstraint(
                condition=Q(price__gte=0),
                name="menu_item_price_nonnegative",
            ),
        ]

    def clean(self):
        super().clean()

        if (
            self.organization_id
            and self.category_id
            and self.category.organization_id != self.organization_id
        ):
            raise ValidationError({
                "category": (
                    "The category must belong to the same "
                    "organization as the menu item."
                )
            })

    def save(self, *args, **kwargs):
        # Backward compatibility for legacy code supplying only `price`.
        if self._state.adding and self.price is not None:
            if (
                self.single_price == 0
                and self.medium_price == 0
                and self.family_price == 0
                and self.price != 0
            ):
                self.single_price = self.price
                self.medium_price = self.price
                self.family_price = self.price

        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class BranchMenuItem(models.Model):
    """
    Controls whether a menu item is offered at a particular branch.

    A branch may override the organization's standard menu price.
    """

    id = models.BigAutoField(primary_key=True)

    branch = models.ForeignKey(
        Branch,
        on_delete=models.CASCADE,
        related_name="menu_items",
    )

    menu_item = models.ForeignKey(
        MenuItem,
        on_delete=models.CASCADE,
        related_name="branch_availability",
    )

    branch_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
        help_text="Leave blank to use the standard menu item price.",
    )

    branch_single_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )

    branch_medium_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )

    branch_family_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )

    is_available = models.BooleanField(
        default=True,
        db_index=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["branch__name", "menu_item__name"]
        verbose_name = "Branch menu item"
        verbose_name_plural = "Branch menu items"
        constraints = [
            models.UniqueConstraint(
                fields=["branch", "menu_item"],
                name="unique_menu_item_per_branch",
            ),
            models.CheckConstraint(
                condition=(
                    Q(branch_price__isnull=True)
                    | Q(branch_price__gte=0)
                ),
                name="branch_menu_price_nonnegative",
            ),
        ]

    def clean(self):
        super().clean()

        if (
            self.branch_id
            and self.menu_item_id
            and self.branch.organization_id
            != self.menu_item.organization_id
        ):
            raise ValidationError({
                "menu_item": (
                    "The menu item and branch must belong "
                    "to the same organization."
                )
            })

    @property
    def effective_price(self):
        """Return the branch price or the standard menu price."""

        if self.branch_price is not None:
            return self.branch_price

        return self.menu_item.price

    def effective_package_price(self, package_size):
        size = str(package_size).upper()
        fields = {
            "SINGLE": ("branch_single_price", "single_price"),
            "MEDIUM": ("branch_medium_price", "medium_price"),
            "FAMILY": ("branch_family_price", "family_price"),
        }
        if size not in fields:
            raise ValueError("Invalid package size.")

        branch_field, menu_field = fields[size]
        branch_value = getattr(self, branch_field)

        if branch_value is not None:
            return branch_value

        # Backward compatibility with the former single branch price.
        if size == "SINGLE" and self.branch_price is not None:
            return self.branch_price

        return getattr(self.menu_item, menu_field)

    def __str__(self):
        return f"{self.branch.name} - {self.menu_item.name}"


class ModifierGroup(models.Model):
    """
    A group of choices customers can make when ordering an item.

    Examples: Choose a size, Select a drink, Add extras.
    """

    id = models.BigAutoField(primary_key=True)

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="modifier_groups",
    )

    class PricingType(models.TextChoices):
        ADD_ON = "ADD_ON", "Add-on pricing"
        FIXED_PRICE = "FIXED_PRICE", "Fixed package price"

    name = models.CharField(max_length=120)

    description = models.TextField(blank=True)

    pricing_type = models.CharField(
        max_length=20,
        choices=PricingType.choices,
        default=PricingType.ADD_ON,
        db_index=True,
    )

    min_selections = models.PositiveSmallIntegerField(default=0)

    max_selections = models.PositiveSmallIntegerField(default=1)

    is_active = models.BooleanField(default=True, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Modifier group"
        verbose_name_plural = "Modifier groups"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"],
                name="unique_modifier_group_per_org",
            ),
            models.CheckConstraint(
                condition=Q(max_selections__gte=models.F("min_selections")),
                name="modifier_max_gte_min",
            ),
        ]

    def clean(self):
        super().clean()

        if self.max_selections < self.min_selections:
            raise ValidationError({
                "max_selections": (
                    "Maximum selections cannot be less "
                    "than minimum selections."
                )
            })

        if self.pricing_type == self.PricingType.FIXED_PRICE:
            if self.min_selections != 1 or self.max_selections != 1:
                raise ValidationError({
                    "min_selections": (
                        "A fixed package group must require exactly one selection."
                    ),
                    "max_selections": (
                        "A fixed package group must allow exactly one selection."
                    ),
                })

    def __str__(self):
        return self.name


class ModifierOption(models.Model):
    """An individual choice within a modifier group."""

    id = models.BigAutoField(primary_key=True)

    modifier_group = models.ForeignKey(
        ModifierGroup,
        on_delete=models.CASCADE,
        related_name="options",
    )

    name = models.CharField(max_length=120)

    description = models.CharField(max_length=255, blank=True)

    price_adjustment = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    is_available = models.BooleanField(default=True, db_index=True)

    sort_order = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "Modifier option"
        verbose_name_plural = "Modifier options"
        constraints = [
            models.UniqueConstraint(
                fields=["modifier_group", "name"],
                name="unique_modifier_option_per_group",
            ),
            models.CheckConstraint(
                condition=Q(price_adjustment__gte=0),
                name="modifier_option_price_nonnegative",
            ),
        ]

    def __str__(self):
        return f"{self.modifier_group.name}: {self.name}"


class MenuItemModifierGroup(models.Model):
    """
    Connects menu items to the modifier groups customers can use.

    The same modifier group can be reused across multiple items.
    """

    id = models.BigAutoField(primary_key=True)

    menu_item = models.ForeignKey(
        MenuItem,
        on_delete=models.CASCADE,
        related_name="modifier_assignments",
    )

    modifier_group = models.ForeignKey(
        ModifierGroup,
        on_delete=models.PROTECT,
        related_name="menu_item_assignments",
    )

    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order"]
        verbose_name = "Menu item modifier group"
        verbose_name_plural = "Menu item modifier groups"
        constraints = [
            models.UniqueConstraint(
                fields=["menu_item", "modifier_group"],
                name="unique_modifier_group_per_item",
            ),
        ]

    def clean(self):
        super().clean()

        if (
            self.menu_item_id
            and self.modifier_group_id
            and self.menu_item.organization_id
            != self.modifier_group.organization_id
        ):
            raise ValidationError({
                "modifier_group": (
                    "The modifier group and menu item must "
                    "belong to the same organization."
                )
            })

    def __str__(self):
        return (
            f"{self.menu_item.name} - "
            f"{self.modifier_group.name}"
        )
