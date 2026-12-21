
from django.contrib import messages
import csv
import io
from decimal import Decimal, InvalidOperation
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.restaurants.models import Branch, Membership, Organization

from . import services
from .forms import (
    BranchMenuAvailabilityForm,
    BranchMenuPriceForm,
    MenuCategoryForm,
    MenuItemForm,
    ModifierGroupAssignmentForm,
    ModifierGroupForm,
    ModifierOptionForm,
)
from .image_uploads import save_menu_image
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


# ---------------------------------------------------------------------
# ACCESS CONTROL
# ---------------------------------------------------------------------

def _get_menu_access(user, organization_id):
    organization = get_object_or_404(
        Organization,
        pk=organization_id,
    )

    has_access = Membership.objects.filter(
        user=user,
        organization=organization,
        branch__isnull=True,
        is_active=True,
        role__in=MANAGEMENT_ROLES,
    ).exists()

    if not has_access:
        raise PermissionDenied(
            "Only organization owners and administrators "
            "can manage the central menu."
        )

    return organization


def _get_branch_menu_access(user, organization_id, branch_id):
    organization = get_object_or_404(
        Organization,
        pk=organization_id,
    )

    branch = get_object_or_404(
        Branch,
        pk=branch_id,
        organization=organization,
        is_active=True,
    )

    organization_manager = Membership.objects.filter(
        user=user,
        organization=organization,
        branch__isnull=True,
        is_active=True,
        role__in=MANAGEMENT_ROLES,
    ).exists()

    branch_manager = Membership.objects.filter(
        user=user,
        organization=organization,
        branch=branch,
        is_active=True,
        role=Membership.Role.BRANCH_MANAGER,
    ).exists()

    if not organization_manager and not branch_manager:
        raise PermissionDenied(
            "You do not have permission to manage this branch menu."
        )

    return organization, branch


# ---------------------------------------------------------------------
# ERROR HANDLING
# ---------------------------------------------------------------------

def _handle_validation_error(request, error):
    if hasattr(error, "message_dict"):
        for field_errors in error.message_dict.values():
            for message in field_errors:
                messages.error(request, message)

    elif hasattr(error, "messages"):
        for message in error.messages:
            messages.error(request, message)

    else:
        messages.error(request, str(error))


# ---------------------------------------------------------------------
# MENU DASHBOARD
# ---------------------------------------------------------------------

@login_required
def menu_dashboard(request, organization_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    categories = MenuCategory.objects.filter(
        organization=organization,
    ).annotate(
        item_count=Count("items"),
    ).order_by(
        "sort_order",
        "name",
    )

    items = MenuItem.objects.filter(
        organization=organization,
    ).select_related(
        "category",
    ).order_by(
        "category__sort_order",
        "sort_order",
        "name",
    )

    context = {
        "organization": organization,
        "categories": categories,
        "items": items,
        "category_count": categories.count(),
        "item_count": items.count(),
        "active_item_count": items.filter(
            is_active=True,
        ).count(),
        "modifier_group_count": ModifierGroup.objects.filter(
            organization=organization,
        ).count(),
    }

    return render(request, "menu/dashboard.html", context)


# ---------------------------------------------------------------------
# MENU CATEGORIES
# ---------------------------------------------------------------------

@login_required
def category_list(request, organization_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    categories = MenuCategory.objects.filter(
        organization=organization,
    ).annotate(
        item_count=Count("items"),
    ).order_by(
        "sort_order",
        "name",
    )

    return render(
        request,
        "menu/category_list.html",
        {
            "organization": organization,
            "categories": categories,
        },
    )


@login_required
def category_create(request, organization_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    if request.method == "POST":
        form = MenuCategoryForm(request.POST)

        if form.is_valid():
            data = form.cleaned_data

            try:
                services.create_category(
                    user=request.user,
                    organization_id=organization.pk,
                    name=data["name"],
                    description=data["description"],
                    sort_order=data["sort_order"],
                )
            except ValidationError as error:
                _handle_validation_error(request, error)
            else:
                messages.success(
                    request,
                    "Menu category created successfully.",
                )
                return redirect(
                    "menu:category_list",
                    organization_id=organization.pk,
                )
    else:
        form = MenuCategoryForm()

    return render(
        request,
        "menu/category_form.html",
        {
            "organization": organization,
            "form": form,
            "page_title": "Create category",
        },
    )


@login_required
def category_edit(request, organization_id, category_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    category = get_object_or_404(
        MenuCategory,
        pk=category_id,
        organization=organization,
    )

    if request.method == "POST":
        form = MenuCategoryForm(
            request.POST,
            instance=category,
        )

        if form.is_valid():
            data = form.cleaned_data

            try:
                services.update_category(
                    user=request.user,
                    organization_id=organization.pk,
                    category_id=category.pk,
                    name=data["name"],
                    description=data["description"],
                    sort_order=data["sort_order"],
                    is_active=data["is_active"],
                )
            except ValidationError as error:
                _handle_validation_error(request, error)
            else:
                messages.success(
                    request,
                    "Menu category updated successfully.",
                )
                return redirect(
                    "menu:category_list",
                    organization_id=organization.pk,
                )
    else:
        form = MenuCategoryForm(instance=category)

    return render(
        request,
        "menu/category_form.html",
        {
            "organization": organization,
            "category": category,
            "form": form,
            "page_title": "Edit category",
        },
    )


@login_required
@require_POST
def category_toggle(request, organization_id, category_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    category = get_object_or_404(
        MenuCategory,
        pk=category_id,
        organization=organization,
    )

    new_status = not category.is_active

    try:
        services.update_category(
            user=request.user,
            organization_id=organization.pk,
            category_id=category.pk,
            is_active=new_status,
        )
    except ValidationError as error:
        _handle_validation_error(request, error)
    else:
        state = "activated" if new_status else "deactivated"
        messages.success(
            request,
            f"Category {state} successfully.",
        )

    return redirect(
        "menu:category_list",
        organization_id=organization.pk,
    )


# ---------------------------------------------------------------------
# MENU ITEMS
# ---------------------------------------------------------------------

@login_required
def item_list(request, organization_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    items = MenuItem.objects.filter(
        organization=organization,
    ).select_related(
        "category",
    ).order_by(
        "category__sort_order",
        "sort_order",
        "name",
    )

    return render(
        request,
        "menu/item_list.html",
        {
            "organization": organization,
            "items": items,
        },
    )


@login_required
def item_import(request, organization_id):
    """Import menu items from CSV without changing existing records."""
    organization = _get_menu_access(request.user, organization_id)
    if request.method != "POST":
        return render(request, "menu/item_import.html", {"organization": organization})
    uploaded = request.FILES.get("csv_file")
    if not uploaded:
        messages.error(request, "Choose a CSV file to import.")
        return redirect("menu:item_import", organization_id=organization.pk)
    if uploaded.size > 2 * 1024 * 1024:
        messages.error(request, "CSV file cannot exceed 2 MB.")
        return redirect("menu:item_import", organization_id=organization.pk)
    try:
        reader = csv.DictReader(io.StringIO(uploaded.read().decode("utf-8-sig")))
        required = {"category", "name", "single_price"}
        headers = {str(h or "").strip().lower() for h in (reader.fieldnames or [])}
        if not required.issubset(headers):
            raise ValueError("CSV must include category, name and single_price columns.")
        categories = {c.name.strip().casefold(): c for c in MenuCategory.objects.filter(organization=organization, is_active=True)}
        rows = list(reader)
        if not rows or len(rows) > 500:
            raise ValueError("CSV must contain between 1 and 500 menu rows.")
        normalized, errors, seen = [], [], set()
        existing = {n.strip().casefold() for n in MenuItem.objects.filter(organization=organization, is_active=True).values_list("name", flat=True)}
        for line, raw in enumerate(rows, start=2):
            row = {str(k or "").strip().lower(): (v or "").strip() for k, v in raw.items() if k is not None}
            name, category_name = row.get("name", ""), row.get("category", "")
            category = categories.get(category_name.casefold())
            if not category:
                errors.append(f"Row {line}: unknown or inactive category '{category_name}'.")
                continue
            if not name:
                errors.append(f"Row {line}: item name is required.")
                continue
            if name.casefold() in seen or name.casefold() in existing:
                errors.append(f"Row {line}: '{name}' already exists in this restaurant or CSV.")
                continue
            try:
                single = Decimal(row.get("single_price", ""))
                medium = Decimal(row["medium_price"]) if row.get("medium_price") else single
                family = Decimal(row["family_price"]) if row.get("family_price") else single
                prep, order = int(row.get("preparation_time_minutes") or 0), int(row.get("sort_order") or 0)
                if min(single, medium, family) < 0 or prep < 0 or order < 0:
                    raise ValueError
            except (InvalidOperation, ValueError, TypeError):
                errors.append(f"Row {line}: enter valid non-negative prices and whole-number preparation/sort values.")
                continue
            seen.add(name.casefold())
            normalized.append((category, name, row, single, medium, family, prep, order))
        if errors:
            raise ValueError("No items were imported. " + " ".join(errors[:20]))
        with transaction.atomic():
            for category, name, row, single, medium, family, prep, order in normalized:
                drink = category.name.strip().casefold() == "drinks & beverages"
                services.create_menu_item(
                    user=request.user, organization_id=organization.pk, category_id=category.pk,
                    name=name, single_price=single, medium_price=None if drink else medium,
                    family_price=None if drink else family, description=row.get("description", ""),
                    sku=row.get("sku", ""), image_url=row.get("image_url", ""),
                    preparation_time_minutes=prep, sort_order=order,
                )
    except (UnicodeDecodeError, csv.Error, ValueError, ValidationError) as error:
        messages.error(request, str(error))
    else:
        messages.success(request, f"Imported {len(normalized)} menu items successfully.")
    return redirect("menu:item_list", organization_id=organization.pk)


@login_required
def item_create(request, organization_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    if request.method == "POST":
        form = MenuItemForm(
            request.POST,
            request.FILES,
            organization=organization,
        )

        if form.is_valid():
            data = form.cleaned_data
            image_url = data["image_url"]

            if data.get("image_upload"):
                try:
                    image_url = save_menu_image(
                        request,
                        data["image_upload"],
                    )
                except (ValidationError, OSError, ValueError) as error:
                    form.add_error("image_upload", error)
                    return render(
                        request,
                        "menu/item_form.html",
                        {
                            "organization": organization,
                            "form": form,
                            "page_title": "Add menu item",
                        },
                    )

            is_drink = (
                data["category"].name.strip().casefold()
                == "drinks & beverages"
            )

            try:
                services.create_menu_item(
                    user=request.user,
                    organization_id=organization.pk,
                    category_id=data["category"].pk,
                    name=data["name"],
                    single_price=data["single_price"],
                    medium_price=(
                        None
                        if is_drink
                        else data.get(
                            "medium_price",
                            data["single_price"],
                        )
                    ),
                    family_price=(
                        None
                        if is_drink
                        else data.get(
                            "family_price",
                            data["single_price"],
                        )
                    ),
                    description=data["description"],
                    sku=data["sku"],
                    image_url=image_url,
                    preparation_time_minutes=data[
                        "preparation_time_minutes"
                    ],
                    sort_order=data["sort_order"],
                )
            except ValidationError as error:
                _handle_validation_error(request, error)
            else:
                messages.success(
                    request,
                    "Menu item created successfully.",
                )
                return redirect(
                    "menu:item_list",
                    organization_id=organization.pk,
                )
    else:
        form = MenuItemForm(organization=organization)

    return render(
        request,
        "menu/item_form.html",
        {
            "organization": organization,
            "form": form,
            "page_title": "Add menu item",
        },
    )


@login_required
def item_edit(request, organization_id, item_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    item = get_object_or_404(
        MenuItem.objects.select_related("category"),
        pk=item_id,
        organization=organization,
    )

    if request.method == "POST":
        form = MenuItemForm(
            request.POST,
            request.FILES,
            instance=item,
            organization=organization,
        )

        if form.is_valid():
            data = form.cleaned_data
            image_url = data["image_url"]

            if data.get("image_upload"):
                try:
                    image_url = save_menu_image(
                        request,
                        data["image_upload"],
                    )
                except (ValidationError, OSError, ValueError) as error:
                    form.add_error("image_upload", error)
                    return render(
                        request,
                        "menu/item_form.html",
                        {
                            "organization": organization,
                            "item": item,
                            "form": form,
                            "page_title": "Edit menu item",
                        },
                    )

            is_drink = (
                data["category"].name.strip().casefold()
                == "drinks & beverages"
            )

            try:
                services.update_menu_item(
                    user=request.user,
                    organization_id=organization.pk,
                    menu_item_id=item.pk,
                    category_id=data["category"].pk,
                    name=data["name"],
                    single_price=data["single_price"],
                    medium_price=(
                        None
                        if is_drink
                        else data.get(
                            "medium_price",
                            data["single_price"],
                        )
                    ),
                    family_price=(
                        None
                        if is_drink
                        else data.get(
                            "family_price",
                            data["single_price"],
                        )
                    ),
                    description=data["description"],
                    sku=data["sku"],
                    image_url=image_url,
                    preparation_time_minutes=data[
                        "preparation_time_minutes"
                    ],
                    sort_order=data["sort_order"],
                    is_active=data["is_active"],
                )
            except ValidationError as error:
                _handle_validation_error(request, error)
            else:
                messages.success(
                    request,
                    "Menu item updated successfully.",
                )
                return redirect(
                    "menu:item_list",
                    organization_id=organization.pk,
                )
    else:
        form = MenuItemForm(
            instance=item,
            organization=organization,
        )

    return render(
        request,
        "menu/item_form.html",
        {
            "organization": organization,
            "item": item,
            "form": form,
            "page_title": "Edit menu item",
        },
    )


@login_required
@require_POST
def item_toggle(request, organization_id, item_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    item = get_object_or_404(
        MenuItem,
        pk=item_id,
        organization=organization,
    )

    new_status = not item.is_active

    try:
        services.update_menu_item(
            user=request.user,
            organization_id=organization.pk,
            menu_item_id=item.pk,
            is_active=new_status,
        )
    except ValidationError as error:
        _handle_validation_error(request, error)
    else:
        state = "activated" if new_status else "deactivated"
        messages.success(
            request,
            f"Menu item {state} successfully.",
        )

    return redirect(
        "menu:item_list",
        organization_id=organization.pk,
    )


# ---------------------------------------------------------------------
# MODIFIER GROUPS
# ---------------------------------------------------------------------

@login_required
def modifier_list(request, organization_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    groups = ModifierGroup.objects.filter(
        organization=organization,
    ).prefetch_related(
        "options",
    ).order_by(
        "name",
    )

    return render(
        request,
        "menu/modifier_list.html",
        {
            "organization": organization,
            "groups": groups,
        },
    )


@login_required
def modifier_create(request, organization_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    if request.method == "POST":
        form = ModifierGroupForm(request.POST)

        if form.is_valid():
            data = form.cleaned_data

            try:
                group = services.create_modifier_group(
                    user=request.user,
                    organization_id=organization.pk,
                    name=data["name"],
                    description=data["description"],
                    min_selections=data["min_selections"],
                    max_selections=data["max_selections"],
                    pricing_type=data["pricing_type"],
                )

                if not data["is_active"]:
                    group.is_active = False
                    group.save(
                        update_fields=["is_active", "updated_at"],
                    )
            except ValidationError as error:
                _handle_validation_error(request, error)
            else:
                messages.success(
                    request,
                    "Modifier group created successfully.",
                )
                return redirect(
                    "menu:modifier_list",
                    organization_id=organization.pk,
                )
    else:
        form = ModifierGroupForm()

    return render(
        request,
        "menu/modifier_form.html",
        {
            "organization": organization,
            "form": form,
            "page_title": "Create modifier group",
        },
    )


@login_required
def modifier_edit(request, organization_id, group_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    group = get_object_or_404(
        ModifierGroup,
        pk=group_id,
        organization=organization,
    )

    if request.method == "POST":
        form = ModifierGroupForm(
            request.POST,
            instance=group,
        )

        if form.is_valid():
            updated_group = form.save(commit=False)
            updated_group.organization = organization

            try:
                updated_group.save()
            except ValidationError as error:
                _handle_validation_error(request, error)
            else:
                messages.success(
                    request,
                    "Modifier group updated successfully.",
                )
                return redirect(
                    "menu:modifier_list",
                    organization_id=organization.pk,
                )
    else:
        form = ModifierGroupForm(instance=group)

    return render(
        request,
        "menu/modifier_form.html",
        {
            "organization": organization,
            "group": group,
            "form": form,
            "page_title": "Edit modifier group",
        },
    )


# ---------------------------------------------------------------------
# MODIFIER ASSIGNMENTS AND OPTIONS
# ---------------------------------------------------------------------

@login_required
def modifier_assign_items(request, organization_id, group_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    group = get_object_or_404(
        ModifierGroup,
        pk=group_id,
        organization=organization,
    )

    form = ModifierGroupAssignmentForm(
        request.POST or None,
        organization=organization,
        group=group,
    )

    if request.method == "POST" and form.is_valid():
        selected_items = list(form.cleaned_data["menu_items"])
        selected_ids = {item.pk for item in selected_items}

        try:
            with transaction.atomic():
                MenuItemModifierGroup.objects.filter(
                    modifier_group=group,
                ).exclude(
                    menu_item_id__in=selected_ids,
                ).delete()

                for item in selected_items:
                    services.attach_modifier_group(
                        user=request.user,
                        organization_id=organization.pk,
                        menu_item_id=item.pk,
                        modifier_group_id=group.pk,
                    )
        except ValidationError as error:
            _handle_validation_error(request, error)
        else:
            messages.success(
                request,
                "Modifier group assignments updated successfully.",
            )
            return redirect(
                "menu:modifier_list",
                organization_id=organization.pk,
            )

    return render(
        request,
        "menu/modifier_assign_form.html",
        {
            "organization": organization,
            "group": group,
            "form": form,
            "page_title": "Assign modifier group",
        },
    )


@login_required
def modifier_option_create(request, organization_id, group_id):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    group = get_object_or_404(
        ModifierGroup,
        pk=group_id,
        organization=organization,
    )

    if request.method == "POST":
        form = ModifierOptionForm(
            request.POST,
            modifier_group=group,
        )

        if form.is_valid():
            data = form.cleaned_data

            try:
                services.add_modifier_option(
                    user=request.user,
                    organization_id=organization.pk,
                    modifier_group_id=group.pk,
                    name=data["name"],
                    price_adjustment=data["price_adjustment"],
                    description=data["description"],
                    sort_order=data["sort_order"],
                )
            except ValidationError as error:
                _handle_validation_error(request, error)
            else:
                messages.success(
                    request,
                    "Modifier option created successfully.",
                )
                return redirect(
                    "menu:modifier_list",
                    organization_id=organization.pk,
                )
    else:
        form = ModifierOptionForm(modifier_group=group)

    return render(
        request,
        "menu/modifier_option_form.html",
        {
            "organization": organization,
            "group": group,
            "form": form,
            "page_title": "Add modifier option",
        },
    )


@login_required
@require_POST
def modifier_option_toggle(
    request,
    organization_id,
    group_id,
    option_id,
):
    organization = _get_menu_access(
        request.user,
        organization_id,
    )

    group = get_object_or_404(
        ModifierGroup,
        pk=group_id,
        organization=organization,
    )

    option = get_object_or_404(
        ModifierOption,
        pk=option_id,
        modifier_group=group,
    )

    option.is_available = not option.is_available
    option.save(
        update_fields=["is_available", "updated_at"],
    )

    messages.success(
        request,
        "Modifier option availability updated.",
    )

    return redirect(
        "menu:modifier_list",
        organization_id=organization.pk,
    )


# ---------------------------------------------------------------------
# BRANCH-SPECIFIC MENUS
# ---------------------------------------------------------------------

@login_required
def branch_menu_list(request, organization_id):
    organization = get_object_or_404(
        Organization,
        pk=organization_id,
    )

    organization_manager = Membership.objects.filter(
        user=request.user,
        organization=organization,
        branch__isnull=True,
        is_active=True,
        role__in=MANAGEMENT_ROLES,
    ).exists()

    branches = Branch.objects.filter(
        organization=organization,
        is_active=True,
    ).order_by("name")

    if not organization_manager:
        assigned_branch_ids = Membership.objects.filter(
            user=request.user,
            organization=organization,
            is_active=True,
            role=Membership.Role.BRANCH_MANAGER,
            branch__isnull=False,
        ).values_list(
            "branch_id",
            flat=True,
        )

        branches = branches.filter(pk__in=assigned_branch_ids)

        if not branches.exists():
            raise PermissionDenied(
                "You do not have permission to manage branch menus."
            )

    return render(
        request,
        "menu/branch_menu_list.html",
        {
            "organization": organization,
            "branches": branches,
        },
    )


@login_required
def branch_menu_detail(request, organization_id, branch_id):
    organization, branch = _get_branch_menu_access(
        request.user,
        organization_id,
        branch_id,
    )

    menu_items = MenuItem.objects.filter(
        organization=organization,
    ).select_related(
        "category",
    ).order_by(
        "category__sort_order",
        "sort_order",
        "name",
    )

    branch_records = {
        record.menu_item_id: record
        for record in BranchMenuItem.objects.filter(
            branch=branch,
            menu_item__organization=organization,
        ).select_related("menu_item")
    }

    rows = []

    for item in menu_items:
        branch_record = branch_records.get(item.pk)

        is_drink = (
            item.category.name.strip().casefold()
            == "drinks & beverages"
        )

        if is_drink:
            single_price = (
                branch_record.effective_price
                if branch_record is not None
                else item.price
            )
            medium_price = None
            family_price = None
        else:
            single_price = (
                branch_record.effective_package_price("SINGLE")
                if branch_record is not None
                else item.single_price
            )
            medium_price = (
                branch_record.effective_package_price("MEDIUM")
                if branch_record is not None
                else item.medium_price
            )
            family_price = (
                branch_record.effective_package_price("FAMILY")
                if branch_record is not None
                else item.family_price
            )

        is_available = (
            branch_record.is_available
            if branch_record is not None
            else True
        )

        rows.append({
            "item": item,
            "branch_record": branch_record,
            "is_drink": is_drink,
            "single_price": single_price,
            "medium_price": medium_price,
            "family_price": family_price,
            "branch_single_override_value": (
                (
                    branch_record.branch_single_price
                    if branch_record.branch_single_price is not None
                    else branch_record.branch_price
                )
                if branch_record is not None
                else None
            ),
            "branch_medium_override_value": (
                branch_record.branch_medium_price
                if branch_record is not None
                else None
            ),
            "branch_family_override_value": (
                branch_record.branch_family_price
                if branch_record is not None
                else None
            ),
            "is_available": is_available and item.is_active,
            "has_single_override": (
                branch_record is not None
                and (
                    branch_record.branch_single_price is not None
                    or branch_record.branch_price is not None
                )
            ),
            "has_medium_override": (
                branch_record is not None
                and branch_record.branch_medium_price is not None
            ),
            "has_family_override": (
                branch_record is not None
                and branch_record.branch_family_price is not None
            ),
        })

    return render(
        request,
        "menu/branch_menu_detail.html",
        {
            "organization": organization,
            "branch": branch,
            "rows": rows,
        },
    )


@login_required
@require_POST
def branch_menu_availability(
    request,
    organization_id,
    branch_id,
    item_id,
):
    organization, branch = _get_branch_menu_access(
        request.user,
        organization_id,
        branch_id,
    )

    item = get_object_or_404(
        MenuItem,
        pk=item_id,
        organization=organization,
    )

    form = BranchMenuAvailabilityForm(request.POST)

    if not form.is_valid():
        for field_errors in form.errors.values():
            for error in field_errors:
                messages.error(request, error)

        return redirect(
            "menu:branch_menu_detail",
            organization_id=organization.pk,
            branch_id=branch.pk,
        )

    try:
        services.set_branch_item_availability(
            user=request.user,
            organization_id=organization.pk,
            branch_id=branch.pk,
            menu_item_id=item.pk,
            is_available=form.cleaned_data["is_available"],
        )
    except ValidationError as error:
        _handle_validation_error(request, error)
    else:
        state = (
            "available"
            if form.cleaned_data["is_available"]
            else "unavailable"
        )
        messages.success(
            request,
            f"{item.name} is now {state} at {branch.name}.",
        )

    return redirect(
        "menu:branch_menu_detail",
        organization_id=organization.pk,
        branch_id=branch.pk,
    )


@login_required
@require_POST
def branch_menu_price(
    request,
    organization_id,
    branch_id,
    item_id,
):
    organization, branch = _get_branch_menu_access(
        request.user,
        organization_id,
        branch_id,
    )

    item = get_object_or_404(
        MenuItem.objects.select_related("category"),
        pk=item_id,
        organization=organization,
    )

    form = BranchMenuPriceForm(request.POST)

    if not form.is_valid():
        for field_errors in form.errors.values():
            for error in field_errors:
                messages.error(request, error)

        return redirect(
            "menu:branch_menu_detail",
            organization_id=organization.pk,
            branch_id=branch.pk,
        )

    is_drink = (
        item.category.name.strip().casefold()
        == "drinks & beverages"
    )

    try:
        if is_drink:
            services.set_branch_item_price(
                user=request.user,
                organization_id=organization.pk,
                branch_id=branch.pk,
                menu_item_id=item.pk,
                branch_price=form.cleaned_data[
                    "branch_single_price"
                ],
            )
        else:
            services.set_branch_item_package_prices(
                user=request.user,
                organization_id=organization.pk,
                branch_id=branch.pk,
                menu_item_id=item.pk,
                branch_single_price=form.cleaned_data[
                    "branch_single_price"
                ],
                branch_medium_price=form.cleaned_data[
                    "branch_medium_price"
                ],
                branch_family_price=form.cleaned_data[
                    "branch_family_price"
                ],
            )

    except ValidationError as error:
        _handle_validation_error(request, error)
    else:
        if is_drink:
            messages.success(
                request,
                f"{item.name} selling price updated successfully "
                f"for {branch.name}.",
            )
        else:
            messages.success(
                request,
                f"{item.name} package prices updated successfully "
                f"for {branch.name}.",
            )

    return redirect(
        "menu:branch_menu_detail",
        organization_id=organization.pk,
        branch_id=branch.pk,
    )
