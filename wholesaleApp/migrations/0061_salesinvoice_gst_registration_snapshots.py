from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0060_return_stock_disposition_fields"),
    ]

    operations = [
        migrations.AddField(
            model_name="salesinvoice",
            name="supplier_gstin_snapshot",
            field=models.CharField(blank=True, default="", max_length=15),
        ),
        migrations.AddField(
            model_name="salesinvoice",
            name="customer_gstin_snapshot",
            field=models.CharField(blank=True, default="", max_length=15),
        ),
        migrations.AddField(
            model_name="salesinvoice",
            name="supplier_state_code_snapshot",
            field=models.CharField(blank=True, default="", max_length=2),
        ),
        migrations.AddField(
            model_name="salesinvoice",
            name="recipient_state_code_snapshot",
            field=models.CharField(blank=True, default="", max_length=2),
        ),
    ]
