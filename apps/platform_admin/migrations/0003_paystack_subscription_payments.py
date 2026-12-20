from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("platform_admin", "0002_organizationstatushistory")]

    operations = [
        migrations.AlterField(
            model_name="subscriptionpayment",
            name="payment_method",
            field=models.CharField(
                choices=[
                    ("CASH", "Cash"),
                    ("BANK_TRANSFER", "Bank Transfer"),
                    ("MOBILE_MONEY", "Mobile Money"),
                    ("OTHER", "Other"),
                    ("PAYSTACK", "Paystack (MoMo / Card / Bank Transfer)"),
                ],
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="subscriptionpayment", name="gateway_reference",
            field=models.CharField(blank=True, max_length=100, null=True, unique=True),
        ),
        migrations.AddField(
            model_name="subscriptionpayment", name="gateway_authorization_url",
            field=models.URLField(blank=True),
        ),
        migrations.AddField(
            model_name="subscriptionpayment", name="gateway_access_code",
            field=models.CharField(blank=True, max_length=100),
        ),
        migrations.AddField(
            model_name="subscriptionpayment", name="gateway_channel",
            field=models.CharField(blank=True, max_length=40),
        ),
        migrations.AddField(
            model_name="subscriptionpayment", name="gateway_response",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="subscriptionpayment", name="gateway_verified_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="subscriptionpayment", name="customer_email_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
