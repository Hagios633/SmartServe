from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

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


class Command(BaseCommand):
    help = "Seed the standard drink menu for every organization."

    @transaction.atomic
    def handle(self, *args, **options):
        created_count = 0
        existing_count = 0

        for organization in Organization.objects.all().iterator():
            category, _ = MenuCategory.objects.get_or_create(
                organization=organization,
                name="Drinks & Beverages",
                defaults={"is_active": True, "sort_order": 999},
            )

            if category.sort_order != 999:
                category.sort_order = 999
                category.save(update_fields=["sort_order"])

            for index, name in enumerate(STANDARD_DRINKS, start=1):
                item, created = MenuItem.objects.get_or_create(
                    organization=organization,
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

                if created:
                    created_count += 1
                else:
                    existing_count += 1
                    changed = False

                    if item.category_id != category.pk:
                        item.category = category
                        changed = True

                    if not item.is_active:
                        item.is_active = True
                        changed = True

                    if changed:
                        item.save(update_fields=["category", "is_active"])

        self.stdout.write(
            self.style.SUCCESS(
                f"Standard drinks seeded. Created: {created_count}; "
                f"already existing: {existing_count}."
            )
        )
