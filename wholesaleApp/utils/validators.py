"""Server-side validation rules for the pharma ERP.

Every check runs before anything is written. A failed check raises
``ValidationError`` with a message that can be shown to the user as it is.
"""
import datetime
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import F, Sum
from django.utils import timezone

ZERO = Decimal('0')
HUNDRED = Decimal('100')
GSTIN_RE = re.compile(r'^\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9]$')
HSN_RE = re.compile(r'^\d{4,8}$')
PINCODE_RE = re.compile(r'^[1-9]\d{5}$')
MAX_AMOUNT = Decimal('9999999999.99')  # DecimalField(max_digits=12, decimal_places=2)


def fail(message):
    raise ValidationError(message)


def message_of(error):
    return ' '.join(error.messages)


# ---------------------------------------------------------------- basic values

def number(value, label, *, required=True, minimum=ZERO, positive=False,
           maximum=MAX_AMOUNT, whole=False):
    """Parse a posted number. ``minimum=None`` allows negative values."""
    text = str(value if value is not None else '').strip()
    if not text:
        if required:
            fail(f"{label} is required.")
        return ZERO
    try:
        result = Decimal(text)
    except InvalidOperation:
        fail(f"{label} must be a number.")
    if not result.is_finite() or abs(result) > maximum:
        fail(f"{label} is out of range.")
    if positive and result <= 0:
        fail(f"{label} must be greater than 0.")
    if minimum is not None and result < minimum:
        fail(f"{label} cannot be less than {minimum}.")
    if whole and result != result.to_integral_value():
        fail(f"{label} must be a whole number.")
    return result


def date_value(value, label, *, allow_future=False):
    try:
        result = datetime.datetime.strptime(str(value or '').strip(), '%Y-%m-%d').date()
    except ValueError:
        fail(f"{label} is missing or invalid.")
    if not allow_future and result > timezone.localdate():
        fail(f"{label} cannot be in the future.")
    return result


def record_id(value, label):
    text = str(value or '').strip()
    if not text.isdigit():
        fail(f"Please select a valid {label}.")
    return int(text)


def _same_length(*arrays):
    if not arrays[0] or any(len(values) != len(arrays[0]) for values in arrays):
        fail("Add at least one complete product line.")


def _bill_amounts(post, fields=('gross_amount', 'discount_amount', 'gst_amount', 'net_amount')):
    return {
        name: number(post.get(name), name.replace('_', ' ').title(), required=False)
        for name in fields
    }


# ---------------------------------------------------------------- sales

def validate_sale(post, *, is_retail, customer, invoice=None):
    """Validate a sale bill. Pass ``invoice`` when an existing bill is edited."""
    from wholesaleApp.models.purchase import ProductBatch
    from wholesaleApp.models.sales import SalesReturn

    invoice_date = date_value(post.get('invoice_date'), "Invoice date")
    payment_type = post.get('payment_type') or 'Cash'
    if payment_type not in ('Cash', 'Credit'):
        fail("Please select a valid payment type.")
    if not is_retail and not customer:
        fail("Please select a customer for a wholesale invoice.")
    if customer and not (customer.dl_number_1 or '').strip():
        fail("Customer Drug Licence Number is required before making a sale.")
    if payment_type == 'Credit' and not customer:
        fail("Credit sale needs a registered customer. Select a customer or choose Cash.")
    patient_name = (post.get('patient_name') or '').strip()
    if is_retail and not customer and not patient_name:
        fail("Patient name is required for a retail bill.")
    mobile = (post.get('patient_mobile') or '').strip()
    if mobile:
        clean_mobile(mobile, "Patient mobile")

    product_ids = post.getlist('product[]')
    batch_ids = post.getlist('batch[]')
    rates = post.getlist('sale_rate[]')
    quantities = post.getlist('quantity[]')
    free_quantities = post.getlist('free_quantity[]')
    discounts = post.getlist('discount_percentage[]')
    totals = post.getlist('total_amount[]')
    _same_length(product_ids, batch_ids, rates, quantities, free_quantities, discounts, totals)

    # Stock already held by this bill is available again while editing it.
    held = defaultdict(lambda: ZERO)
    if invoice:
        for item in invoice.items.all():
            held[item.batch_id] += item.quantity + item.free_quantity

    requested = defaultdict(lambda: ZERO)
    batches = {}
    rx_products = []
    for row in range(len(product_ids)):
        line = f"Line {row + 1}"
        product_id = record_id(product_ids[row], "product")
        batch_id = record_id(batch_ids[row], "batch")
        batch = batches.get(batch_id) or (
            ProductBatch.objects.select_for_update()
            .select_related('product', 'product__schedule')
            .filter(id=batch_id).first()
        )
        product = batch.product if batch else None
        # A product deactivated later must not block editing its old bill.
        if not batch or product.id != product_id or (
                batch_id not in held and (not product.status or product.is_deleted)):
            fail(f"{line}: product and batch do not match or are no longer available.")
        batches[batch_id] = batch
        name = f"{product.name} (Batch: {batch.batch_number})"

        quantity = number(quantities[row], f"{line} quantity", positive=True)
        free = number(free_quantities[row], f"{line} free quantity", required=False)
        rate = number(rates[row], f"{line} sale rate", positive=True)
        number(discounts[row], f"{line} discount %", required=False, maximum=HUNDRED)
        number(totals[row], f"{line} total")

        if batch.expiry_date and batch.expiry_date < invoice_date:
            fail(f"Pharma Compliance Violation: {name} expired on "
                 f"{batch.expiry_date:%d/%m/%Y} and cannot be sold.")
        if batch.mrp > 0 and rate > batch.mrp:
            fail(f"{name}: sale rate ₹{rate} is above MRP ₹{batch.mrp}.")
        requested[batch_id] += quantity + free
        if product.schedule and product.schedule.requires_prescription:
            rx_products.append(product.name)

    for batch_id, total in requested.items():
        batch = batches[batch_id]
        available = batch.quantity + held[batch_id]
        if total > available:
            fail(f"Insufficient stock for {batch.product.name} (Batch: {batch.batch_number}). "
                 f"Available: {available.normalize():f}, Requested: {total.normalize():f}")

    if is_retail and rx_products:
        if not (post.get('doctor_name') or '').strip() or not (patient_name or customer):
            fail("Prescription drug in bill (" + ', '.join(sorted(set(rx_products)))
                 + "): patient and doctor name are required.")

    amounts = _bill_amounts(post)
    cn_adjusted = number(post.get('cn_adjusted'), "Credit note adjustment", required=False)
    cn_id = (post.get('adjusted_cn_id') or '').strip()
    if cn_id in ('undefined', 'null'):
        cn_id = ''
    if not invoice:
        if cn_id:
            note = SalesReturn.objects.select_for_update().filter(
                id=record_id(cn_id, "credit note")).first()
            if not note or not customer or note.customer_id != customer.id:
                fail("This credit note does not belong to the selected customer.")
            if note.is_adjusted:
                fail("This credit note has already been adjusted.")
            if cn_adjusted > note.net_amount:
                fail(f"Adjustment cannot exceed the credit note value ₹{note.net_amount}.")
        elif cn_adjusted > 0:
            fail("Select the credit note that is being adjusted.")
    return {'invoice_date': invoice_date, 'cn_adjusted': cn_adjusted, **amounts}


def move_stock(batch_id, quantity):
    """Add (or, with a negative value, remove) stock without overwriting other lines."""
    from wholesaleApp.models.purchase import ProductBatch
    ProductBatch.objects.filter(pk=batch_id).update(quantity=F('quantity') + quantity)


# ---------------------------------------------------------------- sales return

def validate_sales_return(post, customer):
    from wholesaleApp.models.purchase import ProductBatch
    from wholesaleApp.models.sales import SalesInvoiceItem, SalesReturn, SalesReturnItem

    return_number = (post.get('return_number') or '').strip()
    if not return_number:
        fail("Return number is required.")
    if SalesReturn.objects.filter(return_number__iexact=return_number).exists():
        fail(f"Return number '{return_number}' already exists.")
    date_value(post.get('return_date'), "Return date")
    _bill_amounts(post, ('gross_amount', 'gst_amount', 'net_amount'))

    product_ids = post.getlist('product[]')
    batch_ids = post.getlist('batch[]')
    rates = post.getlist('sale_rate[]')
    quantities = post.getlist('quantity[]')
    totals = post.getlist('total_amount[]')
    _same_length(product_ids, batch_ids, rates, quantities, totals)

    returning = defaultdict(lambda: ZERO)
    batches = {}
    for row in range(len(product_ids)):
        line = f"Line {row + 1}"
        batch_id = record_id(batch_ids[row], "batch")
        batch = ProductBatch.objects.select_for_update().select_related('product').filter(id=batch_id).first()
        if not batch or batch.product_id != record_id(product_ids[row], "product"):
            fail(f"{line}: batch does not belong to the selected product.")
        batches[batch_id] = batch
        quantity = number(quantities[row], f"{line} quantity", positive=True, whole=True)
        rate = number(rates[row], f"{line} rate")
        number(totals[row], f"{line} total")
        if batch.mrp > 0 and rate > batch.mrp:
            fail(f"{line}: return rate ₹{rate} is above MRP ₹{batch.mrp}.")
        returning[batch_id] += quantity

    for batch_id, quantity in returning.items():
        batch = batches[batch_id]
        sold = SalesInvoiceItem.objects.filter(
            sales_invoice__customer=customer, batch_id=batch_id,
        ).aggregate(total=Sum(F('quantity') + F('free_quantity')))['total'] or ZERO
        returned = SalesReturnItem.objects.filter(
            sales_return__customer=customer, batch_id=batch_id,
        ).aggregate(total=Sum('quantity'))['total'] or ZERO
        allowed = max(ZERO, Decimal(sold) - Decimal(returned))
        if quantity > allowed:
            fail(f"{batch.product.name} (Batch: {batch.batch_number}): {customer.name} can return "
                 f"at most {allowed.normalize():f} (sold minus already returned).")


# ---------------------------------------------------------------- purchase

def validate_purchase(post, *, entry=None):
    """Validate a supplier bill. Pass ``entry`` when an existing bill is edited."""
    from wholesaleApp.models.products import ProductMaster
    from wholesaleApp.models.purchase import ProductBatch
    from wholesaleApp.models.supplier import SupplierMaster

    if not SupplierMaster.objects.filter(
            id=record_id(post.get('supplier'), "supplier"), is_deleted=False).exists():
        fail("Please select a valid supplier.")
    invoice_date = date_value(post.get('invoice_date'), "Invoice date")
    if (post.get('payment_type') or 'Credit') not in ('Cash', 'Credit'):
        fail("Please select a valid payment type.")
    _bill_amounts(post)

    product_ids = post.getlist('product[]')
    batch_numbers = post.getlist('batch_number[]')
    expiries = post.getlist('expiry_date[]')
    mrps = post.getlist('mrp[]')
    purchase_rates = post.getlist('purchase_rate[]')
    sale_rates = post.getlist('sale_rate[]')
    quantities = post.getlist('quantity[]')
    free_quantities = post.getlist('free_quantity[]')
    discounts = post.getlist('discount_percentage[]')
    totals = post.getlist('total_amount[]')
    _same_length(product_ids, batch_numbers, expiries, mrps, purchase_rates, sale_rates,
                 quantities, free_quantities, discounts, totals)
    wholesale_rates = post.getlist('wholesale_rate[]')
    rate_cs = post.getlist('rate_c[]')
    units = post.getlist('purchase_unit[]')
    free_units = post.getlist('free_unit[]')

    old_items = list(entry.items.all()) if entry else []
    replaced = {(i.product_id, i.batch_number.upper(), i.expiry_date) for i in old_items}
    expiry_in_bill = {}
    incoming = defaultdict(lambda: ZERO)

    for row in range(len(product_ids)):
        line = f"Line {row + 1}"
        product = ProductMaster.objects.filter(
            id=record_id(product_ids[row], "product"), is_deleted=False).first()
        if not product:
            fail(f"{line}: please select a valid product.")
        line = f"Line {row + 1} ({product.name})"
        batch_number = batch_numbers[row].strip()
        if not batch_number:
            fail(f"{line}: batch number is required.")
        expiry = date_value(expiries[row], f"{line}: expiry date", allow_future=True)
        if expiry <= invoice_date:
            fail(f"{line}: batch {batch_number} is already expired ({expiry:%m/%y}).")

        mrp = number(mrps[row], f"{line} MRP", positive=True)
        purchase_rate = number(purchase_rates[row], f"{line} purchase rate")
        prices = [
            ('purchase rate', purchase_rate),
            ('sale rate', number(sale_rates[row], f"{line} sale rate", positive=True)),
        ]
        for label, values in (('wholesale rate', wholesale_rates), ('rate C', rate_cs)):
            raw = values[row] if row < len(values) else ''
            prices.append((label, number(raw, f"{line} {label}", required=False)))
        for label, price in prices:
            if price > mrp:
                fail(f"{line}: {label} ₹{price} is above MRP ₹{mrp}.")

        quantity = number(quantities[row], f"{line} quantity", positive=True, whole=True)
        free = number(free_quantities[row], f"{line} free quantity", required=False, whole=True)
        number(discounts[row], f"{line} discount %", required=False, maximum=HUNDRED)
        number(totals[row], f"{line} total")

        # One batch number of a product can have only one expiry date.
        key = (product.id, batch_number.upper())
        if expiry_in_bill.setdefault(key, expiry) != expiry:
            fail(f"{line}: batch {batch_number} is entered with two different expiry dates.")
        others = ProductBatch.objects.filter(
            product=product, batch_number__iexact=batch_number, quantity__gt=0,
        ).exclude(expiry_date=expiry)
        for other in others:
            if (product.id, batch_number.upper(), other.expiry_date) not in replaced:
                fail(f"{line}: batch {batch_number} is already in stock with expiry "
                     f"{other.expiry_date:%m/%y}. Check the expiry date.")

        strips = max(1, int(product.strips_per_box or 1))
        unit = (units[row] if row < len(units) else 'STRIP').upper()
        free_unit = (free_units[row] if row < len(free_units) else unit).upper()
        stock_row = (product.id, batch_number, expiry, mrp, purchase_rate, prices[1][1])
        incoming[stock_row] += (
            quantity * (strips if unit == 'BOX' else 1) + free * (strips if free_unit == 'BOX' else 1))

    if old_items:
        check_purchase_reversal(old_items, incoming)


def check_purchase_reversal(items, incoming=None):
    """Stock that has already been sold cannot be taken out of a purchase.

    A stock row is identified by batch, expiry and rates, so changing any of
    these on a partly sold batch also counts as taking the stock out.
    """
    from wholesaleApp.models.purchase import ProductBatch

    incoming = incoming or {}
    removed = defaultdict(lambda: ZERO)
    names = {}
    for item in items:
        key = (item.product_id, item.batch_number, item.expiry_date,
               item.mrp, item.purchase_rate, item.sale_rate)
        removed[key] += item.stock_quantity or Decimal(item.quantity + item.free_quantity)
        names[key] = item.product.name
    for key, quantity in removed.items():
        product_id, batch_number, expiry, mrp, purchase_rate, sale_rate = key
        stock = ProductBatch.objects.filter(
            product_id=product_id, batch_number=batch_number, expiry_date=expiry,
            mrp=mrp, purchase_rate=purchase_rate, sale_rate=sale_rate,
        ).aggregate(total=Sum('quantity'))['total']
        if stock is None:
            continue
        shortfall = quantity - incoming.get(key, ZERO) - stock
        if shortfall > 0:
            fail(f"{names[key]} (Batch: {batch_number}): {shortfall.normalize():f} from this purchase "
                 f"is already sold or returned, so its quantity, rates or expiry cannot be reduced or changed.")


def validate_purchase_return(post):
    from wholesaleApp.models.purchase import ProductBatch, PurchaseReturn

    record_id(post.get('supplier'), "supplier")
    return_number = (post.get('return_number') or '').strip()
    if not return_number:
        fail("Return number is required.")
    if PurchaseReturn.objects.filter(return_number__iexact=return_number).exists():
        fail(f"Return number '{return_number}' already exists.")
    date_value(post.get('return_date'), "Return date")

    product_ids = post.getlist('product[]')
    batch_numbers = post.getlist('batch_number[]')
    batch_ids = post.getlist('batch_id[]')
    rates = post.getlist('purchase_rate[]')
    quantities = post.getlist('quantity[]')

    returning = defaultdict(lambda: ZERO)
    batches = {}
    for row, product_id in enumerate(product_ids):
        if not product_id:
            continue
        line = f"Line {row + 1}"
        quantity = number(quantities[row] if row < len(quantities) else '',
                          f"{line} quantity", required=False, whole=True)
        if quantity == 0:
            continue
        number(rates[row] if row < len(rates) else '', f"{line} purchase rate", required=False)
        product_id = record_id(product_id, "product")
        stock = ProductBatch.objects.select_for_update().select_related('product').filter(product_id=product_id)
        batch_id = batch_ids[row].strip() if row < len(batch_ids) else ''
        if batch_id:
            batch = stock.filter(id=record_id(batch_id, "batch")).first()
        else:
            batch = stock.filter(batch_number=batch_numbers[row] if row < len(batch_numbers) else '').first()
        if not batch:
            fail(f"{line}: this batch is not in your stock.")
        batches[batch.id] = batch
        returning[batch.id] += quantity

    if not returning:
        fail("Add at least one product with a return quantity.")
    for batch_id, quantity in returning.items():
        batch = batches[batch_id]
        if quantity > batch.quantity:
            fail(f"Pharma Rule Violation: Cannot return {quantity.normalize():f} of {batch.product.name} "
                 f"(Batch: {batch.batch_number}). Stock is only {batch.quantity.normalize():f}.")


def validate_purchase_order(post):
    record_id(post.get('supplier'), "supplier")
    date_value(post.get('po_date'), "PO date")
    if not (post.get('po_number') or '').strip():
        fail("PO number is required.")
    product_ids = post.getlist('product[]')
    quantities = post.getlist('quantity[]')
    rates = post.getlist('expected_rate[]')
    _same_length(product_ids, quantities, rates)
    for row in range(len(product_ids)):
        record_id(product_ids[row], "product")
        number(quantities[row], f"Line {row + 1} quantity", positive=True, whole=True)
        number(rates[row], f"Line {row + 1} expected rate")


def validate_batch_update(data, batch):
    """Check the JSON payload of the batch edit API."""
    prices = {'mrp': batch.mrp, 'purchase_rate': batch.purchase_rate, 'sale_rate': batch.sale_rate,
              'wholesale_rate': batch.wholesale_rate, 'rate_c': batch.rate_c}
    changed = False
    for field in prices:
        if field in data:
            value = number(data[field], field.replace('_', ' ').title(),
                           required=field in ('mrp', 'sale_rate'),
                           positive=field in ('mrp', 'sale_rate'))
            changed = changed or value != prices[field]
            prices[field] = value
    if changed:
        mrp = prices.pop('mrp')
        for field, value in prices.items():
            if mrp > 0 and value > mrp:
                fail(f"{field.replace('_', ' ').title()} ₹{value} is above MRP ₹{mrp}.")


# ---------------------------------------------------------------- payments

def validate_payment(post, *, customer=None):
    date_value(post.get('payment_date'), "Payment date")
    amount = number(post.get('amount'), "Amount", positive=True)
    if (post.get('payment_mode') or 'Cash') not in ('Cash', 'Bank', 'UPI', 'Cheque'):
        fail("Please select a valid payment mode.")
    invoice_id = (post.get('invoice') or '').strip()
    if invoice_id and customer:
        from wholesaleApp.models.sales import SalesInvoice
        if not SalesInvoice.objects.filter(
                id=record_id(invoice_id, "invoice"), customer=customer).exists():
            fail("The selected invoice does not belong to this customer.")
    return amount


# ---------------------------------------------------------------- masters
# On edit, format rules apply only to values the user changed, so that older
# records with imperfect data can still be saved.

def _changed(post, field, instance, attribute=None):
    value = (post.get(field) or '').strip()
    if instance is None:
        return value
    old = str(getattr(instance, attribute or field) or '').strip()
    return value if value.upper() != old.upper() else ''


def clean_mobile(value, label="Mobile number"):
    digits = re.sub(r'[\s\-()]', '', value)
    digits = re.sub(r'^(\+91|91(?=\d{10}$)|0(?=\d{10}$))', '', digits)
    if not (digits.isdigit() and len(digits) == 10):
        fail(f"{label} must be a 10 digit number.")
    return digits


def _validate_party(post, instance, label):
    """Fields shared by customer and supplier masters."""
    if not (post.get('name') or '').strip():
        fail(f"{label} name is required.")
    if not (post.get('mobile') or '').strip():
        fail("Mobile number is required.")
    for field, title in (('mobile', "Mobile number"), ('alternate_mobile', "Alternate mobile")):
        value = _changed(post, field, instance)
        if value:
            clean_mobile(value, title)
    gstin = _changed(post, 'gstin', instance)
    if gstin and not GSTIN_RE.match(gstin.upper()):
        fail("GSTIN is not valid. Example format: 27ABCDE1234F1Z5.")
    email = _changed(post, 'email', instance)
    if email:
        try:
            validate_email(email)
        except ValidationError:
            fail("Email address is not valid.")
    pincode = _changed(post, 'pincode', instance)
    if pincode and not PINCODE_RE.match(pincode):
        fail("Pincode must be 6 digits.")
    number(post.get('opening_balance'), "Opening balance", required=False, minimum=None)
    number(post.get('credit_limit'), "Credit limit", required=False)
    number(post.get('credit_days'), "Credit days", required=False, whole=True, maximum=Decimal('3650'))


def validate_customer(post, customer=None):
    from wholesaleApp.models.customers import CustomerMaster

    _validate_party(post, customer, "Customer")
    if not (post.get('dl_number_1') or '').strip():
        fail("Drug Licence Number is required for every customer.")
    if (post.get('customer_type') or 'Retailer') not in dict(CustomerMaster.CUSTOMER_TYPE_CHOICES):
        fail("Please select a valid customer type.")
    record_id(post.get('area'), "area")
    mobile = _changed(post, 'mobile', customer)
    if mobile:
        others = CustomerMaster.objects.filter(mobile=mobile)
        if customer:
            others = others.exclude(pk=customer.pk)
        if others.exists():
            fail("A customer with this mobile number already exists.")


def validate_supplier(post, supplier=None):
    from wholesaleApp.models.supplier import SupplierMaster

    _validate_party(post, supplier, "Supplier")
    mobile = _changed(post, 'mobile', supplier)
    # Create has its own duplicate handling (used by the quick-add popup).
    if supplier and mobile and SupplierMaster.objects.filter(mobile=mobile).exclude(pk=supplier.pk).exists():
        fail("A supplier with this mobile number already exists.")


def validate_product(post, product=None):
    from wholesaleApp.models.products import ProductMaster

    def effective(field, attribute):
        value = (post.get(field) or '').strip()
        return value or str(getattr(product, attribute, '') or '')

    name = effective('name', 'name')
    company = effective('company', 'company_id')
    pack = effective('pack_size', 'pack_size')
    if not name:
        fail("Product name is required.")
    record_id(company, "company")
    if not pack:
        fail("Pack size is required.")

    identity_changed = product is None or (
        name.lower(), company, pack.lower()
    ) != (product.name.lower(), str(product.company_id), (product.pack_size or '').lower())
    if identity_changed:
        twins = ProductMaster.objects.filter(
            name__iexact=name, company_id=company, pack_size__iexact=pack, is_deleted=False)
        if product:
            twins = twins.exclude(pk=product.pk)
        if twins.exists():
            fail(f"'{name}' ({pack}) already exists for this company.")

    for field, title, minimum in (('units_per_strip', "Units per strip", 1),
                                  ('strips_per_box', "Strips per box", 1),
                                  ('min_stock', "Minimum stock", 0),
                                  ('scheme_qty', "Scheme quantity", 0),
                                  ('scheme_free', "Scheme free quantity", 0)):
        number(post.get(field), title, required=False, whole=True,
               minimum=None if not (post.get(field) or '').strip() else Decimal(minimum),
               maximum=Decimal('100000'))
    number(post.get('gst_rate'), "GST rate", required=False, maximum=HUNDRED)
    hsn = _changed(post, 'hsn_code', product)
    if hsn and not HSN_RE.match(hsn):
        fail("HSN code must be 4 to 8 digits.")
