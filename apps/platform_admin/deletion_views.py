
from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from apps.restaurants.models import Organization, Branch, Membership
from apps.orders.models import (
    Order,
    Payment as OrderPayment,
)
from apps.menu.models import (
    BranchMenuItem,
    MenuCategory,
    MenuItem,
    MenuItemModifierGroup,
    ModifierGroup,
)
from apps.whatsapp.models import (
    WhatsAppIntegration,
    WhatsAppMessage,
    WhatsAppOutboundMessage,
    WhatsAppConversation,
)

from .models import (
    OrganizationDeletionLog,
    OrganizationStatusHistory,
    OrganizationSubscription,
    SubscriptionChangeHistory,
    SubscriptionPayment,
    SubscriptionPurchaseIntent,
)
from .views import platform_owner_required


# Naams Kitchen is the permanent destination organization.
TARGET_ORGANIZATION_ID = 1

TARGET_ORGANIZATION_NAMES = {
    "naams kitchen annex",
    "naams kitchen",
}

# Only these three organizations may be permanently deleted.
# These values match the actual database records.
RESET_ORGANIZATIONS = {
    2: {
        "name": "the berries restaurant",
        "business_name": "the berries",
    },
    3: {
        "name": "mbas kitchen",
        "business_name": "mbas kitchen",
    },
    4: {
        "name": "kais restaurant",
        "business_name": "kais",
    },
}


def normalize_name(value):
    return " ".join(str(value or "").casefold().split())


def is_approved_reset_organization(organization):
    expected = RESET_ORGANIZATIONS.get(organization.pk)

    if not expected:
        return False

    return (
        normalize_name(organization.name) == expected["name"]
        and normalize_name(organization.business_name)
        == expected["business_name"]
    )


def get_target_organization():
    target = Organization.objects.select_for_update().filter(
        pk=TARGET_ORGANIZATION_ID
    ).first()

    if not target:
        raise ValueError(
            "Naams Kitchen destination organization ID 1 was not found."
        )

    if normalize_name(target.name) not in TARGET_ORGANIZATION_NAMES:
        raise ValueError(
            "Organization ID 1 is not the approved Naams Kitchen destination."
        )

    if normalize_name(target.business_name) not in {
        "naams kitchen annex",
        "naams kitchen",
    }:
        raise ValueError(
            "The destination organization business name does not match."
        )

    return target


def unique_branch_name(name, organization, branch_id):
    base = (name or "Branch").strip()
    candidate = base

    if not Branch.objects.filter(
        organization=organization,
        name=candidate,
    ).exclude(pk=branch_id).exists():
        return candidate

    candidate = f"{base} (Imported {branch_id})"

    counter = 1
    while Branch.objects.filter(
        organization=organization,
        name=candidate,
    ).exclude(pk=branch_id).exists():
        counter += 1
        candidate = f"{base} (Imported {branch_id}-{counter})"

    return candidate[:200]


def unique_branch_code(code, organization, branch_id):
    base = (code or "").strip()

    if not base:
        return ""

    if not Branch.objects.filter(
        organization=organization,
        branch_code=base,
    ).exclude(pk=branch_id).exists():
        return base

    candidate = f"{base}-{branch_id}"

    counter = 1
    while Branch.objects.filter(
        organization=organization,
        branch_code=candidate,
    ).exclude(pk=branch_id).exists():
        counter += 1
        candidate = f"{base}-{branch_id}-{counter}"

    return candidate[:30]


def unique_category_name(name, organization, category_id):
    base = (name or "Imported Category").strip()

    if not MenuCategory.objects.filter(
        organization=organization,
        name=base,
    ).exclude(pk=category_id).exists():
        return base

    candidate = f"{base} (Imported {category_id})"

    counter = 1
    while MenuCategory.objects.filter(
        organization=organization,
        name=candidate,
    ).exclude(pk=category_id).exists():
        counter += 1
        candidate = f"{base} (Imported {category_id}-{counter})"

    return candidate[:120]


def unique_modifier_group_name(name, organization, group_id):
    base = (name or "Imported Modifier").strip()

    if not ModifierGroup.objects.filter(
        organization=organization,
        name=base,
    ).exclude(pk=group_id).exists():
        return base

    candidate = f"{base} (Imported {group_id})"

    counter = 1
    while ModifierGroup.objects.filter(
        organization=organization,
        name=candidate,
    ).exclude(pk=group_id).exists():
        counter += 1
        candidate = f"{base} (Imported {group_id}-{counter})"

    return candidate[:120]


def unique_menu_sku(sku, organization, item_id):
    base = (sku or "").strip()

    if not base:
        return ""

    if not MenuItem.objects.filter(
        organization=organization,
        sku=base,
    ).exclude(pk=item_id).exists():
        return base

    suffix = f"-IMP{item_id}"
    candidate = f"{base[:60 - len(suffix)]}{suffix}"

    counter = 1
    while MenuItem.objects.filter(
        organization=organization,
        sku=candidate,
    ).exclude(pk=item_id).exists():
        counter += 1
        suffix = f"-IMP{item_id}-{counter}"
        candidate = f"{base[:60 - len(suffix)]}{suffix}"

    return candidate[:60]


def transfer_branches(source, target):
    branches = list(
        Branch.objects.filter(
            organization=source
        ).order_by("pk")
    )

    for branch in branches:
        branch.name = unique_branch_name(
            branch.name,
            target,
            branch.pk,
        )

        branch.branch_code = unique_branch_code(
            branch.branch_code,
            target,
            branch.pk,
        )

        # Keep the original branch primary key and QR token.
        branch.organization = target

        branch.save(
            update_fields=[
                "organization",
                "name",
                "branch_code",
                "updated_at",
            ]
        )

    return len(branches)


def transfer_menu_categories(source, target):
    categories = list(
        MenuCategory.objects.filter(
            organization=source
        ).order_by("pk")
    )

    for category in categories:
        category.name = unique_category_name(
            category.name,
            target,
            category.pk,
        )

        category.organization = target

        category.save(
            update_fields=[
                "organization",
                "name",
                "updated_at",
            ]
        )

    return len(categories)


def transfer_modifier_groups(source, target):
    groups = list(
        ModifierGroup.objects.filter(
            organization=source
        ).order_by("pk")
    )

    for group in groups:
        group.name = unique_modifier_group_name(
            group.name,
            target,
            group.pk,
        )

        group.organization = target

        group.save(
            update_fields=[
                "organization",
                "name",
                "updated_at",
            ]
        )

    return len(groups)


def transfer_menu_items(source, target):
    items = list(
        MenuItem.objects.filter(
            organization=source
        ).order_by("pk")
    )

    for item in items:
        item.sku = unique_menu_sku(
            item.sku,
            target,
            item.pk,
        )

        item.organization = target

        item.save(
            update_fields=[
                "organization",
                "sku",
                "updated_at",
            ]
        )

    return len(items)


def transfer_memberships(source, target):
    memberships = list(
        Membership.objects.filter(
            organization=source
        ).order_by("pk")
    )

    transferred = 0
    merged = 0

    for membership in memberships:
        if membership.branch_id is None:
            existing = Membership.objects.filter(
                organization=target,
                user_id=membership.user_id,
                branch__isnull=True,
            ).first()

            if existing:
                membership.delete()
                merged += 1
                continue

        membership.organization = target
        membership.save(update_fields=["organization"])
        transferred += 1

    return {
        "transferred": transferred,
        "merged": merged,
    }


def delete_organization_orders(organization):
    order_ids = list(
        Order.objects.filter(
            organization=organization
        ).values_list("pk", flat=True)
    )

    if order_ids:
        OrderPayment.objects.filter(
            order_id__in=order_ids
        ).delete()

        Order.objects.filter(
            pk__in=order_ids
        ).delete()

    return len(order_ids)


def delete_organization_whatsapp(organization):
    integration_ids = list(
        WhatsAppIntegration.objects.filter(
            organization=organization
        ).values_list("pk", flat=True)
    )

    if not integration_ids:
        return 0

    WhatsAppOutboundMessage.objects.filter(
        integration_id__in=integration_ids
    ).delete()

    WhatsAppMessage.objects.filter(
        integration_id__in=integration_ids
    ).delete()

    WhatsAppConversation.objects.filter(
        integration_id__in=integration_ids
    ).delete()

    WhatsAppIntegration.objects.filter(
        pk__in=integration_ids
    ).delete()

    return len(integration_ids)


def delete_organization_subscriptions(organization):
    subscription_ids = list(
        OrganizationSubscription.objects.filter(
            organization=organization
        ).values_list("pk", flat=True)
    )

    payment_ids = list(
        SubscriptionPayment.objects.filter(
            subscription_id__in=subscription_ids
        ).values_list("pk", flat=True)
    )

    SubscriptionPurchaseIntent.objects.filter(
        payment_id__in=payment_ids
    ).delete()

    SubscriptionChangeHistory.objects.filter(
        subscription_id__in=subscription_ids
    ).delete()

    SubscriptionPayment.objects.filter(
        pk__in=payment_ids
    ).delete()

    OrganizationStatusHistory.objects.filter(
        organization=organization
    ).delete()

    OrganizationSubscription.objects.filter(
        pk__in=subscription_ids
    ).delete()

    return {
        "subscriptions": len(subscription_ids),
        "payments": len(payment_ids),
    }


def create_deletion_audit(
    organization,
    reason,
    request,
    summary,
):
    available_fields = {
        field.name
        for field in OrganizationDeletionLog._meta.get_fields()
        if getattr(field, "concrete", False)
    }

    values = {
        "organization_id_snapshot": str(organization.pk),
        "organization_name_snapshot": organization.name,
        "business_name_snapshot": organization.business_name or "",
        "organization_email_snapshot": organization.email or "",
        "organization_name": organization.name,
        "business_name": organization.business_name or "",
        "organization_email": organization.email or "",
        "reason": reason,
        "deleted_by": request.user,
        "deleted_by_email": getattr(request.user, "email", ""),
        "deletion_summary": summary,
    }

    audit_values = {
        key: value
        for key, value in values.items()
        if key in available_fields
    }

    if not audit_values:
        raise ValueError(
            "The organization deletion audit model has no compatible fields."
        )

    OrganizationDeletionLog.objects.create(**audit_values)


def get_deletion_preview(organization):
    branch_ids = Branch.objects.filter(
        organization=organization
    ).values_list("pk", flat=True)

    subscription_ids = OrganizationSubscription.objects.filter(
        organization=organization
    ).values_list("pk", flat=True)

    integration_ids = WhatsAppIntegration.objects.filter(
        organization=organization
    ).values_list("pk", flat=True)

    return {
        "branches": Branch.objects.filter(
            organization=organization
        ).count(),
        "orders": Order.objects.filter(
            organization=organization
        ).count(),
        "subscriptions": OrganizationSubscription.objects.filter(
            organization=organization
        ).count(),
        "subscription_payments": SubscriptionPayment.objects.filter(
            subscription_id__in=subscription_ids
        ).count(),
        "menu_items": MenuItem.objects.filter(
            organization=organization
        ).count(),
        "menu_categories": MenuCategory.objects.filter(
            organization=organization
        ).count(),
        "branch_menu_items": BranchMenuItem.objects.filter(
            branch_id__in=branch_ids
        ).count(),
        "whatsapp_integrations": WhatsAppIntegration.objects.filter(
            organization=organization
        ).count(),
        "whatsapp_messages": WhatsAppMessage.objects.filter(
            integration_id__in=integration_ids
        ).count(),
        "memberships": Membership.objects.filter(
            organization=organization
        ).count(),
    }


@platform_owner_required
@require_http_methods(["GET", "POST"])
def organization_permanent_delete(request, organization_id):
    organization = get_object_or_404(
        Organization,
        pk=organization_id,
    )

    # Naams Kitchen must never be deleted through this endpoint.
    if organization.pk == TARGET_ORGANIZATION_ID:
        raise Http404(
            "Naams Kitchen is the protected destination organization."
        )

    if not is_approved_reset_organization(organization):
        raise Http404(
            "This organization is not approved for this one-time reset."
        )

    if request.method == "GET":
        return render(
            request,
            "platform_admin/organization_permanent_delete.html",
            {
                "organization": organization,
                "preview": get_deletion_preview(organization),
                "target_organization_name": "Naams Kitchen",
            },
        )

    typed_name = request.POST.get("confirm_name", "").strip()
    reason = request.POST.get("reason", "").strip()
    confirmed = request.POST.get("confirm_deletion") == "yes"

    if normalize_name(typed_name) != normalize_name(organization.name):
        messages.error(request, "The organization name does not match.")
        return redirect(
            "platform_admin:organization_permanent_delete",
            organization_id=organization_id,
        )

    if len(reason) < 15:
        messages.error(
            request,
            "Enter a deletion reason containing at least 15 characters.",
        )
        return redirect(
            "platform_admin:organization_permanent_delete",
            organization_id=organization_id,
        )

    if not confirmed:
        messages.error(
            request,
            "You must confirm the permanent deletion.",
        )
        return redirect(
            "platform_admin:organization_permanent_delete",
            organization_id=organization_id,
        )

    try:
        with transaction.atomic():
            source = (
                Organization.objects.select_for_update()
                .get(pk=organization_id)
            )

            if not is_approved_reset_organization(source):
                raise ValueError(
                    "The organization no longer matches the approved reset record."
                )

            target = get_target_organization()

            source_snapshot = {
                "id": str(source.pk),
                "name": source.name,
                "business_name": source.business_name or "",
                "email": source.email or "",
            }

            summary = {
                "source_organization": source_snapshot,
                "destination_organization": {
                    "id": str(target.pk),
                    "name": "Naams Kitchen",
                },
                "branches_transferred": 0,
                "menu_categories_transferred": 0,
                "menu_items_transferred": 0,
                "modifier_groups_transferred": 0,
                "memberships_transferred": 0,
                "memberships_merged": 0,
                "orders_deleted": 0,
                "whatsapp_integrations_deleted": 0,
                "subscriptions_deleted": 0,
                "subscription_payments_deleted": 0,
                "branch_ids_and_qr_tokens_preserved": True,
                "menu_items_and_branch_assignments_preserved": True,
                "user_accounts_deleted": [],
            }

            # Delete source operational orders and payment records.
            summary["orders_deleted"] = delete_organization_orders(source)

            # Delete source WhatsApp integrations and related messages.
            summary["whatsapp_integrations_deleted"] = (
                delete_organization_whatsapp(source)
            )

            # Transfer menu records while retaining their primary keys.
            summary["menu_categories_transferred"] = (
                transfer_menu_categories(source, target)
            )

            summary["modifier_groups_transferred"] = (
                transfer_modifier_groups(source, target)
            )

            summary["menu_items_transferred"] = (
                transfer_menu_items(source, target)
            )

            # Transfer branches without changing their primary keys or QR tokens.
            summary["branches_transferred"] = transfer_branches(
                source,
                target,
            )

            # BranchMenuItem and MenuItemModifierGroup rows are not deleted.
            # Their referenced branch, item and modifier IDs remain unchanged.

            membership_result = transfer_memberships(source, target)

            summary["memberships_transferred"] = (
                membership_result["transferred"]
            )

            summary["memberships_merged"] = (
                membership_result["merged"]
            )

            subscription_result = delete_organization_subscriptions(
                source
            )

            summary["subscriptions_deleted"] = (
                subscription_result["subscriptions"]
            )

            summary["subscription_payments_deleted"] = (
                subscription_result["payments"]
            )

            # Rename the retained destination organization.
            target.name = "Naams Kitchen"
            target.business_name = "Naams Kitchen"
            target.save(
                update_fields=[
                    "name",
                    "business_name",
                    "updated_at",
                ]
            )

            # Delete the source organization only after the transfers.
            source.delete()

            # Create the deletion audit within the same transaction.
            audit_organization = Organization(
                pk=source_snapshot["id"],
                name=source_snapshot["name"],
                business_name=source_snapshot["business_name"],
                email=source_snapshot["email"],
            )

            create_deletion_audit(
                organization=audit_organization,
                reason=reason,
                request=request,
                summary=summary,
            )

        messages.success(
            request,
            (
                f'{source_snapshot["name"]} was deleted. '
                "Its branches, QR tokens and menu records were transferred "
                "to Naams Kitchen."
            ),
        )

        return redirect("platform_admin:organizations")

    except Organization.DoesNotExist:
        messages.error(
            request,
            "The organization no longer exists. No reset was completed.",
        )

    except Exception as error:
        messages.error(
            request,
            (
                "The deletion was rolled back. No partial changes were "
                "committed. Review the database dependency error: "
                f"{error}"
            ),
        )

    return redirect("platform_admin:organizations")
