from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0050_purchaseentryitem_strips_per_box_snapshot"),
    ]

    operations = [
        migrations.AddField(model_name="tenant", name="bank_account_name", field=models.CharField(blank=True, default="", max_length=150)),
        migrations.AddField(model_name="tenant", name="bank_name", field=models.CharField(blank=True, default="", max_length=150)),
        migrations.AddField(model_name="tenant", name="bank_account_number", field=models.CharField(blank=True, default="", max_length=40)),
        migrations.AddField(model_name="tenant", name="bank_ifsc", field=models.CharField(blank=True, default="", max_length=11)),
        migrations.AddField(model_name="tenant", name="bank_branch", field=models.CharField(blank=True, default="", max_length=150)),
        migrations.AddField(model_name="tenant", name="upi_id", field=models.CharField(blank=True, default="", max_length=100, verbose_name="UPI ID")),
    ]
