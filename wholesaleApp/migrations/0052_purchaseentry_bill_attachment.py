from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0051_tenant_bank_upi_details"),
    ]

    operations = [
        migrations.AddField(
            model_name="purchaseentry",
            name="bill_attachment_data",
            field=models.BinaryField(blank=True, null=True, verbose_name="Supplier Bill Data"),
        ),
        migrations.AddField(
            model_name="purchaseentry",
            name="bill_attachment_name",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="purchaseentry",
            name="bill_attachment_content_type",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
    ]
