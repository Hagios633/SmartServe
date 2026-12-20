from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("whatsapp", "0003_alter_whatsappmessage_status_whatsappoutboundmessage"),
    ]

    operations = [
        migrations.AlterField(
            model_name="whatsappoutboundmessage",
            name="status",
            field=models.CharField(
                choices=[
                    ("QUEUED", "Queued"),
                    ("PROCESSING", "Processing"),
                    ("SENT", "Sent"),
                    ("FAILED", "Failed"),
                    ("SUPPRESSED", "Suppressed"),
                ],
                default="QUEUED",
                max_length=20,
            ),
        ),
    ]
