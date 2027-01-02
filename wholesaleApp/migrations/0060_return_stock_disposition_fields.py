from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0059_gst_credit_note_workflow"),
    ]

    operations = [
        migrations.AddField(
            model_name="productbatch",
            name="quarantine_quantity",
            field=models.DecimalField(decimal_places=4, default=0, max_digits=12, verbose_name="Returned Stock in Quarantine"),
        ),
        migrations.AddField(
            model_name="productbatch",
            name="damaged_quantity",
            field=models.DecimalField(decimal_places=4, default=0, max_digits=12, verbose_name="Damaged Returned Stock"),
        ),
        migrations.AddField(
            model_name="productbatch",
            name="expired_quantity",
            field=models.DecimalField(decimal_places=4, default=0, max_digits=12, verbose_name="Expired Returned Stock"),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="qc_approved",
            field=models.BooleanField(default=False, verbose_name="QC Approved for Saleable Stock"),
        ),
    ]
