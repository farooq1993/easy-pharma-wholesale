from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0057_alter_purchaseorderreceipt_tenant_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="purchaseentry",
            name="purchase_order",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="purchase_entries",
                to="wholesaleApp.purchaseorder",
                verbose_name="Source Purchase Order",
            ),
        ),
        migrations.AddField(
            model_name="purchaseentryitem",
            name="purchase_order_item",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="purchase_entry_items",
                to="wholesaleApp.purchaseorderitem",
                verbose_name="Source Purchase Order Item",
            ),
        ),
    ]
