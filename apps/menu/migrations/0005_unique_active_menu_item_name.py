from django.db import migrations, models
from django.db.models import Q
from django.db.models.functions import Lower, Trim


class Migration(migrations.Migration):

    dependencies = [
        ("menu", "0004_backfill_menu_package_prices"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=(
                        'CREATE UNIQUE INDEX IF NOT EXISTS '
                        'unique_active_menu_item_name_per_org '
                        'ON menu_menuitem (organization_id, lower(trim(name))) '
                        'WHERE is_active = TRUE'
                    ),
                    reverse_sql=(
                        'DROP INDEX IF EXISTS '
                        'unique_active_menu_item_name_per_org'
                    ),
                ),
            ],
            state_operations=[
                migrations.AddConstraint(
                    model_name="menuitem",
                    constraint=models.UniqueConstraint(
                        "organization",
                        Lower(Trim("name")),
                        condition=Q(is_active=True),
                        name="unique_active_menu_item_name_per_org",
                    ),
                ),
            ],
        ),
    ]
