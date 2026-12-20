from decimal import Decimal

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.menu.models import MenuCategory, MenuItem
from apps.restaurants.models import Organization


STANDARD_DRINKS = (
    "Bottled Water",
    "Mineral Water",
    "Coca-Cola",
    "Fanta",
    "Sprite",
    "Pepsi",
    "Malt",
    "Malta Guinness",
    "Club Malt",
    "Energy Drink",
    "Sobolo",
    "Chapman",
    "Fresh Orange Juice",
    "Pineapple Juice",
    "Watermelon Juice",
    "Mango Juice",
    "Fruit Cocktail",
    "Iced Tea",
    "Lemonade",
    "Milkshake",
)


@receiver(
    post_save,
    sender=Organization,
    dispatch_uid="smartserve_seed_standard_drinks",
)
def provision_standard_drinks(sender, instance, created, **kwargs):
    if not created:
        return

    with transaction.atomic():
        category, _ = MenuCategory.objects.get_or_create(
            organization=instance,
            name="Drinks & Beverages",
            defaults={"is_active": True, "sort_order": 999},
        )

        if category.sort_order != 999:
            category.sort_order = 999
            category.save(update_fields=["sort_order"])

        for index, name in enumerate(STANDARD_DRINKS, start=1):
            item, item_created = MenuItem.objects.get_or_create(
                organization=instance,
                name=name,
                defaults={
                    "category": category,
                    "description": "",
                    "price": Decimal("0.00"),
                    "single_price": Decimal("0.00"),
                    "medium_price": Decimal("0.00"),
                    "family_price": Decimal("0.00"),
                    "is_active": True,
                    "sort_order": index,
                },
            )

            if not item_created:
                changed_fields = []

                if item.category_id != category.pk:
                    item.category = category
                    changed_fields.append("category")

                if not item.is_active:
                    item.is_active = True
                    changed_fields.append("is_active")

                if changed_fields:
                    item.save(update_fields=changed_fields)
