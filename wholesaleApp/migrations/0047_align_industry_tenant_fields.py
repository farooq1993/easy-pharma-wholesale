# Align inherited tenant fields with the concrete names Django assigns to each model.
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("wholesaleApp", "0046_tenant_industry"),
    ]

    operations = [
        migrations.AlterField(
            model_name="industryprofile",
            name="tenant",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="industryprofile_records",
                to="wholesaleApp.tenant",
            ),
        ),
        migrations.AlterField(
            model_name="productattributedefinition",
            name="tenant",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="productattributedefinition_records",
                to="wholesaleApp.tenant",
            ),
        ),
        migrations.AlterField(
            model_name="productattributevalue",
            name="tenant",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="productattributevalue_records",
                to="wholesaleApp.tenant",
            ),
        ),
    ]
