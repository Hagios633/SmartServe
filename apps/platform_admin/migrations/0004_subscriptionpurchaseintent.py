from django.db import migrations, models
import django.db.models.deletion
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [
        ("platform_admin", "0003_paystack_subscription_payments"),
    ]

    operations = [
        migrations.CreateModel(
            name="SubscriptionPurchaseIntent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("organization_name", models.CharField(max_length=200)),
                ("business_name", models.CharField(blank=True, max_length=255)),
                ("owner_first_name", models.CharField(max_length=150)),
                ("owner_last_name", models.CharField(max_length=150)),
                ("email", models.EmailField(db_index=True, max_length=254)),
                ("phone_number", models.CharField(max_length=20)),
                ("country_code", models.CharField(max_length=2)),
                ("billing_cycle", models.CharField(choices=[("MONTHLY", "Monthly"), ("ANNUAL", "Annual")], max_length=10)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=12)),
                ("currency", models.CharField(choices=[("GHS", "GHC (Ghana)"), ("NGN", "NGN (Nigeria)")], max_length=3)),
                ("gateway_reference", models.CharField(max_length=100, unique=True)),
                ("gateway_authorization_url", models.URLField(blank=True)),
                ("gateway_access_code", models.CharField(blank=True, max_length=100)),
                ("status", models.CharField(choices=[("PENDING", "Pending payment"), ("COMPLETED", "Completed"), ("EXPIRED", "Expired")], db_index=True, default="PENDING", max_length=12)),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("payment", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="purchase_intent", to="platform_admin.subscriptionpayment")),
                ("plan", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="purchase_intents", to="platform_admin.subscriptionplan")),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.AddIndex(
            model_name="subscriptionpurchaseintent",
            index=models.Index(fields=["status", "created_at"], name="purchase_intent_status_idx"),
        ),
        migrations.AddConstraint(
            model_name="subscriptionpurchaseintent",
            constraint=models.UniqueConstraint(condition=Q(status="PENDING"), fields=("email",), name="unique_pending_purchase_email"),
        ),
    ]
