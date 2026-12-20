from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("restaurants", "0005_organization_onboarding_completed_at_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="organization",
            name="is_archived",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AddField(
            model_name="organization",
            name="archived_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
