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
                # Never reactivate or duplicate an existing product. Names
                # are unique across all categories within one organization.
                existing = MenuItem.objects.filter(
                    organization=organization,
                    name__iexact=name,
                ).first()

                if existing:
                    existing_count += 1
                    continue

                MenuItem.objects.create(
                    organization=organization,
                    category=category,
                    name=name,
                    description="",
                    price=Decimal("0.00"),
                    single_price=Decimal("0.00"),
                    medium_price=Decimal("0.00"),
                    family_price=Decimal("0.00"),
                    is_active=True,
                    sort_order=index,
                )
                created_count += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Standard drinks seeded. Created: {created_count}; "
                f"already existing: {existing_count}."
            )
        )
