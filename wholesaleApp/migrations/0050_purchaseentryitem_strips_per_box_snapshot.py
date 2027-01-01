from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0049_product_pack_conversion_fields"),
    ]

    operations = [
        migrations.AddField(
            model_name="purchaseentryitem",
            name="strips_per_box_snapshot",
            field=models.PositiveIntegerField(default=1),
        ),
    ]
