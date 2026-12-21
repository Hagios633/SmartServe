
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower, Trim

from apps.restaurants.models import Branch, Membership, Organization

from .models import (
    BranchMenuItem,
    MenuCategory,
    MenuItem,
    MenuItemModifierGroup,
    ModifierGroup,
    ModifierOption,
)


MANAGEMENT_ROLES = {
    Membership.Role.OWNER,
    Membership.Role.ADMIN,
}

BRANCH_MANAGEMENT_ROLES = {
    Membership.Role.BRANCH_MANAGER,
}

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


class MenuServiceError(Exception):
    """Raised when a menu operation cannot be completed."""


# ---------------------------------------------------------------------
# SHARED HELPERS
# ---------------------------------------------------------------------

def _money(value, field_name="price"):
    if isinstance(value, bool):
        raise ValidationError({
            field_name: "Enter a valid monetary amount."
        })

    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({
            field_name: "Enter a valid monetary amount."
        })

    if not amount.is_finite() or amount < 0:
        raise ValidationError({
            field_name: "The amount must be a non-negative number."
        })

    if amount != amount.quantize(CENT):
        raise ValidationError({
            field_name: "Amounts may have no more than two decimal places."
        })

    return amount.quantize(CENT)


def _is_drink_category(category):
    return (
        category is not None
        and category.name.strip().casefold() == "drinks & beverages"
    )


def _ensure_unique_active_item_name(organization, name, exclude_id=None):
    duplicates = MenuItem.objects.filter(
        organization=organization,
        is_active=True,
    ).alias(
        normalized_name=Lower(Trim("name")),
    ).filter(
        normalized_name=name.strip().lower(),
    )
    if exclude_id is not None:
        duplicates = duplicates.exclude(pk=exclude_id)

    if duplicates.exists():
        raise ValidationError({
            "name": (
                "An active menu item with this name already exists "
                "in this organization. Use the existing item or rename it."
            )
        })


def _require_organization_manager(user, organization):
    allowed = Membership.objects.filter(
        user=user,
        organization=organization,
        branch__isnull=True,
        is_active=True,
        role__in=MANAGEMENT_ROLES,
    ).exists()

    if not allowed:
        raise PermissionDenied(
            "Only organization owners and administrators can manage "
            "the central menu."
        )


def _get_branch_for_organization(branch_id, organization):
    try:
        return Branch.objects.get(
            pk=branch_id,
            organization=organization,
        )
    except Branch.DoesNotExist:
        raise ValidationError({
            "branch": (
                "The selected branch does not belong to this organization."
            )
        })


def _require_branch_menu_access(user, organization, branch):
    organization_manager = Membership.objects.filter(
        user=user,
        organization=organization,
        branch__isnull=True,
        is_active=True,
        role__in=MANAGEMENT_ROLES,
    ).exists()

    if organization_manager:
        return

    branch_manager = Membership.objects.filter(
        user=user,
        organization=organization,
        branch=branch,
        is_active=True,
        role__in=BRANCH_MANAGEMENT_ROLES,
    ).exists()

    if not branch_manager:
        raise PermissionDenied(
            "You do not have permission to manage this branch's menu."
        )


def _get_category(category_id, organization):
    try:
        return MenuCategory.objects.get(
            pk=category_id,
            organization=organization,
        )
    except MenuCategory.DoesNotExist:
        raise ValidationError({
            "category": (
                "The selected category does not belong to this organization."
            )
        })


def _get_menu_item(menu_item_id, organization):
    try:
        return MenuItem.objects.select_related("category").get(
            pk=menu_item_id,
            organization=organization,
        )
    except MenuItem.DoesNotExist:
        raise ValidationError({
            "menu_item": (
                "The selected menu item does not belong to this organization."
            )
        })


def _get_modifier_group(group_id, organization):
    try:
        return ModifierGroup.objects.get(
            pk=group_id,
            organization=organization,
        )
    except ModifierGroup.DoesNotExist:
        raise ValidationError({
            "modifier_group": (
                "The selected modifier group does not belong "
                "to this organization."
            )
        })


# ---------------------------------------------------------------------
# MENU CATEGORIES
# ---------------------------------------------------------------------

@transaction.atomic
def create_category(
    *,
    user,
    organization_id,
    name,
    description="",
    sort_order=0,
):
    organization = Organization.objects.get(pk=organization_id)
    _require_organization_manager(user, organization)

    name = (name or "").strip()

    if not name:
        raise ValidationError({"name": "Category name is required."})

    if len(name) > 100:
        raise ValidationError({"name": "Category name is too long."})

    try:
        sort_order = int(sort_order)
    except (TypeError, ValueError):
        raise ValidationError({
            "sort_order": "Enter a valid sort order."
        })

    if sort_order < 0:
        raise ValidationError({
            "sort_order": "Sort order cannot be negative."
        })

    try:
        return MenuCategory.objects.create(
            organization=organization,
            name=name,
            description=(description or "").strip(),
            sort_order=sort_order,
        )
    except IntegrityError:
        raise ValidationError({
            "name": "A category with this name already exists."
        })


@transaction.atomic
def update_category(
    *,
    user,
    organization_id,
    category_id,
    name=None,
    description=None,
    sort_order=None,
    is_active=None,
):
    organization = Organization.objects.get(pk=organization_id)
    _require_organization_manager(user, organization)

    category = _get_category(category_id, organization)

    if name is not None:
        name = name.strip()

        if not name:
            raise ValidationError({
                "name": "Category name is required."
            })

        category.name = name

    if description is not None:
        category.description = description.strip()

    if sort_order is not None:
        try:
            sort_order = int(sort_order)
        except (TypeError, ValueError):
            raise ValidationError({
                "sort_order": "Enter a valid sort order."
            })

        if sort_order < 0:
            raise ValidationError({
                "sort_order": "Sort order cannot be negative."
            })

        category.sort_order = sort_order

    if is_active is not None:
        category.is_active = bool(is_active)

    try:
        category.save()
    except IntegrityError:
        raise ValidationError({
            "name": "A category with this name already exists."
        })

    return category


# ---------------------------------------------------------------------
# CENTRAL MENU ITEMS
# ---------------------------------------------------------------------

@transaction.atomic
def create_menu_item(
    *,
    user,
    organization_id,
    category_id,
    name,
    price=None,
    single_price=None,
    medium_price=None,
    family_price=None,
    description="",
    sku="",
    image_url="",
    preparation_time_minutes=0,
    sort_order=0,
):
    organization = Organization.objects.get(pk=organization_id)
    _require_organization_manager(user, organization)

    category = _get_category(category_id, organization)

    name = (name or "").strip()

    if not name:
        raise ValidationError({"name": "Menu item name is required."})

    if len(name) > 150:
        raise ValidationError({"name": "Menu item name is too long."})

    _ensure_unique_active_item_name(organization, name)

    selling_price = _money(
        single_price if single_price is not None else price,
        field_name="single_price",
    )

    if _is_drink_category(category):
        # Drinks have one selling price and no package prices.
        medium = ZERO
        family = ZERO
    else:
        # Food items always have the three fixed package prices.
        medium = _money(
            medium_price if medium_price is not None else selling_price,
            field_name="medium_price",
        )
        family = _money(
            family_price if family_price is not None else selling_price,
            field_name="family_price",
        )

    try:
        preparation_time_minutes = int(preparation_time_minutes)
        sort_order = int(sort_order)
    except (TypeError, ValueError):
        raise ValidationError({
            "preparation_time_minutes": "Enter valid numeric values."
        })

    if preparation_time_minutes < 0:
        raise ValidationError({
            "preparation_time_minutes": (
                "Preparation time cannot be negative."
            )
        })

    if sort_order < 0:
        raise ValidationError({
            "sort_order": "Sort order cannot be negative."
        })

    try:
        return MenuItem.objects.create(
            organization=organization,
            category=category,
            name=name,
            description=(description or "").strip(),
            sku=(sku or "").strip(),
            price=selling_price,
            single_price=selling_price,
            medium_price=medium,
            family_price=family,
            image_url=(image_url or "").strip(),
            preparation_time_minutes=preparation_time_minutes,
            sort_order=sort_order,
        )
    except IntegrityError:
        raise ValidationError({
            "name": (
                "The menu item could not be created because its active name "
                "or SKU is already in use in this organization."
            )
        })


@transaction.atomic
def update_menu_item(
    *,
    user,
    organization_id,
    menu_item_id,
    category_id=None,
    name=None,
    price=None,
    single_price=None,
    medium_price=None,
    family_price=None,
    description=None,
    sku=None,
    image_url=None,
    preparation_time_minutes=None,
    sort_order=None,
    is_active=None,
):
    organization = Organization.objects.get(pk=organization_id)
    _require_organization_manager(user, organization)

    item = _get_menu_item(menu_item_id, organization)

    was_drink = _is_drink_category(item.category)

    if category_id is not None:
        item.category = _get_category(category_id, organization)

    is_drink = _is_drink_category(item.category)

    if name is not None:
        name = name.strip()

        if not name:
            raise ValidationError({
                "name": "Menu item name is required."
            })

        item.name = name

    if single_price is not None:
        item.single_price = _money(
            single_price,
            field_name="single_price",
        )
        item.price = item.single_price
    elif price is not None:
        item.single_price = _money(
            price,
            field_name="price",
        )
        item.price = item.single_price

    if is_drink:
        # A drink has no Medium or Family package prices.
        item.medium_price = ZERO
        item.family_price = ZERO
    else:
        # When converting a drink into food, initialise its package
        # prices from its current Single price unless supplied explicitly.
        if was_drink:
            item.medium_price = item.single_price
            item.family_price = item.single_price

        if medium_price is not None:
            item.medium_price = _money(
                medium_price,
                field_name="medium_price",
            )

        if family_price is not None:
            item.family_price = _money(
                family_price,
                field_name="family_price",
            )

    if description is not None:
        item.description = description.strip()

    if sku is not None:
        item.sku = sku.strip()

    if image_url is not None:
        item.image_url = image_url.strip()

    if preparation_time_minutes is not None:
        try:
            preparation_time_minutes = int(preparation_time_minutes)
        except (TypeError, ValueError):
            raise ValidationError({
                "preparation_time_minutes": (
                    "Enter a valid preparation time."
                )
            })

        if preparation_time_minutes < 0:
            raise ValidationError({
                "preparation_time_minutes": (
                    "Preparation time cannot be negative."
                )
            })

        item.preparation_time_minutes = preparation_time_minutes

    if sort_order is not None:
        try:
            sort_order = int(sort_order)
        except (TypeError, ValueError):
            raise ValidationError({
                "sort_order": "Enter a valid sort order."
            })

        if sort_order < 0:
            raise ValidationError({
                "sort_order": "Sort order cannot be negative."
            })

        item.sort_order = sort_order

    if is_active is not None:
        item.is_active = bool(is_active)

    if item.is_active:
        _ensure_unique_active_item_name(
            organization,
            item.name,
            exclude_id=item.pk,
        )

    try:
        item.save()
    except IntegrityError:
        raise ValidationError({
            "name": (
                "The menu item could not be saved because its active name "
                "or SKU is already in use in this organization."
            )
        })

    return item


# ---------------------------------------------------------------------
# BRANCH MENU AVAILABILITY
# ---------------------------------------------------------------------

@transaction.atomic
def set_branch_item_availability(
    *,
    user,
    organization_id,
    branch_id,
    menu_item_id,
    is_available,
):
    organization = Organization.objects.get(pk=organization_id)
    branch = _get_branch_for_organization(branch_id, organization)

    _require_branch_menu_access(user, organization, branch)

    item = _get_menu_item(menu_item_id, organization)

    if not isinstance(is_available, bool):
        raise ValidationError({
            "is_available": "Availability must be true or false."
        })

    branch_item, _ = BranchMenuItem.objects.get_or_create(
        branch=branch,
        menu_item=item,
        defaults={"is_available": is_available},
    )

    if branch_item.is_available != is_available:
        branch_item.is_available = is_available
        branch_item.save(
            update_fields=["is_available", "updated_at"]
        )

    return branch_item


# ---------------------------------------------------------------------
# BRANCH FOOD PACKAGE PRICING
# ---------------------------------------------------------------------

@transaction.atomic
def set_branch_item_package_prices(
    *,
    user,
    organization_id,
    branch_id,
    menu_item_id,
    branch_single_price=None,
    branch_medium_price=None,
    branch_family_price=None,
):
    """
    Set branch-specific overrides for food package prices.

    None means that the branch inherits the corresponding central price.
    Drinks must use set_branch_item_price instead.
    """
    organization = Organization.objects.get(pk=organization_id)
    branch = _get_branch_for_organization(branch_id, organization)

    _require_branch_menu_access(user, organization, branch)

    item = _get_menu_item(menu_item_id, organization)

    if _is_drink_category(item.category):
        raise ValidationError({
            "menu_item": (
                "Drinks use one selling price and cannot have package prices."
            )
        })

    single = (
        None
        if branch_single_price in (None, "")
        else _money(
            branch_single_price,
            "branch_single_price",
        )
    )

    medium = (
        None
        if branch_medium_price in (None, "")
        else _money(
            branch_medium_price,
            "branch_medium_price",
        )
    )

    family = (
        None
        if branch_family_price in (None, "")
        else _money(
            branch_family_price,
            "branch_family_price",
        )
    )

    branch_item, _ = BranchMenuItem.objects.get_or_create(
        branch=branch,
        menu_item=item,
    )

    branch_item.branch_single_price = single
    branch_item.branch_medium_price = medium
    branch_item.branch_family_price = family

    # Keep the legacy Single-price field synchronised.
    branch_item.branch_price = single

    branch_item.save(update_fields=[
        "branch_single_price",
        "branch_medium_price",
        "branch_family_price",
        "branch_price",
        "updated_at",
    ])

    return branch_item


# ---------------------------------------------------------------------
# BRANCH DRINK / SINGLE PRICE
# ---------------------------------------------------------------------

@transaction.atomic
def set_branch_item_price(
    *,
    user,
    organization_id,
    branch_id,
    menu_item_id,
    branch_price,
):
    """
    Set one branch-specific selling price.

    Used for drinks. Also retains compatibility with older Single-price
    callers. Existing Medium and Family overrides are preserved.
    """
    organization = Organization.objects.get(pk=organization_id)
    branch = _get_branch_for_organization(branch_id, organization)

    _require_branch_menu_access(user, organization, branch)

    item = _get_menu_item(menu_item_id, organization)

    normalized_price = (
        None
        if branch_price in (None, "")
        else _money(branch_price, "branch_price")
    )

    branch_item, _ = BranchMenuItem.objects.get_or_create(
        branch=branch,
        menu_item=item,
    )

    branch_item.branch_price = normalized_price
    branch_item.branch_single_price = normalized_price

    if _is_drink_category(item.category):
        # Drinks must never retain food package overrides.
        branch_item.branch_medium_price = None
        branch_item.branch_family_price = None

        branch_item.save(update_fields=[
            "branch_price",
            "branch_single_price",
            "branch_medium_price",
            "branch_family_price",
            "updated_at",
        ])
    else:
        branch_item.save(update_fields=[
            "branch_price",
            "branch_single_price",
            "updated_at",
        ])

    return branch_item


# ---------------------------------------------------------------------
# MODIFIER GROUPS
# ---------------------------------------------------------------------

@transaction.atomic
def create_modifier_group(
    *,
    user,
    organization_id,
    name,
    description="",
    min_selections=0,
    max_selections=1,
    pricing_type=ModifierGroup.PricingType.ADD_ON,
):
    organization = Organization.objects.get(pk=organization_id)
    _require_organization_manager(user, organization)

    name = (name or "").strip()

    if not name:
        raise ValidationError({
            "name": "Modifier group name is required."
        })

    try:
        min_selections = int(min_selections)
        max_selections = int(max_selections)
    except (TypeError, ValueError):
        raise ValidationError({
            "min_selections": "Selection limits must be whole numbers."
        })

    if min_selections < 0 or max_selections < 0:
        raise ValidationError({
            "min_selections": "Selection limits cannot be negative."
        })

    if max_selections < min_selections:
        raise ValidationError({
            "max_selections": (
                "Maximum selections cannot be less than minimum selections."
            )
        })

    if pricing_type not in ModifierGroup.PricingType.values:
        raise ValidationError({
            "pricing_type": "Invalid modifier pricing type."
        })

    if pricing_type == ModifierGroup.PricingType.FIXED_PRICE:
        if min_selections != 1 or max_selections != 1:
            raise ValidationError({
                "min_selections": (
                    "A fixed package group must require exactly one selection."
                ),
                "max_selections": (
                    "A fixed package group must allow exactly one selection."
                ),
            })

    try:
        group = ModifierGroup(
            organization=organization,
            name=name,
            description=(description or "").strip(),
            min_selections=min_selections,
            max_selections=max_selections,
            pricing_type=pricing_type,
        )
        group.full_clean()
        group.save()
        return group
    except IntegrityError:
        raise ValidationError({
            "name": "A modifier group with this name already exists."
        })


@transaction.atomic
def add_modifier_option(
    *,
    user,
    organization_id,
    modifier_group_id,
    name,
    price_adjustment=0,
    description="",
    sort_order=0,
):
    organization = Organization.objects.get(pk=organization_id)
    _require_organization_manager(user, organization)

    group = _get_modifier_group(modifier_group_id, organization)

    name = (name or "").strip()

    if not name:
        raise ValidationError({
            "name": "Modifier option name is required."
        })

    price_adjustment = _money(
        price_adjustment,
        field_name="price_adjustment",
    )

    try:
        sort_order = int(sort_order)
    except (TypeError, ValueError):
        raise ValidationError({
            "sort_order": "Enter a valid sort order."
        })

    if sort_order < 0:
        raise ValidationError({
            "sort_order": "Sort order cannot be negative."
        })

    try:
        return ModifierOption.objects.create(
            modifier_group=group,
            name=name,
            description=(description or "").strip(),
            price_adjustment=price_adjustment,
            sort_order=sort_order,
        )
    except IntegrityError:
        raise ValidationError({
            "name": "This option already exists in the modifier group."
        })


@transaction.atomic
def attach_modifier_group(
    *,
    user,
    organization_id,
    menu_item_id,
    modifier_group_id,
    sort_order=0,
):
    organization = Organization.objects.get(pk=organization_id)
    _require_organization_manager(user, organization)

    item = _get_menu_item(menu_item_id, organization)
    group = _get_modifier_group(modifier_group_id, organization)

    if group.pricing_type == ModifierGroup.PricingType.FIXED_PRICE:
        another_fixed_group_exists = (
            item.modifier_assignments
            .filter(
                modifier_group__pricing_type=(
                    ModifierGroup.PricingType.FIXED_PRICE
                ),
            )
            .exclude(modifier_group=group)
            .exists()
        )

        if another_fixed_group_exists:
            raise ValidationError({
                "modifier_group": (
                    "This menu item already has a fixed-price package group. "
                    "Remove the existing package group before assigning "
                    "another one."
                )
            })

    try:
        sort_order = int(sort_order)
    except (TypeError, ValueError):
        raise ValidationError({
            "sort_order": "Enter a valid sort order."
        })

    if sort_order < 0:
        raise ValidationError({
            "sort_order": "Sort order cannot be negative."
        })

    try:
        link, created = MenuItemModifierGroup.objects.get_or_create(
            menu_item=item,
            modifier_group=group,
            defaults={"sort_order": sort_order},
        )
    except IntegrityError:
        raise ValidationError(
            "The modifier group could not be attached to this menu item."
        )

    if not created and link.sort_order != sort_order:
        link.sort_order = sort_order
        link.save(update_fields=["sort_order"])

    return link
