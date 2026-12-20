from decimal import Decimal

from django.db import migrations, models


def backfill_package_prices(apps, schema_editor):
    MenuItem = apps.get_model("menu", "MenuItem")
    database = schema_editor.connection.alias

    MenuItem.objects.using(database).filter(
        price__gt=Decimal("0.00"),
        single_price=Decimal("0.00"),
        medium_price=Decimal("0.00"),
        family_price=Decimal("0.00"),
    ).update(
        single_price=models.F("price"),
        medium_price=models.F("price"),
        family_price=models.F("price"),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("menu", "0003_branchmenuitem_branch_family_price_and_more"),
    ]

    operations = [
        migrations.RunPython(
            backfill_package_prices,
            migrations.RunPython.noop,
        ),
    ]
