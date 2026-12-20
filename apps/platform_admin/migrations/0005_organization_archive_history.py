from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("platform_admin", "0004_subscriptionpurchaseintent"),
        ("restaurants", "0006_organization_archive"),
    ]

    operations = [
        migrations.AlterField(
            model_name="organizationstatushistory",
            name="action",
            field=models.CharField(
                choices=[
                    ("SUSPENDED", "Suspended"),
                    ("REACTIVATED", "Reactivated"),
                    ("ARCHIVED", "Archived"),
                    ("RESTORED", "Restored"),
                ],
                max_length=20,
            ),
        ),
    ]
