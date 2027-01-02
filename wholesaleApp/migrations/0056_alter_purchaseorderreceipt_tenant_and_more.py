from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0055_purchase_order_receiving"),
    ]

    operations = [
        migrations.AlterField(
            model_name="purchaseorderreceipt",
            name="tenant",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="purchaseorderreceipt_records",
                to="wholesaleApp.tenant",
            ),
        ),
        migrations.AlterField(
            model_name="purchaseorderreceiptitem",
            name="tenant",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="purchaseorderreceiptitem_records",
                to="wholesaleApp.tenant",
            ),
        ),
    ]
