from django.db import migrations, models
import wholesaleApp.models.purchase


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0051_tenant_bank_upi_details"),
    ]

    operations = [
        migrations.AddField(
            model_name="purchaseentry",
            name="bill_attachment",
            field=models.FileField(
                blank=True,
                null=True,
                upload_to=wholesaleApp.models.purchase.purchase_bill_upload_path,
                verbose_name="Supplier Bill Photo / PDF",
            ),
        ),
    ]
