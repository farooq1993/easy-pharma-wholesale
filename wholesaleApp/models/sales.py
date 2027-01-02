from django.db import models
from django.contrib.auth.models import User
from wholesaleApp.models.customers import CustomerMaster
from wholesaleApp.models.products import ProductMaster, MedicalRepresentative
from wholesaleApp.models.purchase import ProductBatch
from wholesaleApp.models.tenant import TenantModel

class SalesInvoice(TenantModel):
    invoice_number = models.CharField(max_length=50, unique=True, verbose_name="Invoice Number")
    customer = models.ForeignKey(CustomerMaster, on_delete=models.PROTECT, related_name='sales_invoices', verbose_name="Customer", null=True, blank=True)
    mr = models.ForeignKey(MedicalRepresentative, on_delete=models.SET_NULL, related_name='sales_invoices', null=True, blank=True, verbose_name="Medical Representative")
    patient_name = models.CharField(max_length=200, blank=True, null=True, verbose_name="Patient Name")
    patient_mobile = models.CharField(max_length=20, blank=True, null=True, verbose_name="Patient Mobile")
    doctor_name = models.CharField(max_length=200, blank=True, null=True, verbose_name="Doctor Name")
    invoice_date = models.DateField(verbose_name="Invoice Date")
    
    gross_amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Gross Amount (₹)")
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0.00, verbose_name="Discount (₹)")
    gst_amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="GST Amount (₹)")
    cn_adjusted = models.DecimalField(max_digits=12, decimal_places=2, default=0.00, verbose_name="Credit Note Adjusted (₹)")
    supplier_gstin_snapshot = models.CharField(max_length=15, blank=True, default="")
    customer_gstin_snapshot = models.CharField(max_length=15, blank=True, default="")
    supplier_state_code_snapshot = models.CharField(max_length=2, blank=True, default="")
    recipient_state_code_snapshot = models.CharField(max_length=2, blank=True, default="")

    net_amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Net Amount Receivable (₹)")
    
    eway_bill = models.CharField(max_length=50, blank=True, null=True, verbose_name="E-Way Bill Number")
    
    status = models.CharField(
        max_length=50,
        choices=(('Pending', 'Pending'), ('Delivered', 'Delivered'), ('Cancelled', 'Cancelled')),
        default='Pending',
        verbose_name="Delivery Status"
    )
    payment_type = models.CharField(
        max_length=10,
        choices=(('Cash', 'Cash'), ('Credit', 'Credit')),
        default='Cash',
        verbose_name="Payment Type"
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    assigned_delivery_boy = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='assigned_deliveries', verbose_name="Assigned Delivery Staff")
    is_retail = models.BooleanField(default=False, verbose_name="Is Retail Bill (B2C)")

    class Meta:
        verbose_name = "Sales Invoice"
        verbose_name_plural = "Sales Invoices"
        ordering = ['-invoice_date', '-id']

    def __str__(self):
        cust_name = self.customer.name if self.customer else (self.patient_name or "Walk-in Customer")
        return f"{self.invoice_number} - {cust_name}"


class SalesInvoiceItem(TenantModel):
    sales_invoice = models.ForeignKey(SalesInvoice, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(ProductMaster, on_delete=models.PROTECT, verbose_name="Product")
    batch = models.ForeignKey(ProductBatch, on_delete=models.PROTECT, verbose_name="Batch")
    
    quantity = models.DecimalField(max_digits=12, decimal_places=4, verbose_name="Billed Qty")
    free_quantity = models.DecimalField(max_digits=12, decimal_places=4, default=0.0000, verbose_name="Free Qty")
    sale_rate = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Selling Rate (₹)")
    discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, verbose_name="Discount (%)")
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Item Total (₹)")
    gst_rate_snapshot = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True,
        verbose_name="GST Rate at Sale (%)",
    )
    is_retail = models.BooleanField(default=False, verbose_name="Is Retail Line")

    def __str__(self):
        return f"{self.product.name} - Qty: {self.quantity} (Batch: {self.batch.batch_number})"


# ==================== SALES RETURN ====================
class SalesReturn(TenantModel):
    NOTE_TYPE_CHOICES = (
        ('GST', 'GST Credit Note (Section 34)'),
        ('COMMERCIAL', 'Commercial / Financial Credit Note (No GST adjustment)'),
    )
    RETURN_REASON_CHOICES = (
        ('GOODS_RETURN', 'Goods returned'),
        ('EXPIRED_DRUGS', 'Expired medicines returned'),
        ('DAMAGED_GOODS', 'Damaged goods returned'),
        ('OTHER', 'Other return reason'),
    )

    return_number = models.CharField(max_length=100, verbose_name="Credit Note Number")
    customer = models.ForeignKey(CustomerMaster, on_delete=models.PROTECT, related_name='sales_returns', verbose_name="Customer")
    original_invoice = models.ForeignKey(
        'SalesInvoice', on_delete=models.PROTECT, null=True, blank=True,
        related_name='credit_notes', verbose_name="Original Sales Invoice",
    )
    return_date = models.DateField(verbose_name="Credit Note Date")
    note_type = models.CharField(max_length=15, choices=NOTE_TYPE_CHOICES, default='GST')
    return_reason = models.CharField(max_length=20, choices=RETURN_REASON_CHOICES, default='GOODS_RETURN')
    gross_amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Taxable / Credit Value (₹)")
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Original Invoice Discount Allocated (₹)")
    gst_amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="GST Amount (₹)")
    tax_reference_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Non-adjustable GST Reference (₹)")
    cgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="CGST (₹)")
    sgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="SGST (₹)")
    igst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="IGST (₹)")
    net_amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Credit Note Total (₹)")
    gstin_snapshot = models.CharField(max_length=15, blank=True, default="")
    tax_snapshot_estimated = models.BooleanField(default=False, verbose_name="Historical GST rate was estimated")
    historical_tax_rate_confirmed = models.BooleanField(default=False, verbose_name="Historical GST rate verified")

    delivery_challan_number = models.CharField(max_length=80, blank=True, default="")
    settlement_mode = models.CharField(
        max_length=20,
        choices=(
            ('CUSTOMER_ACCOUNT', 'Credit customer account'),
            ('CASH_REFUND', 'Cash refund'),
            ('BANK_REFUND', 'Bank / UPI refund'),
        ),
        default='CUSTOMER_ACCOUNT',
    )
    gst_adjustment_allowed = models.BooleanField(default=False, verbose_name="Output GST Adjustment Allowed")
    gst_adjustment_note = models.CharField(max_length=255, blank=True, default="")
    recipient_itc_compliance_confirmed = models.BooleanField(
        default=False,
        verbose_name="Recipient confirms ITC not availed / reversed",
    )
    tax_incidence_not_passed = models.BooleanField(
        default=False,
        verbose_name="Recipient confirms tax incidence not passed on",
    )
    annual_return_status_confirmed = models.BooleanField(
        default=False,
        verbose_name="Annual return status confirmed",
    )
    annual_return_filed_date = models.DateField(null=True, blank=True)
    gst_adjustment_eligible_until = models.DateField(null=True, blank=True)
    remarks = models.TextField(blank=True, null=True, verbose_name="Remarks")

    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    is_adjusted = models.BooleanField(default=False, verbose_name="Is Credit Note Adjusted")
    adjusted_invoice = models.ForeignKey('SalesInvoice', on_delete=models.SET_NULL, null=True, blank=True, related_name='adjusted_credit_notes')

    class Meta:
        verbose_name = "Sales Return"
        verbose_name_plural = "Sales Returns"
        ordering = ['-return_date', '-id']
        unique_together = ('tenant', 'return_number')

    def __str__(self):
        return f"SR: {self.return_number} - {self.customer.name}"


class SalesReturnItem(TenantModel):
    STOCK_DISPOSITION_CHOICES = (
        ('SALEABLE', 'Saleable (QC approved)'),
        ('QUARANTINE', 'Quarantine / inspection required'),
        ('DAMAGED', 'Damaged / non-saleable'),
        ('EXPIRED', 'Expired / non-saleable'),
    )

    sales_return = models.ForeignKey(SalesReturn, on_delete=models.CASCADE, related_name='items')
    sales_invoice_item = models.ForeignKey(
        'SalesInvoiceItem', on_delete=models.PROTECT, null=True, blank=True,
        related_name='credit_note_items',
    )
    product = models.ForeignKey(ProductMaster, on_delete=models.PROTECT, verbose_name="Product")
    batch = models.ForeignKey(ProductBatch, on_delete=models.PROTECT, verbose_name="Batch")
    sale_rate = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Selling Rate (₹)")
    quantity = models.DecimalField(max_digits=12, decimal_places=4, verbose_name="Returned Billed Qty")
    free_quantity = models.DecimalField(max_digits=12, decimal_places=4, default=0, verbose_name="Returned Free Qty")
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    taxable_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gst_rate_snapshot = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    gst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tax_reference_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    sgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    igst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    stock_disposition = models.CharField(
        max_length=12, choices=STOCK_DISPOSITION_CHOICES, default='QUARANTINE',
    )
    qc_approved = models.BooleanField(default=False, verbose_name="QC Approved for Saleable Stock")
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Total (₹)")

    def __str__(self):
        return f"{self.product.name} - Qty: {self.quantity} (Batch: {self.batch.batch_number})"

