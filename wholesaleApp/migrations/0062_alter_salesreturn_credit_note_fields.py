from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0061_salesinvoice_gst_registration_snapshots"),
    ]

    operations = [
        migrations.AlterField(
            model_name="salesreturn",
            name="gross_amount",
            field=models.DecimalField(
                decimal_places=2,
                max_digits=12,
                verbose_name="Taxable / Credit Value (₹)",
            ),
        ),
        migrations.AlterField(
            model_name="salesreturn",
            name="net_amount",
            field=models.DecimalField(
                decimal_places=2,
                max_digits=12,
                verbose_name="Credit Note Total (₹)",
            ),
        ),
        migrations.AlterField(
            model_name="salesreturn",
            name="return_date",
            field=models.DateField(verbose_name="Credit Note Date"),
        ),
        migrations.AlterField(
            model_name="salesreturn",
            name="return_number",
            field=models.CharField(max_length=100, verbose_name="Credit Note Number"),
        ),
        migrations.AlterField(
            model_name="salesreturnitem",
            name="quantity",
            field=models.DecimalField(
                decimal_places=4,
                max_digits=12,
                verbose_name="Returned Billed Qty",
            ),
        ),
    ]
