# Generated to bring the model state in sync with the existing Pharma pack-conversion fields.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0048_merge_industry_tenant_migrations"),
    ]

    operations = [
        migrations.AddField(
            model_name="productmaster",
            name="strips_per_box",
            field=models.PositiveIntegerField(default=1, verbose_name="Strips per Box"),
        ),
        migrations.AddField(
            model_name="purchaseentryitem",
            name="free_unit",
            field=models.CharField(
                choices=[("STRIP", "Strip"), ("BOX", "Box")],
                default="STRIP",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="purchaseentryitem",
            name="purchase_unit",
            field=models.CharField(
                choices=[("STRIP", "Strip"), ("BOX", "Box")],
                default="STRIP",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="purchaseentryitem",
            name="stock_quantity",
            field=models.DecimalField(decimal_places=4, default=0, max_digits=12),
        ),
        migrations.AlterField(
            model_name="productmaster",
            name="units_per_strip",
            field=models.IntegerField(default=1, verbose_name="Units per Strip"),
        ),
        migrations.AlterField(
            model_name="purchaseentryitem",
            name="free_quantity",
            field=models.IntegerField(default=0, verbose_name="Free Qty (Entered Unit)"),
        ),
        migrations.AlterField(
            model_name="purchaseentryitem",
            name="quantity",
            field=models.IntegerField(verbose_name="Billed Qty (Entered Unit)"),
        ),
    ]
