from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("wholesaleApp", "0044_industryprofile_productattributedefinition"),
    ]

    operations = [
        migrations.CreateModel(
            name="ProductAttributeValue",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("value", models.JSONField(blank=True, null=True)),
                ("tenant", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="productattributevalue_records", to="wholesaleApp.tenant")),
                ("attribute", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="product_values", to="wholesaleApp.productattributedefinition")),
                ("product", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="custom_attribute_values", to="wholesaleApp.productmaster")),
            ],
        ),
        migrations.AddConstraint(
            model_name="productattributevalue",
            constraint=models.UniqueConstraint(fields=("tenant", "product", "attribute"), name="uniq_product_attribute_value_per_tenant"),
        ),
    ]
