from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("wholesaleApp", "0045_productattributevalue"),
    ]

    operations = [
        migrations.AddField(
            model_name="tenant",
            name="industry",
            field=models.CharField(
                choices=[
                    ("pharma", "Pharmaceuticals"),
                    ("fmcg", "FMCG"),
                    ("electronics", "Electronics"),
                    ("garments", "Garments & Apparel"),
                    ("hardware", "Hardware & Building Materials"),
                    ("general", "General Wholesale"),
                    ("other", "Other"),
                ],
                default="pharma",
                max_length=32,
                verbose_name="Business Industry",
            ),
        ),
    ]
