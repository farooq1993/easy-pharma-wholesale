# Generated for multi-industry master configuration.
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("wholesaleApp", "0043_tenant_city_tenant_state_code"),
    ]

    operations = [
        migrations.CreateModel(
            name="IndustryProfile",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("industry", models.CharField(choices=[("pharma", "Pharmaceuticals"), ("fmcg", "FMCG"), ("electronics", "Electronics"), ("garments", "Garments & Apparel"), ("hardware", "Hardware & Building Materials"), ("general", "General Wholesale"), ("other", "Other")], default="pharma", max_length=32)),
                ("display_name", models.CharField(blank=True, max_length=120)),
                ("settings", models.JSONField(blank=True, default=dict)),
                ("is_configured", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("tenant", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="industryprofile_records", to="wholesaleApp.tenant")),
            ],
            options={"verbose_name": "Industry Profile", "verbose_name_plural": "Industry Profiles"},
        ),
        migrations.AddConstraint(
            model_name="industryprofile",
            constraint=models.UniqueConstraint(fields=("tenant",), name="uniq_industry_profile_per_tenant"),
        ),
        migrations.CreateModel(
            name="ProductAttributeDefinition",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=100)),
                ("key", models.SlugField(max_length=64)),
                ("data_type", models.CharField(choices=[("text", "Text"), ("number", "Number"), ("decimal", "Decimal"), ("boolean", "Yes / No"), ("date", "Date"), ("choice", "Dropdown")], default="text", max_length=16)),
                ("is_required", models.BooleanField(default=False)),
                ("is_filterable", models.BooleanField(default=False)),
                ("options", models.JSONField(blank=True, default=list)),
                ("sort_order", models.PositiveSmallIntegerField(default=0)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("tenant", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="productattributedefinition_records", to="wholesaleApp.tenant")),
            ],
            options={"ordering": ("sort_order", "name")},
        ),
        migrations.AddConstraint(
            model_name="productattributedefinition",
            constraint=models.UniqueConstraint(fields=("tenant", "key"), name="uniq_product_attribute_key_per_tenant"),
        ),
    ]
