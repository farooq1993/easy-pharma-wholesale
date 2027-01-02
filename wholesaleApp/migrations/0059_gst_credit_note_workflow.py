from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0058_purchaseentry_purchase_order_links"),
    ]

    operations = [
        # Preserve the tax rate that actually applied when the sales invoice was raised.
        migrations.AddField(
            model_name="salesinvoiceitem",
            name="gst_rate_snapshot",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=5, null=True, verbose_name="GST Rate at Sale (%)"),
        ),
        # Original-invoice linkage and tax/document classification for B2B credit notes.
        migrations.AddField(
            model_name="salesreturn",
            name="original_invoice",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="credit_notes", to="wholesaleApp.salesinvoice", verbose_name="Original Sales Invoice"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="note_type",
            field=models.CharField(choices=[("GST", "GST Credit Note (Section 34)"), ("COMMERCIAL", "Commercial / Financial Credit Note (No GST adjustment)")], default="GST", max_length=15),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="return_reason",
            field=models.CharField(choices=[("GOODS_RETURN", "Goods returned"), ("EXPIRED_DRUGS", "Expired medicines returned"), ("DAMAGED_GOODS", "Damaged goods returned"), ("OTHER", "Other return reason")], default="GOODS_RETURN", max_length=20),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="discount_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name="Original Invoice Discount Allocated (₹)"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="tax_reference_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name="Non-adjustable GST Reference (₹)"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="cgst_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name="CGST (₹)"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="sgst_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name="SGST (₹)"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="igst_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name="IGST (₹)"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="gstin_snapshot",
            field=models.CharField(blank=True, default="", max_length=15),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="tax_snapshot_estimated",
            field=models.BooleanField(default=False, verbose_name="Historical GST rate was estimated"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="historical_tax_rate_confirmed",
            field=models.BooleanField(default=False, verbose_name="Historical GST rate verified"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="delivery_challan_number",
            field=models.CharField(blank=True, default="", max_length=80),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="settlement_mode",
            field=models.CharField(choices=[("CUSTOMER_ACCOUNT", "Credit customer account"), ("CASH_REFUND", "Cash refund"), ("BANK_REFUND", "Bank / UPI refund")], default="CUSTOMER_ACCOUNT", max_length=20),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="gst_adjustment_allowed",
            field=models.BooleanField(default=False, verbose_name="Output GST Adjustment Allowed"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="gst_adjustment_note",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="recipient_itc_compliance_confirmed",
            field=models.BooleanField(default=False, verbose_name="Recipient confirms ITC not availed / reversed"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="tax_incidence_not_passed",
            field=models.BooleanField(default=False, verbose_name="Recipient confirms tax incidence not passed on"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="annual_return_status_confirmed",
            field=models.BooleanField(default=False, verbose_name="Annual return status confirmed"),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="annual_return_filed_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="salesreturn",
            name="gst_adjustment_eligible_until",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AlterUniqueTogether(
            name="salesreturn",
            unique_together={("tenant", "return_number")},
        ),
        # Audit every returned invoice line and its original price/tax calculation.
        migrations.AddField(
            model_name="salesreturnitem",
            name="sales_invoice_item",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="credit_note_items", to="wholesaleApp.salesinvoiceitem"),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="free_quantity",
            field=models.DecimalField(decimal_places=4, default=0, max_digits=12, verbose_name="Returned Free Qty"),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="discount_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="taxable_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="gst_rate_snapshot",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=5),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="gst_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="tax_reference_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="cgst_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="sgst_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="igst_amount",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="stock_disposition",
            field=models.CharField(choices=[("SALEABLE", "Saleable (QC approved)"), ("QUARANTINE", "Quarantine / inspection required"), ("DAMAGED", "Damaged / non-saleable"), ("EXPIRED", "Expired / non-saleable")], default="QUARANTINE", max_length=12),
        ),
        migrations.AddField(
            model_name="salesreturnitem",
            name="qc_approved",
            field=models.BooleanField(default=False, verbose_name="QC Approved for Saleable Stock"),
        ),
        # Returned products are not automatically saleable inventory.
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
    ]
