from django.core.exceptions import ValidationError
from wholesaleApp.utils.validators import message_of, move_stock, record_id, validate_sale, validate_sales_return
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import transaction
from django.db.models import Sum, Q, DecimalField
from django.db.models.functions import Coalesce
from django.http import JsonResponse
from decimal import Decimal
import datetime
from wholesaleApp.models import (
    CustomerMaster,
    AreaMaster,
    ProductMaster,
    ProductBatch,
    SalesInvoice,
    SalesInvoiceItem
)


def _normalize_optional_posted_id(value):
    value = (value or '').strip()
    if value.lower() in {'undefined', 'null', 'none'}:
        return ''
    return value


# ==================== AJAX API ENDPOINTS ====================
@login_required
def get_product_batches(request, pk):
    """API endpoint to get active batches for a selected product in FEFO order."""
    from django.core.cache import cache
    from django.utils import timezone
    from wholesaleApp.utils.list_helpers import make_cache_key
    today = timezone.now().date()
    include_all = request.GET.get('all') == 'true'
    cache_key = make_cache_key('product_batches', getattr(request, 'tenant', None).id if getattr(request, 'tenant', None) else None, {
        'product_id': pk,
        'include_all': include_all,
        'date': today.strftime('%Y%m%d'),
    })
    # Redis is optional; the product batch API must work when the cache
    # server is restarting or temporarily unavailable.
    try:
        data = cache.get(cache_key)
    except Exception:
        data = None

    if data is None:
        if include_all:
            batches = ProductBatch.objects.filter(product_id=pk).select_related('product').order_by('expiry_date')
        else:
            batches = ProductBatch.objects.filter(product_id=pk, quantity__gt=0).select_related('product').order_by('expiry_date')
        data = []
        for b in batches:
            exp_mask = b.expiry_date.strftime('%m/%y') if b.expiry_date else ''
            exp_real = b.expiry_date.strftime('%Y-%m-%d') if b.expiry_date else ''
            is_expired = bool(b.expiry_date and b.expiry_date < today)
            data.append({
                'id': b.id,
                'batch_number': b.batch_number,
                'expiry_mask': exp_mask,
                'expiry_real': exp_real,
                'mrp': float(b.mrp),
                'purchase_rate': float(b.purchase_rate),
                'sale_rate': float(b.sale_rate),
                'wholesale_rate': float(b.wholesale_rate),
                'rate_c': float(getattr(b, 'rate_c', 0.0) or 0.0),
                'quantity': float(b.quantity),
                'units_per_strip': b.product.units_per_strip,
                'is_expired': is_expired
            })
        try:
            cache.set(cache_key, data, timeout=60)
        except Exception:
            pass
    return JsonResponse(data, safe=False)


@login_required
def get_customer_product_sales_history(request, customer_id, product_id):
    """API endpoint to get past sales invoice history for a given customer and product."""
    from django.core.cache import cache
    from wholesaleApp.utils.list_helpers import make_cache_key
    tenant = getattr(request, 'tenant', None)
    tenant_id = tenant.id if tenant else None
    cache_key = make_cache_key('cust_prod_history', tenant_id, {
        'customer_id': customer_id,
        'product_id': product_id,
    })
    try:
        cached_data = cache.get(cache_key)
    except Exception:
        cached_data = None
    if cached_data is not None:
        return JsonResponse(cached_data, safe=False)

    from wholesaleApp.models import SalesInvoiceItem
    items = SalesInvoiceItem.objects.filter(
        sales_invoice__customer_id=customer_id,
        product_id=product_id
    ).select_related('sales_invoice', 'batch').order_by('-sales_invoice__invoice_date', '-id')[:10]
    
    data = []
    for item in items:
        data.append({
            'invoice_number': item.sales_invoice.invoice_number,
            'invoice_date': item.sales_invoice.invoice_date.strftime('%d/%m/%Y'),
            'batch_id': item.batch.id,
            'batch_number': item.batch.batch_number,
            'expiry_mask': item.batch.expiry_date.strftime('%m/%y') if item.batch.expiry_date else 'N/A',
            'quantity': float(item.quantity),
            'free_quantity': float(item.free_quantity),
            'sale_rate': float(item.sale_rate),
            'discount_percentage': float(item.discount_percentage),
            'total_amount': float(item.total_amount)
        })
    try:
        cache.set(cache_key, data, timeout=60)
    except Exception:
        pass
    return JsonResponse(data, safe=False)


@login_required
def get_product_sales_history(request, product_id):
    """Return the five most recent customers and rates for a product."""
    from django.core.cache import cache
    from wholesaleApp.utils.list_helpers import make_cache_key
    tenant = getattr(request, 'tenant', None)
    tenant_id = tenant.id if tenant else 0
    cache_key = make_cache_key('prod_sales_history', tenant_id, {'product_id': product_id})
    # Redis/cache is an optimization only. If Redis restarts or drops a
    # connection, sales history must still load from the database.
    try:
        cached_data = cache.get(cache_key)
    except Exception:
        cached_data = None

    if cached_data is not None:
        return JsonResponse(cached_data, safe=False)

    items = SalesInvoiceItem.unfiltered_objects.filter(
        product_id=product_id,
        tenant=tenant
    ).select_related('product', 'batch', 'sales_invoice', 'sales_invoice__customer').order_by(
        '-sales_invoice__invoice_date', '-id'
    )[:5] if tenant else SalesInvoiceItem.unfiltered_objects.none()

    data = []
    for item in items:
        invoice = item.sales_invoice
        customer = invoice.customer
        data.append({
            'customer_name': customer.name if customer else (invoice.patient_name or 'Walk-in Customer'),
            'product_name': item.product.name,
            'invoice_number': invoice.invoice_number,
            'invoice_date': invoice.invoice_date.strftime('%d/%m/%Y'),
            'quantity': float(item.quantity),
            'batch_number': item.batch.batch_number,
            'sale_rate': float(item.sale_rate),
            'mrp': float(item.batch.mrp),
            'discount_percentage': float(item.discount_percentage),
            'total_amount': float(item.total_amount)
        })

    try:
        cache.set(cache_key, data, timeout=60)
    except Exception:
        # Do not fail the API response when Redis is temporarily unavailable.
        pass
    return JsonResponse(data, safe=False)


@login_required
def get_customer_credit_notes(request, customer_id):
    """API endpoint to get active/unadjusted Credit Notes (Sales Returns) for a customer."""
    from django.core.cache import cache
    from wholesaleApp.utils.list_helpers import make_cache_key
    tenant = getattr(request, 'tenant', None)
    tenant_id = tenant.id if tenant else None
    cache_key = make_cache_key('cust_credit_notes', tenant_id, {'customer_id': customer_id})
    cached_data = cache.get(cache_key)
    if cached_data is not None:
        return JsonResponse(cached_data, safe=False)

    from wholesaleApp.models import SalesReturn
    returns = SalesReturn.objects.filter(
        customer_id=customer_id,
        is_adjusted=False
    ).order_by('-return_date', '-id')
    
    data = []
    for r in returns:
        data.append({
            'id': r.id,
            'return_number': r.return_number,
            'return_date': r.return_date.strftime('%d/%m/%Y'),
            'net_amount': float(r.net_amount),
            'remarks': r.remarks or ''
        })
    cache.set(cache_key, data, timeout=60)
    return JsonResponse(data, safe=False)


# ==================== SALES BILLING VIEWS ====================
@login_required
def invoice_list(request):
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context
    from wholesaleApp.utils.list_helpers import paginate_queryset, invalidate_list_cache
    from django.db.models import Q, Sum

    if not (has_feature_access(request.user, 'sales_view') or has_feature_access(request.user, 'sales_reprint')):
        messages.error(request, "Access Denied: You do not have permission to view Sales Invoices.")
        return redirect('home')

    # Query Parameters
    q = request.GET.get('q', '').strip()
    from_date = request.GET.get('from_date', '').strip()
    to_date = request.GET.get('to_date', '').strip()
    payment_type = request.GET.get('payment_type', '').strip()
    bill_type = request.GET.get('bill_type', '').strip()
    customer_id = request.GET.get('customer', '').strip()

    # Base Queryset
    invoices = SalesInvoice.objects.all().select_related('customer', 'created_by')

    # Search filter
    if q:
        invoices = invoices.filter(
            Q(invoice_number__icontains=q) |
            Q(customer__name__icontains=q) |
            Q(patient_name__icontains=q) |
            Q(doctor_name__icontains=q) |
            Q(patient_mobile__icontains=q)
        )

    # Date Range filter
    if from_date:
        invoices = invoices.filter(invoice_date__gte=from_date)
    if to_date:
        invoices = invoices.filter(invoice_date__lte=to_date)

    # Payment Type filter
    if payment_type in ['Cash', 'Credit']:
        invoices = invoices.filter(payment_type=payment_type)

    # Bill Type (Retail vs Wholesale)
    if bill_type == 'Retail':
        invoices = invoices.filter(is_retail=True)
    elif bill_type == 'Wholesale':
        invoices = invoices.filter(is_retail=False)

    # Customer filter
    if customer_id and customer_id.isdigit():
        invoices = invoices.filter(customer_id=int(customer_id))

    # Aggregates across filtered dataset
    summary = invoices.aggregate(
        total_gross=Sum('gross_amount'),
        total_discount=Sum('discount_amount'),
        total_gst=Sum('gst_amount'),
        total_net=Sum('net_amount'),
    )

    # Sorting
    invoices = invoices.order_by('-invoice_date', '-id')

    # Pagination
    page_data = paginate_queryset(request, invoices, default_per_page=25)

    # Filter Customers dropdown list
    filter_customers = CustomerMaster.objects.filter(is_deleted=False).only('id', 'name').order_by('name')

    print_invoice_id = request.session.pop('print_invoice_id', None)
    context = {
        'page_obj': page_data['page_obj'],
        'paginator': page_data['paginator'],
        'extra_query': page_data['extra_query'],
        'per_page': page_data['per_page'],
        'total_count': page_data['total_count'],
        'summary': summary,
        'filter_customers': filter_customers,
        'q': q,
        'from_date': from_date,
        'to_date': to_date,
        'payment_type': payment_type,
        'bill_type': bill_type,
        'customer_id': customer_id,
        'page_title': 'Sales Invoices (Retail Bills)',
        'user_perms': get_user_permissions_context(request.user),
        'print_invoice_id': print_invoice_id
    }
    return render(request, 'sale/invoice_list.html', context)

@login_required
@transaction.atomic
def invoice_create(request):
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context
    if not has_feature_access(request.user, 'sales_create'):
        messages.error(request, "Access Denied: You do not have permission to create Sale Bills.")
        return redirect('home')
        
    customers = CustomerMaster.objects.filter(status=True, is_deleted=False).select_related('area', 'subarea')
    products = ProductMaster.objects.filter(status=True, is_deleted=False).annotate(
        annotated_stock=Coalesce(
            Sum('batches__quantity', filter=Q(batches__quantity__gt=0)),
            Decimal('0'),
            output_field=DecimalField()
        )
    ).prefetch_related('batches').order_by('name')
    
    if request.method == 'POST':
        is_retail = request.POST.get('is_retail') in ('true', '1', 'on')
        customer_id = _normalize_optional_posted_id(request.POST.get('customer'))
            
        patient_name = request.POST.get('patient_name', '').strip() or None
        patient_mobile = request.POST.get('patient_mobile', '').strip() or None
        doctor_name = request.POST.get('doctor_name', '').strip() or None
        
        invoice_date = request.POST.get('invoice_date')
        from wholesaleApp.models.financial_year import is_date_in_closed_fy
        if is_date_in_closed_fy(invoice_date):
            messages.error(request, "Action Denied: The selected invoice date falls within a closed Financial Year.")
            return redirect('invoice_create')
        payment_type = request.POST.get('payment_type', 'Cash')
        if customer_id:
            if not customer_id.isdigit():
                messages.error(request, "Please select a valid customer.")
                return redirect('invoice_create')
            customer = get_object_or_404(CustomerMaster, id=int(customer_id), is_deleted=False)
            if not (customer.dl_number_1 or '').strip():
                messages.error(request, 'Customer Drug Licence Number is required before making a sale.')
                return redirect('invoice_create')
        elif not is_retail:
            messages.error(request, "Please select a customer for a wholesale invoice.")
            return redirect('invoice_create')
        customer_id = customer_id or None
        try:
            checked = validate_sale(request.POST, is_retail=is_retail,
                                    customer=customer if customer_id else None)
        except ValidationError as error:
            messages.error(request, message_of(error))
            return redirect('invoice_create')
        gross_amount = Decimal(request.POST.get('gross_amount', 0))
        discount_amount = Decimal(request.POST.get('discount_amount', 0))
        gst_amount = Decimal(request.POST.get('gst_amount', 0))
        net_amount = Decimal(request.POST.get('net_amount', 0))
        eway_bill = request.POST.get('eway_bill', '').strip() or None
        mr_id = _normalize_optional_posted_id(request.POST.get('mr'))
        mr = None
        if mr_id:
            if not mr_id.isdigit():
                messages.error(request, "Please select a valid medical representative.")
                return redirect('invoice_create')
            from wholesaleApp.models.products import MedicalRepresentative
            mr = MedicalRepresentative.objects.filter(id=int(mr_id), status=True, is_deleted=False).first()
        
        # Extract item arrays
        product_ids = request.POST.getlist('product[]')
        batch_ids = request.POST.getlist('batch[]')
        sale_rates = request.POST.getlist('sale_rate[]')
        quantities = request.POST.getlist('quantity[]')
        free_quantities = request.POST.getlist('free_quantity[]')
        discounts = request.POST.getlist('discount_percentage[]')
        totals = request.POST.getlist('total_amount[]')

        line_arrays = (
            product_ids, batch_ids, sale_rates, quantities,
            free_quantities, discounts, totals,
        )
        if not product_ids or any(len(values) != len(product_ids) for values in line_arrays):
            messages.error(request, "Add at least one complete product line before saving the invoice.")
            return redirect('invoice_create')
        if any(not value.isdigit() for value in product_ids + batch_ids):
            messages.error(request, "A product or batch selection is invalid. Please select them again.")
            return redirect('invoice_create')

        adjusted_cn_id = _normalize_optional_posted_id(request.POST.get('adjusted_cn_id'))
        if adjusted_cn_id and not adjusted_cn_id.isdigit():
            messages.error(request, "Please select a valid credit note.")
            return redirect('invoice_create')

        # Parse invoice_date to datetime.date object for calculations
        if isinstance(invoice_date, str):
            parsed_date = datetime.datetime.strptime(invoice_date, '%Y-%m-%d').date()
        else:
            parsed_date = invoice_date

        # Generate Invoice Number (I-[tenant_id][FY]-0001) for GST compliance
        from wholesaleApp.models.tenant import get_current_tenant, Tenant
        tenant = get_current_tenant()
        if not tenant:
            tenant = Tenant.objects.filter(is_active=True).first()
        
        if parsed_date.month < 4:
            fy_start_year = parsed_date.year - 1
        else:
            fy_start_year = parsed_date.year
        fy_end_year = fy_start_year + 1
        
        start_yy = str(fy_start_year)[-2:]
        end_yy = str(fy_end_year)[-2:]
        fy_str = f"{start_yy}{end_yy}"
        
        tenant_id_val = tenant.id if tenant else 1
        prefix = f"I-{tenant_id_val}{fy_str}-"
        
        fy_start_date = datetime.date(fy_start_year, 4, 1)
        fy_end_date = datetime.date(fy_end_year, 3, 31)
        
        # Count existing invoices for this tenant within the same financial year
        count = SalesInvoice.objects.filter(
            tenant=tenant,
            invoice_date__range=[fy_start_date, fy_end_date]
        ).count()
        next_id = count + 1
        
        while True:
            invoice_number = f"{prefix}{next_id:04d}"
            # Invoice numbers must be unique across all SaaS tenants.
            if not SalesInvoice.unfiltered_objects.filter(invoice_number=invoice_number).exists():
                break
            next_id += 1
        
        cn_adjusted = checked['cn_adjusted']
        from wholesaleApp.utils.gst import gst_state_code
        
        # 2. Create Sales Invoice
        invoice = SalesInvoice.objects.create(
            invoice_number=invoice_number,
            customer_id=customer_id,
            patient_name=patient_name,
            patient_mobile=patient_mobile,
            doctor_name=doctor_name,
            invoice_date=invoice_date,
            payment_type=payment_type,
            gross_amount=gross_amount,
            discount_amount=discount_amount,
            gst_amount=gst_amount,
            cn_adjusted=cn_adjusted,
            net_amount=net_amount,
            supplier_gstin_snapshot=getattr(tenant, 'gstin', '') or '',
            customer_gstin_snapshot=(customer.gstin or '') if customer_id else '',
            supplier_state_code_snapshot=getattr(tenant, 'state_code', '') or '',
            recipient_state_code_snapshot=(gst_state_code(gstin=customer.gstin, state_name=customer.state) or '') if customer_id else '',
            eway_bill=eway_bill,
            mr=mr,
            is_retail=is_retail,
            created_by=request.user if request.user.is_authenticated else None
        )
        
        if adjusted_cn_id:
            from wholesaleApp.models import SalesReturn
            SalesReturn.objects.filter(id=int(adjusted_cn_id), is_adjusted=False).update(is_adjusted=True, adjusted_invoice=invoice)
        
        # 3. Create items and deduct stock
        for i in range(len(product_ids)):
            prod_id = product_ids[i]
            batch_id = batch_ids[i]
            s_rate = Decimal(sale_rates[i])
            qty = Decimal(quantities[i])
            free_qty = Decimal(free_quantities[i]) if free_quantities[i] else Decimal('0.0000')
            disc_pct = Decimal(discounts[i]) if discounts[i] else Decimal('0.00')
            total_val = Decimal(totals[i])
            
            batch = ProductBatch.objects.get(id=batch_id)
            total_requested = qty + free_qty
            
            # Create Sales Invoice Item
            SalesInvoiceItem.objects.create(
                sales_invoice=invoice,
                product_id=prod_id,
                batch=batch,
                quantity=qty,
                free_quantity=free_qty,
                sale_rate=s_rate,
                discount_percentage=disc_pct,
                total_amount=total_val,
                gst_rate_snapshot=ProductMaster.objects.get(pk=prod_id).gst_rate,
                is_retail=is_retail
            )
            
            # Deduct Batch Inventory stock
            move_stock(batch.pk, -total_requested)
            
        # 4. Update Customer Outstanding Balance (Accounts Receivable)
        if payment_type == 'Credit' and customer_id:
            customer = CustomerMaster.objects.get(id=customer_id)
            customer.opening_balance += invoice.net_amount
            customer.save()
        
        # 5. Trigger email notification to the customer (retailer)
        from wholesaleApp.utils.email_utils import send_invoice_email_async
        send_invoice_email_async(invoice)

        # Invalidate Sales Invoices list cache
        from wholesaleApp.utils.list_helpers import invalidate_list_cache
        invalidate_list_cache('sales_invoices')
        invalidate_list_cache('product_batches')
        invalidate_list_cache('cust_prod_history')
        invalidate_list_cache('prod_sales_history')
        invalidate_list_cache('cust_outstanding_inv')
        
        messages.success(request, f"Sales Invoice {invoice_number} saved successfully.")
        request.session['print_invoice_id'] = invoice.id
        return redirect(f"/sales/invoice/create/?saved_id={invoice.id}")
        
    saved_invoice = None
    saved_id = request.GET.get('saved_id')
    if saved_id:
        saved_invoice = SalesInvoice.objects.filter(id=saved_id).select_related('customer').first()

    areas = AreaMaster.objects.filter(is_active=True).prefetch_related('subareas').order_by('city')
    from wholesaleApp.models.products import MedicalRepresentative
    mrs = MedicalRepresentative.objects.filter(status=True, is_deleted=False).select_related('company')
    context = {
        'customers': customers,
        'products': products,
        'areas': areas,
        'mrs': mrs,
        'page_title': 'Create Sales Invoice (Bill)',
        'saved_invoice': saved_invoice,
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'sale/invoice_form.html', context)


def get_product_last_purchase_rate(request, pk):
    """API endpoint to get the actual last purchase rate and detailed past purchase history for a selected product."""
    from wholesaleApp.views.security_helpers import has_feature_access
    if not (has_feature_access(request.user, 'view_margins') or has_feature_access(request.user, 'purchase_list') or has_feature_access(request.user, 'purchase_create')):
        return JsonResponse({'error': 'Permission Denied'}, status=403)

    from wholesaleApp.models.purchase import PurchaseEntryItem, ProductBatch
    
    items = PurchaseEntryItem.objects.filter(product_id=pk).select_related('purchase_entry__supplier').order_by('-purchase_entry__invoice_date', '-id')[:10]
    
    history = []
    last_rate = 0.00
    last_sale_rate = 0.00
    last_wholesale_rate = 0.00
    last_rate_c = 0.00

    if items.exists():
        last_rate = float(items[0].purchase_rate)
        last_sale_rate = float(items[0].sale_rate) if items[0].sale_rate else 0.00
        last_wholesale_rate = float(items[0].wholesale_rate) if items[0].wholesale_rate else 0.00
        last_rate_c = float(items[0].rate_c) if items[0].rate_c else 0.00
        for item in items:
            exp_str = item.expiry_date.strftime('%m/%y') if item.expiry_date else '-'
            date_str = item.purchase_entry.invoice_date.strftime('%d-%m-%Y') if (item.purchase_entry and item.purchase_entry.invoice_date) else '-'
            supp_name = item.purchase_entry.supplier.name if (item.purchase_entry and item.purchase_entry.supplier) else '-'
            inv_no = item.purchase_entry.invoice_number if item.purchase_entry else '-'

            history.append({
                'date': date_str,
                'invoice_number': inv_no,
                'supplier_name': supp_name,
                'batch': item.batch_number or '-',
                'expiry': exp_str,
                'quantity': item.quantity,
                'free_quantity': item.free_quantity,
                'purchase_rate': float(item.purchase_rate),
                'sale_rate': float(item.sale_rate) if item.sale_rate else 0.00,
                'wholesale_rate': float(item.wholesale_rate) if item.wholesale_rate else 0.00,
                'rate_c': float(item.rate_c) if item.rate_c else 0.00,
                'mrp': float(item.mrp),
                'total_amount': float(item.total_amount)
            })
    else:
        batches = ProductBatch.objects.filter(product_id=pk).order_by('-id')[:5]
        if batches.exists():
            last_rate = float(batches[0].purchase_rate)
            last_sale_rate = float(batches[0].sale_rate) if batches[0].sale_rate else 0.00
            last_wholesale_rate = float(batches[0].wholesale_rate) if batches[0].wholesale_rate else 0.00
            last_rate_c = float(batches[0].rate_c) if batches[0].rate_c else 0.00
            for batch in batches:
                exp_str = batch.expiry_date.strftime('%m/%y') if batch.expiry_date else '-'
                history.append({
                    'date': 'Stock Batch',
                    'invoice_number': '-',
                    'supplier_name': '-',
                    'batch': batch.batch_number or '-',
                    'expiry': exp_str,
                    'quantity': batch.quantity,
                    'free_quantity': 0,
                    'purchase_rate': float(batch.purchase_rate),
                    'sale_rate': float(batch.sale_rate) if batch.sale_rate else 0.00,
                    'wholesale_rate': float(batch.wholesale_rate) if batch.wholesale_rate else 0.00,
                    'rate_c': float(batch.rate_c) if batch.rate_c else 0.00,
                    'mrp': float(batch.mrp) if batch.mrp else 0.00,
                    'total_amount': float(batch.purchase_rate * batch.quantity)
                })

    return JsonResponse({
        'product_id': pk,
        'last_purchase_rate': last_rate,
        'last_sale_rate': last_sale_rate,
        'last_wholesale_rate': last_wholesale_rate,
        'last_rate_c': last_rate_c,
        'history': history
    })


def number_to_words(number):
    """Simple helper to convert a number to Indian currency format words."""
    try:
        number = int(round(number))
        if number == 0:
            return "Zero Only"
        
        words = []
        units = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
                 "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
        tens = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]
        
        def helper(n):
            if n < 20:
                return units[n]
            elif n < 100:
                return tens[n // 10] + (" " + units[n % 10] if n % 10 != 0 else "")
            elif n < 1000:
                return units[n // 100] + " Hundred" + (" and " + helper(n % 100) if n % 100 != 0 else "")
            
        # Break into crores, lakhs, thousands, hundreds
        crore = number // 10000000
        number %= 10000000
        lakh = number // 100000
        number %= 100000
        thousand = number // 1000
        number %= 1000
        
        if crore:
            words.append(helper(crore) + " Crore")
        if lakh:
            words.append(helper(lakh) + " Lakh")
        if thousand:
            words.append(helper(thousand) + " Thousand")
        if number:
            words.append(helper(number))
            
        return " ".join(words) + " Only"
    except Exception:
        return ""


@login_required
def invoice_print(request, pk):
    """View to render the printable invoice styled for A4 half-page (A5 landscape)."""
    # Fetch invoice and its print dependencies in a fixed number of queries.
    # This prevents template/view relation lookups from triggering extra queries.
    from django.db.models import Prefetch
    from wholesaleApp.models import SalesInvoiceItem

    invoice = get_object_or_404(
        SalesInvoice.objects.select_related('customer', 'tenant').prefetch_related(
            Prefetch(
                'items',
                queryset=SalesInvoiceItem.objects.select_related('product', 'batch').only(
                    'id', 'sales_invoice_id', 'product_id', 'batch_id',
                    'quantity', 'free_quantity', 'sale_rate',
                    'discount_percentage', 'total_amount', 'is_retail',
                    'product__id', 'product__name', 'product__pack_size',
                    'product__hsn_code', 'product__gst_rate',
                    'product__units_per_strip',
                    'batch__id', 'batch__batch_number', 'batch__expiry_date',
                    'batch__mrp',
                ),
            )
        ),
        id=pk,
    )
    items = invoice.items.all()

    # Identify tenant details to print. Both invoice.tenant and customer
    # are already loaded by select_related above.
    print_tenant = request.tenant or invoice.tenant
    
    # Calculate invoice items breakdown
    item_details = []
    total_taxable_value = 0
    total_gst_calculated = 0
    
    for idx, item in enumerate(items, 1):
        qty = item.quantity
        rate = item.sale_rate
        disc_pct = item.discount_percentage
        gst_pct = item.product.gst_rate
        
        if item.is_retail:
            base_val = qty * (rate / Decimal(item.product.units_per_strip or 1))
        else:
            base_val = qty * rate
        disc_val = base_val * (disc_pct / 100)
        taxable_val = base_val - disc_val
        gst_val = taxable_val * (gst_pct / 100)
        
        total_taxable_value += taxable_val
        total_gst_calculated += gst_val
        
        # Calculate split taxes (CGST and SGST are 50% each of total GST for local sales)
        cgst_pct = gst_pct / 2
        sgst_pct = gst_pct / 2
        cgst_val = gst_val / 2
        sgst_val = gst_val / 2
        
        item_details.append({
            'idx': idx,
            'item': item,
            'product_name': item.product.name,
            'pack_size': item.product.pack_size,
            'hsn_code': item.product.hsn_code,
            'batch_number': item.batch.batch_number,
            'expiry_mask': item.batch.expiry_date.strftime('%m/%y') if item.batch.expiry_date else '—',
            'qty': qty,
            'free_qty': item.free_quantity,
            'mrp': item.batch.mrp,
            'rate': rate,
            'disc_pct': disc_pct,
            'gst_pct': gst_pct,
            'cgst_pct': cgst_pct,
            'sgst_pct': sgst_pct,
            'cgst_val': cgst_val,
            'sgst_val': sgst_val,
            'amount': item.total_amount
        })
        
    net_amount_words = number_to_words(invoice.net_amount)
    total_item_count = len(item_details)
    total_quantity = sum((det['qty'] for det in item_details), Decimal('0.0000'))
    
    # ===== OUTSTANDING BALANCE WITH AGING =====
    outstanding_balance = Decimal('0.00')
    aging_0_30 = Decimal('0.00')
    aging_31_60 = Decimal('0.00')
    aging_61_90 = Decimal('0.00')
    aging_90_plus = Decimal('0.00')
    pending_bills = []
    
    customer = invoice.customer
    if customer and not invoice.is_retail:
        outstanding_balance = customer.opening_balance or Decimal('0.00')
        
        # Fetch all unpaid Credit invoices for this customer to calculate aging
        today = datetime.date.today()
        # Fetch only the three values needed for FIFO aging. Avoid loading
        # full invoice models and unrelated columns for long customer histories.
        credit_invoices = SalesInvoice.objects.filter(
            customer_id=customer.id,
            payment_type='Credit',
            invoice_date__lte=today,
        ).order_by('invoice_date', 'id').values(
            'invoice_number', 'invoice_date', 'net_amount'
        )
        
        # Calculate payments received for this customer
        from wholesaleApp.models.customers import CustomerPayment
        total_payments = CustomerPayment.objects.filter(
            customer=customer
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        
        # Build aging from invoices — distribute payments FIFO (oldest first)
        remaining_payment = total_payments
        for inv in credit_invoices.iterator(chunk_size=500):
            inv_amount = inv['net_amount']
            if remaining_payment >= inv_amount:
                remaining_payment -= inv_amount
                continue  # Fully paid, skip
            
            pending_amount = inv_amount - remaining_payment
            remaining_payment = Decimal('0.00')
            
            days_old = (today - inv['invoice_date']).days
            if days_old < 0:
                days_old = 0
            
            if days_old <= 30:
                aging_0_30 += pending_amount
            elif days_old <= 60:
                aging_31_60 += pending_amount
            elif days_old <= 90:
                aging_61_90 += pending_amount
            else:
                aging_90_plus += pending_amount
            
            pending_bills.append({
                'invoice_number': inv['invoice_number'],
                'invoice_date': inv['invoice_date'],
                'amount': pending_amount,
                'days_old': days_old
            })
    
    # ===== QR CODE DATA =====
    qr_items_list = []
    for det in item_details:
        qr_items_list.append(f"{det['product_name']} x {det['qty']}")
    qr_items_str = ', '.join(qr_items_list)
    
    # UPI payment QR: scanning in GPay / PhonePe / BHIM opens a payment intent
    # with this invoice's exact payable amount. Fall back to invoice-info QR if no UPI ID exists.
    qr_data = (
        f"Invoice: {invoice.invoice_number}\n"
        f"Date: {invoice.invoice_date.strftime('%d-%m-%Y')}\n"
    )
    if customer:
        qr_data += f"Customer: {customer.name}\n"
    qr_data += f"Items: {qr_items_str}\nTotal: Rs.{invoice.net_amount}"

    upi_payment_enabled = bool(print_tenant and print_tenant.upi_id)
    if upi_payment_enabled:
        from urllib.parse import quote
        payee_name = print_tenant.bank_account_name or print_tenant.company_name
        qr_data = (
            "upi://pay?pa=" + quote(print_tenant.upi_id, safe='@._-') +
            "&pn=" + quote(payee_name, safe='') +
            "&am=" + quote(f"{invoice.net_amount:.2f}", safe='') +
            "&cu=INR&tn=" + quote(f"Invoice {invoice.invoice_number}", safe='')
        )
    
    context = {
        'invoice': invoice,
        'customer': customer,
        'tenant': print_tenant,
        'item_details': item_details,
        'total_taxable_value': total_taxable_value,
        'total_gst_calculated': total_gst_calculated,
        'cgst_total': total_gst_calculated / 2,
        'sgst_total': total_gst_calculated / 2,
        'net_amount_words': net_amount_words,
        'total_item_count': total_item_count,
        'total_quantity': total_quantity,
        # Outstanding balance & aging
        'outstanding_balance': outstanding_balance,
        'aging_0_30': aging_0_30,
        'aging_31_60': aging_31_60,
        'aging_61_90': aging_61_90,
        'aging_90_plus': aging_90_plus,
        'pending_bills': pending_bills,
        # QR Code
        'qr_data': qr_data,
        'upi_payment_enabled': upi_payment_enabled,
    }
    return render(request, 'sale/invoice_print.html', context)


@login_required
@transaction.atomic
def invoice_edit(request, pk):
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context
    if not has_feature_access(request.user, 'sales_edit'):
        messages.error(request, "Access Denied: You do not have permission to edit Sale Bills.")
        return redirect('invoice_list')
        
    invoice = get_object_or_404(SalesInvoice, pk=pk)
    if invoice.credit_notes.exists():
        messages.error(request, "This invoice has issued Credit Notes. It cannot be edited without first resolving those Credit Notes.")
        return redirect('invoice_list')
    from wholesaleApp.models.financial_year import is_date_in_closed_fy
    if is_date_in_closed_fy(invoice.invoice_date):
        messages.error(request, "Action Denied: This invoice falls within a closed Financial Year and cannot be modified.")
        return redirect('invoice_list')
    customers = CustomerMaster.objects.filter(status=True, is_deleted=False).select_related('area', 'subarea')
    products = ProductMaster.objects.filter(status=True, is_deleted=False).annotate(
        annotated_stock=Coalesce(
            Sum('batches__quantity', filter=Q(batches__quantity__gt=0)),
            Decimal('0'),
            output_field=DecimalField()
        )
    ).prefetch_related('batches').order_by('name')
    
    if request.method == 'POST':
        customer_id = _normalize_optional_posted_id(request.POST.get('customer'))
        if not (customer_id or '').isdigit():
            customer_id = None
            
        patient_name = request.POST.get('patient_name', '').strip() or None
        patient_mobile = request.POST.get('patient_mobile', '').strip() or None
        doctor_name = request.POST.get('doctor_name', '').strip() or None
        
        invoice_date = request.POST.get('invoice_date')
        if is_date_in_closed_fy(invoice_date):
            messages.error(request, "Action Denied: The selected invoice date falls within a closed Financial Year.")
            return redirect('invoice_list')
        payment_type = request.POST.get('payment_type', 'Cash')
        if customer_id:
            customer = get_object_or_404(CustomerMaster, id=customer_id, is_deleted=False)
            if not (customer.dl_number_1 or '').strip():
                messages.error(request, 'Customer Drug Licence Number is required before making a sale.')
                return redirect('invoice_list')
        posted_retail = request.POST.get('is_retail') in ('true', '1', 'on')
        try:
            validate_sale(request.POST, is_retail=posted_retail,
                          customer=customer if customer_id else None, invoice=invoice)
        except ValidationError as error:
            messages.error(request, message_of(error))
            return redirect('invoice_edit', pk=pk)
        gross_amount = Decimal(request.POST.get('gross_amount', 0))
        discount_amount = Decimal(request.POST.get('discount_amount', 0))
        gst_amount = Decimal(request.POST.get('gst_amount', 0))
        net_amount = Decimal(request.POST.get('net_amount', 0))
        eway_bill = request.POST.get('eway_bill', '').strip() or None
        mr_id = request.POST.get('mr')
        mr = None
        if mr_id:
            from wholesaleApp.models.products import MedicalRepresentative
            mr = MedicalRepresentative.objects.filter(id=mr_id, status=True, is_deleted=False).first()
        is_retail = request.POST.get('is_retail') == 'true' or request.POST.get('is_retail') == '1' or request.POST.get('is_retail') == 'on'
        
        # Extract item arrays from POST
        product_ids = request.POST.getlist('product[]')
        batch_ids = request.POST.getlist('batch[]')
        sale_rates = request.POST.getlist('sale_rate[]')
        quantities = request.POST.getlist('quantity[]')
        free_quantities = request.POST.getlist('free_quantity[]')
        discounts = request.POST.getlist('discount_percentage[]')
        totals = request.POST.getlist('total_amount[]')
        
        # 1. Temporarily restore all old stock quantities to calculate inventory correctly
        old_items = list(invoice.items.all().select_related('batch'))
        for item in old_items:
            move_stock(item.batch_id, item.quantity + item.free_quantity)
            
        # Parse invoice_date to date object
        if isinstance(invoice_date, str):
            parsed_date = datetime.datetime.strptime(invoice_date, '%Y-%m-%d').date()
        else:
            parsed_date = invoice_date

        # 3. Update customer outstanding balance: revert old net amount
        if invoice.payment_type == 'Credit' and invoice.customer:
            old_customer = invoice.customer
            old_customer.opening_balance -= invoice.net_amount
            old_customer.save()
        
        # 4. Delete old invoice items
        invoice.items.all().delete()
        
        cn_adjusted = Decimal(request.POST.get('cn_adjusted', 0) or 0)
        
        # 5. Save updated invoice headers
        invoice.customer_id = customer_id
        invoice.patient_name = patient_name
        invoice.patient_mobile = patient_mobile
        invoice.doctor_name = doctor_name
        invoice.invoice_date = invoice_date
        invoice.payment_type = payment_type
        invoice.gross_amount = gross_amount
        invoice.discount_amount = discount_amount
        invoice.gst_amount = gst_amount
        invoice.cn_adjusted = cn_adjusted
        invoice.net_amount = net_amount
        invoice.eway_bill = eway_bill
        invoice.mr = mr
        from wholesaleApp.utils.gst import gst_state_code
        from wholesaleApp.models.tenant import get_current_tenant
        active_tenant = get_current_tenant()
        invoice.supplier_gstin_snapshot = getattr(active_tenant, 'gstin', '') or invoice.supplier_gstin_snapshot or ''
        invoice.customer_gstin_snapshot = (invoice.customer.gstin or '') if invoice.customer_id else ''
        invoice.supplier_state_code_snapshot = getattr(active_tenant, 'state_code', '') or invoice.supplier_state_code_snapshot or ''
        invoice.recipient_state_code_snapshot = (
            gst_state_code(gstin=invoice.customer.gstin, state_name=invoice.customer.state) or ''
        ) if invoice.customer_id else ''
        invoice.is_retail = is_retail
        invoice.save()
        
        # 6. Save new items and deduct stock
        for i in range(len(product_ids)):
            prod_id = product_ids[i]
            batch_id = batch_ids[i]
            s_rate = Decimal(sale_rates[i])
            qty = Decimal(quantities[i])
            free_qty = Decimal(free_quantities[i]) if free_quantities[i] else Decimal('0.0000')
            disc_pct = Decimal(discounts[i]) if discounts[i] else Decimal('0.00')
            total_val = Decimal(totals[i])
            
            batch = ProductBatch.objects.get(id=batch_id)
            SalesInvoiceItem.objects.create(
                sales_invoice=invoice,
                product_id=prod_id,
                batch=batch,
                quantity=qty,
                free_quantity=free_qty,
                sale_rate=s_rate,
                discount_percentage=disc_pct,
                total_amount=total_val,
                gst_rate_snapshot=ProductMaster.objects.get(pk=prod_id).gst_rate,
                is_retail=is_retail
            )
            # Deduct stock
            move_stock(batch.pk, -(qty + free_qty))
            
        # 7. Apply new invoice net amount to customer balance
        if payment_type == 'Credit' and invoice.customer:
            new_customer = invoice.customer
            new_customer.opening_balance += invoice.net_amount
            new_customer.save()
        
        # 8. Trigger email notification to the customer (retailer)
        from wholesaleApp.utils.email_utils import send_invoice_email_async
        send_invoice_email_async(invoice)

        # Invalidate Sales Invoices list cache
        from wholesaleApp.utils.list_helpers import invalidate_list_cache
        invalidate_list_cache('sales_invoices')
        invalidate_list_cache('product_batches')
        invalidate_list_cache('cust_prod_history')
        invalidate_list_cache('prod_sales_history')
        invalidate_list_cache('cust_outstanding_inv')
        
        messages.success(request, f"Invoice {invoice.invoice_number} updated successfully!")
        request.session['print_invoice_id'] = invoice.id
        return redirect('invoice_list')
        
    items_data = []
    for item in invoice.items.all().select_related('product', 'batch'):
        items_data.append({
            'id': item.id,
            'productId': item.product.id,
            'productName': item.product.name,
            'packSize': item.product.pack_size or '',
            'batchId': item.batch.id,
            'batchNumber': item.batch.batch_number,
            'expiryMask': item.batch.expiry_date.strftime('%m/%y') if item.batch.expiry_date else 'N/A',
            'mrpReal': float(item.batch.mrp),
            'saleRate': float(item.sale_rate),
            'batchSaleRate': float(item.batch.sale_rate),
            'batchWholesaleRate': float(item.batch.wholesale_rate),
            'batchRateC': float(getattr(item.batch, 'rate_c', 0.0) or 0.0),
            'quantity': float(item.quantity),
            'freeQuantity': float(item.free_quantity),
            'gstRate': float(item.product.gst_rate),
            'discountPercentage': float(item.discount_percentage),
            'totalAmount': float(item.total_amount)
        })
    import json
    existing_items_json = json.dumps(items_data)

    areas = AreaMaster.objects.filter(is_active=True).prefetch_related('subareas').order_by('city')
    from wholesaleApp.models.products import MedicalRepresentative
    mrs = MedicalRepresentative.objects.filter(status=True, is_deleted=False).select_related('company')
    context = {
        'invoice': invoice,
        'customers': customers,
        'products': products,
        'areas': areas,
        'mrs': mrs,
        'existing_items_json': existing_items_json,
        'page_title': f'Edit Sales Invoice {invoice.invoice_number}',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'sale/invoice_edit.html', context)


@login_required
@transaction.atomic
def invoice_delete(request, pk):
    from wholesaleApp.views.security_helpers import has_feature_access
    if not has_feature_access(request.user, 'sales_delete'):
        messages.error(request, "Access Denied: You do not have permission to delete/cancel Sale Bills.")
        return redirect('invoice_list')
        
    invoice = get_object_or_404(SalesInvoice, pk=pk)
    if invoice.credit_notes.exists():
        messages.error(request, "This invoice has issued Credit Notes. It cannot be deleted; use the appropriate adjustment process.")
        return redirect('invoice_list')
    from wholesaleApp.models.financial_year import is_date_in_closed_fy
    if is_date_in_closed_fy(invoice.invoice_date):
        messages.error(request, "Action Denied: This invoice falls within a closed Financial Year and cannot be deleted.")
        return redirect('invoice_list')
    
    # 1. Restore inventory stock
    for item in invoice.items.all().select_related('batch'):
        move_stock(item.batch_id, item.quantity + item.free_quantity)
        
    # 2. Subtract from customer outstanding balance
    if invoice.payment_type == 'Credit':
        customer = invoice.customer
        customer.opening_balance -= invoice.net_amount
        customer.save()
    
    # 3. Delete the invoice
    invoice_number = invoice.invoice_number
    invoice.delete()

    # Invalidate Sales Invoices list cache
    from wholesaleApp.utils.list_helpers import invalidate_list_cache
    invalidate_list_cache('sales_invoices')
    invalidate_list_cache('product_batches')
    invalidate_list_cache('cust_prod_history')
    invalidate_list_cache('prod_sales_history')
    invalidate_list_cache('cust_outstanding_inv')
    
    messages.success(request, f"Invoice {invoice_number} has been deleted successfully, stock restored and customer balance reverted.")
    return redirect('invoice_list')


# ==================== SALES RETURNS ====================
@transaction.atomic

def _credit_note_gst_deadline(invoice_date, annual_return_filed_date=None):
    """Section 34(2): 30 November after the FY of supply or annual return date, whichever earlier."""
    from datetime import date
    if invoice_date.month >= 4:
        fy_end_year = invoice_date.year + 1
    else:
        fy_end_year = invoice_date.year
    deadline = date(fy_end_year, 11, 30)
    if annual_return_filed_date and annual_return_filed_date < deadline:
        return annual_return_filed_date
    return deadline


@login_required
def api_sales_return_invoices(request):
    from wholesaleApp.views.security_helpers import has_feature_access
    if not has_feature_access(request.user, 'sales_return_create'):
        return JsonResponse({'error': 'Permission denied.'}, status=403)

    customer_id = (request.GET.get('customer_id') or '').strip()
    if not customer_id.isdigit():
        return JsonResponse({'invoices': []})

    customer = get_object_or_404(CustomerMaster, pk=int(customer_id), status=True, is_deleted=False)
    invoices = (
        SalesInvoice.objects.filter(customer=customer, is_retail=False).exclude(status='Cancelled')
        .order_by('-invoice_date', '-id')
        .only('id', 'invoice_number', 'invoice_date', 'gross_amount', 'discount_amount', 'gst_amount', 'net_amount')
    )
    return JsonResponse({
        'customer': customer.name,
        'gstin': customer.gstin or '',
        'invoices': [{
            'id': invoice.id,
            'invoice_number': invoice.invoice_number,
            'invoice_date': invoice.invoice_date.isoformat(),
            'net_amount': str(invoice.net_amount),
        } for invoice in invoices],
    })


@login_required
def api_sales_return_invoice_lines(request, invoice_id):
    from django.db.models import Sum
    from wholesaleApp.models.sales import SalesReturnItem
    from wholesaleApp.utils.gst import gst_state_code
    from wholesaleApp.views.security_helpers import has_feature_access

    if not has_feature_access(request.user, 'sales_return_create'):
        return JsonResponse({'error': 'Permission denied.'}, status=403)

    invoice = get_object_or_404(
        SalesInvoice.objects.select_related('customer', 'tenant').prefetch_related('items__product', 'items__batch'),
        pk=invoice_id,
        is_retail=False,
        customer__isnull=False,
    )
    if invoice.status == 'Cancelled':
        return JsonResponse({'error': 'Cancelled invoices cannot be returned.'}, status=400)
    returned = {
        row['sales_invoice_item_id']: {
            'billed': row['billed'] or Decimal('0'),
            'free': row['free'] or Decimal('0'),
        }
        for row in SalesReturnItem.objects.filter(
            sales_invoice_item__sales_invoice=invoice
        ).values('sales_invoice_item_id').annotate(
            billed=Sum('quantity'),
            free=Sum('free_quantity'),
        )
    }

    legacy_unlinked_returns = SalesReturnItem.objects.filter(
        sales_return__customer=invoice.customer,
        sales_invoice_item__isnull=True,
        batch_id__in=invoice.items.values_list('batch_id', flat=True),
    ).exists()

    all_invoice_items = list(invoice.items.select_related('product', 'batch'))
    product_discount_total = sum(
        (
            item.sale_rate * item.quantity * item.discount_percentage / Decimal('100')
            for item in all_invoice_items
        ),
        Decimal('0'),
    )
    invoice_gross_with_tax = Decimal('0')
    for original_item in all_invoice_items:
        line_taxable = original_item.sale_rate * original_item.quantity * (
            Decimal('1') - original_item.discount_percentage / Decimal('100')
        )
        original_rate = original_item.gst_rate_snapshot if original_item.gst_rate_snapshot is not None else original_item.product.gst_rate
        invoice_gross_with_tax += line_taxable + (line_taxable * original_rate / Decimal('100'))
    bill_level_discount = max(Decimal('0'), invoice.discount_amount - product_discount_total)
    bill_discount_ratio = (
        min(Decimal('1'), bill_level_discount / invoice_gross_with_tax)
        if invoice_gross_with_tax > 0 else Decimal('0')
    )

    lines = []
    has_estimated_tax = False
    for item in all_invoice_items:
        prior = returned.get(item.id, {'billed': Decimal('0'), 'free': Decimal('0')})
        remaining_billed = max(Decimal('0'), item.quantity - prior['billed'])
        remaining_free = max(Decimal('0'), item.free_quantity - prior['free'])
        if remaining_billed <= 0 and remaining_free <= 0:
            continue
        estimated = item.gst_rate_snapshot is None
        tax_rate = item.gst_rate_snapshot if item.gst_rate_snapshot is not None else item.product.gst_rate
        has_estimated_tax = has_estimated_tax or estimated
        lines.append({
            'invoice_item_id': item.id,
            'product_id': item.product_id,
            'product_name': item.product.name,
            'pack_size': item.product.pack_size or '',
            'batch_id': item.batch_id,
            'batch_number': item.batch.batch_number,
            'expiry_date': item.batch.expiry_date.isoformat() if item.batch.expiry_date else '',
            'expiry_mask': item.batch.expiry_date.strftime('%m/%y') if item.batch.expiry_date else '',
            'sold_quantity': str(item.quantity),
            'sold_free_quantity': str(item.free_quantity),
            'returned_quantity': str(prior['billed']),
            'returned_free_quantity': str(prior['free']),
            'remaining_quantity': str(remaining_billed),
            'remaining_free_quantity': str(remaining_free),
            'sale_rate': str(item.sale_rate),
            'discount_percentage': str(item.discount_percentage),
            'gst_rate': str(tax_rate),
            'estimated_tax_rate': estimated,
            'is_expired': bool(item.batch.expiry_date and item.batch.expiry_date < datetime.date.today()),
            'legacy_history_unlinked': legacy_unlinked_returns,
        })

    from wholesaleApp.models.tenant import get_current_tenant
    from wholesaleApp.utils.gst import gst_state_code
    tenant = get_current_tenant()
    supplier_gstin = invoice.supplier_gstin_snapshot or getattr(tenant, 'gstin', '') or ''
    customer_gstin = invoice.customer_gstin_snapshot or invoice.customer.gstin or ''
    supplier_code = invoice.supplier_state_code_snapshot or gst_state_code(
        gstin=supplier_gstin,
        state_code=getattr(tenant, 'state_code', None),
        state_name=getattr(tenant, 'state', None),
    ) or ''
    buyer_code = invoice.recipient_state_code_snapshot or gst_state_code(
        gstin=customer_gstin,
        state_name=invoice.customer.state,
    ) or ''
    return JsonResponse({
        'invoice': {
            'id': invoice.id,
            'invoice_number': invoice.invoice_number,
            'invoice_date': invoice.invoice_date.isoformat(),
            'customer_name': invoice.customer.name,
            'customer_gstin': customer_gstin,
            'customer_state': invoice.customer.state or '',
            'supplier_gstin': supplier_gstin,
            'supplier_state_code': supplier_code,
            'buyer_state_code': buyer_code,
            'gross_amount': str(invoice.gross_amount),
            'discount_amount': str(invoice.discount_amount),
            'gst_amount': str(invoice.gst_amount),
            'net_amount': str(invoice.net_amount),
            'gst_adjustment_eligible_until': _credit_note_gst_deadline(invoice.invoice_date).isoformat(),
            'bill_discount_ratio': str(bill_discount_ratio),
        },
        'lines': lines,
        'estimated_tax_rate': has_estimated_tax,
        'legacy_returns_need_review': legacy_unlinked_returns,
    })


@login_required
@transaction.atomic
def sales_return_list(request):
    from wholesaleApp.models.sales import SalesReturn
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context
    if not has_feature_access(request.user, 'sales_return_view'):
        messages.error(request, "Access Denied: You do not have permission to view Credit Notes.")
        return redirect('home')

    returns = SalesReturn.objects.select_related('customer', 'original_invoice').prefetch_related('items').all()
    return render(request, 'sale/return_list.html', {
        'returns': returns,
        'page_title': 'Sales Returns / Credit Notes',
        'user_perms': get_user_permissions_context(request.user),
    })


@login_required
@transaction.atomic
def sales_return_create(request):
    from datetime import date
    from decimal import InvalidOperation, ROUND_HALF_UP
    from django.utils.dateparse import parse_date
    from wholesaleApp.models.sales import SalesReturn, SalesReturnItem, SalesInvoiceItem
    from wholesaleApp.models.purchase import ProductBatch
    from wholesaleApp.models.tenant import get_current_tenant
    from wholesaleApp.utils.gst import gst_state_code
    from wholesaleApp.utils.list_helpers import invalidate_list_cache
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context, log_activity

    if not has_feature_access(request.user, 'sales_return_create'):
        messages.error(request, "Access Denied: You do not have permission to create Credit Notes.")
        return redirect('sales_return_list')

    customers = CustomerMaster.objects.filter(status=True, is_deleted=False).order_by('name')
    if request.method == 'POST':
        try:
            customer_id = record_id(request.POST.get('customer'), 'customer')
            invoice_id = record_id(request.POST.get('original_invoice'), 'original invoice')
            customer = get_object_or_404(CustomerMaster.objects.select_for_update(), pk=customer_id, status=True, is_deleted=False)
            invoice = get_object_or_404(
                SalesInvoice.objects.select_for_update().select_related('customer', 'tenant'),
                pk=invoice_id,
                customer=customer,
                is_retail=False,
            )
            if invoice.status == 'Cancelled':
                raise ValidationError("A cancelled sales invoice cannot be returned.")

            return_date = parse_date((request.POST.get('return_date') or '').strip())
            if not return_date:
                raise ValidationError("Enter a valid Credit Note date.")
            from wholesaleApp.models.financial_year import is_date_in_closed_fy
            if return_date < invoice.invoice_date:
                raise ValidationError("Credit Note date cannot be earlier than the original invoice date.")
            if return_date > datetime.date.today():
                raise ValidationError("Credit Note date cannot be in the future.")
            if is_date_in_closed_fy(return_date):
                raise ValidationError("The Credit Note date falls in a closed Financial Year.")

            from_number = (request.POST.get('return_number') or '').strip()
            if not from_number:
                raise ValidationError("Credit Note number is required.")
            if SalesReturn.objects.filter(return_number__iexact=from_number).exists():
                raise ValidationError(f"Credit Note number '{from_number}' already exists.")

            note_type = (request.POST.get('note_type') or 'GST').upper()
            if note_type not in {'GST', 'COMMERCIAL'}:
                raise ValidationError("Select a valid Credit Note type.")
            reason = (request.POST.get('return_reason') or 'GOODS_RETURN').upper()
            allowed_reasons = {'GOODS_RETURN', 'EXPIRED_DRUGS', 'DAMAGED_GOODS', 'OTHER'}
            if reason not in allowed_reasons:
                raise ValidationError("Select a valid return reason.")

            # Validate row arrays, then recompute all values from the original invoice.
            invoice_item_ids = request.POST.getlist('invoice_item_id[]')
            quantities = request.POST.getlist('quantity[]')
            free_quantities = request.POST.getlist('free_quantity[]')
            dispositions = request.POST.getlist('stock_disposition[]')
            qc_values = request.POST.getlist('qc_approved[]')
            if not invoice_item_ids:
                raise ValidationError("Select at least one invoice line to return.")
            if not (len(invoice_item_ids) == len(quantities) == len(free_quantities) == len(dispositions) == len(qc_values)):
                raise ValidationError("Some return lines are incomplete. Reload the invoice and try again.")

            legacy_unlinked_returns = SalesReturnItem.objects.filter(
                sales_return__customer=customer,
                sales_invoice_item__isnull=True,
                batch_id__in=invoice.items.values_list('batch_id', flat=True),
            ).exists()
            if legacy_unlinked_returns:
                raise ValidationError(
                    "A legacy return exists for one of this invoice's batches but is not linked to an invoice line. "
                    "Reconcile that historical return before issuing another Credit Note."
                )

            lines_by_id = {
                str(item.id): item
                for item in SalesInvoiceItem.objects.select_for_update()
                .filter(sales_invoice=invoice)
                .select_related('product', 'batch')
            }

            # Existing returns are counted against the original invoice line, separately
            # for billed and free units, so neither can be returned twice.
            previous = {}
            for row in SalesReturnItem.objects.filter(sales_invoice_item__sales_invoice=invoice).values(
                'sales_invoice_item_id'
            ).annotate(billed=Sum('quantity'), free=Sum('free_quantity')):
                previous[row['sales_invoice_item_id']] = (
                    row['billed'] or Decimal('0'),
                    row['free'] or Decimal('0'),
                )

            tenant = get_current_tenant()
            if not tenant:
                raise ValidationError("Tenant context is missing. Please sign in again.")
            original_supplier_gstin = invoice.supplier_gstin_snapshot or tenant.gstin or ''
            original_customer_gstin = invoice.customer_gstin_snapshot or customer.gstin or ''
            supplier_code = invoice.supplier_state_code_snapshot or gst_state_code(
                gstin=original_supplier_gstin,
                state_code=tenant.state_code,
                state_name=getattr(tenant, 'state', None),
            ) or ''
            buyer_code = invoice.recipient_state_code_snapshot or gst_state_code(
                gstin=original_customer_gstin,
                state_name=customer.state,
            ) or ''
            annual_filed_raw = (request.POST.get('annual_return_filed_date') or '').strip()
            annual_filed_date = parse_date(annual_filed_raw) if annual_filed_raw else None
            if annual_filed_raw and not annual_filed_date:
                raise ValidationError("Enter a valid annual return filing date.")
            if annual_filed_date and (annual_filed_date < invoice.invoice_date or annual_filed_date > return_date):
                raise ValidationError("Annual return filing date must be between the original invoice date and Credit Note date.")
            eligible_until = _credit_note_gst_deadline(invoice.invoice_date, annual_filed_date)
            recipient_itc_confirmed = request.POST.get('recipient_itc_compliance_confirmed') == 'on'
            annual_status_confirmed = request.POST.get('annual_return_status_confirmed') == 'on'
            gst_allowed = (
                note_type == 'GST'
                and bool(original_customer_gstin)
                and len(original_customer_gstin.strip()) == 15
                and bool(supplier_code and buyer_code)
                and return_date <= eligible_until
                and recipient_itc_confirmed
                and annual_status_confirmed
            )
            historical_tax_confirmed = request.POST.get('historical_tax_rate_confirmed') == 'on'

            if note_type == 'GST' and not gst_allowed:
                raise ValidationError(
                    "GST adjustment is not eligible. Check customer GSTIN, supplier/customer state, "
                    "Section 34 deadline, annual-return status and buyer ITC reversal confirmation. "
                    "Select Commercial Credit Note when GST liability cannot be reduced."
                )

            # Allocate original bill-level discount proportionally across invoice lines.
            all_invoice_items = list(invoice.items.select_related('product', 'batch'))
            product_discount_total = sum(
                (item.sale_rate * item.quantity * item.discount_percentage / Decimal('100')
                 for item in all_invoice_items),
                Decimal('0'),
            )
            gross_after_line_discount = sum(
                (item.sale_rate * item.quantity -
                 item.sale_rate * item.quantity * item.discount_percentage / Decimal('100')
                 for item in all_invoice_items),
                Decimal('0'),
            )
            total_tax_after_line_discount = Decimal('0')
            total_item_gross_with_tax = Decimal('0')
            estimated_tax_used = False
            for item in all_invoice_items:
                line_base = item.sale_rate * item.quantity
                line_after_discount = line_base * (Decimal('1') - item.discount_percentage / Decimal('100'))
                rate = item.gst_rate_snapshot if item.gst_rate_snapshot is not None else item.product.gst_rate
                if item.gst_rate_snapshot is None:
                    estimated_tax_used = True
                line_tax = line_after_discount * rate / Decimal('100')
                total_tax_after_line_discount += line_tax
                total_item_gross_with_tax += line_after_discount + line_tax

            bill_level_discount_gross = max(Decimal('0'), invoice.discount_amount - product_discount_total)
            bill_discount_ratio = (
                min(Decimal('1'), bill_level_discount_gross / total_item_gross_with_tax)
                if total_item_gross_with_tax > 0 else Decimal('0')
            )
            if estimated_tax_used and not historical_tax_confirmed:
                raise ValidationError(
                    "This invoice predates GST-rate snapshots. Verify the GST rate against the original tax invoice and confirm the historical rate before issuing this Credit Note."
                )

            rows = []
            sum_taxable = Decimal('0.00')
            sum_discount = Decimal('0.00')
            sum_gst = Decimal('0.00')
            sum_reference_gst = Decimal('0.00')
            sum_cgst = Decimal('0.00')
            sum_sgst = Decimal('0.00')
            sum_igst = Decimal('0.00')
            seen = set()

            for index, item_id in enumerate(invoice_item_ids):
                item_key = (item_id or '').strip()
                if not item_key or item_key in seen:
                    raise ValidationError(f"Line {index + 1}: duplicate or invalid invoice item.")
                seen.add(item_key)
                item = lines_by_id.get(item_key)
                if not item:
                    raise ValidationError(f"Line {index + 1}: item does not belong to the selected original invoice.")

                try:
                    qty = Decimal(quantities[index] or '0')
                    free_qty = Decimal(free_quantities[index] or '0')
                except (InvalidOperation, ValueError):
                    raise ValidationError(f"Line {index + 1}: quantity must be numeric.")
                if not qty.is_finite() or not free_qty.is_finite() or qty < 0 or free_qty < 0 or qty != qty.to_integral_value() or free_qty != free_qty.to_integral_value():
                    raise ValidationError(f"Line {index + 1}: quantity must be a non-negative whole number.")
                if qty <= 0 and free_qty <= 0:
                    continue

                returned_before = previous.get(item.id, (Decimal('0'), Decimal('0')))
                if qty > item.quantity - returned_before[0]:
                    raise ValidationError(f"{item.product.name}: returned billed quantity exceeds the remaining quantity on the invoice.")
                if free_qty > item.free_quantity - returned_before[1]:
                    raise ValidationError(f"{item.product.name}: returned free quantity exceeds the remaining free quantity on the invoice.")

                disposition = (dispositions[index] or 'QUARANTINE').upper()
                if disposition not in {'SALEABLE', 'QUARANTINE', 'DAMAGED', 'EXPIRED'}:
                    raise ValidationError(f"{item.product.name}: invalid stock disposition.")
                qc_ok = qc_values[index] == 'on'
                if disposition == 'SALEABLE' and not qc_ok:
                    raise ValidationError(f"{item.product.name}: QC approval is required before adding returned stock to saleable inventory.")
                if item.batch.expiry_date and item.batch.expiry_date < datetime.date.today() and disposition != 'EXPIRED':
                    raise ValidationError(f"{item.product.name} batch {item.batch.batch_number} is expired today and must be recorded as expired stock.")
                if reason == 'EXPIRED_DRUGS' and disposition != 'EXPIRED':
                    raise ValidationError("Expired medicines must be routed to the expired stock bucket.")
                if reason == 'DAMAGED_GOODS' and disposition not in {'DAMAGED', 'QUARANTINE'}:
                    raise ValidationError("Damaged goods must be routed to damaged stock or quarantine.")

                rate = item.gst_rate_snapshot if item.gst_rate_snapshot is not None else item.product.gst_rate
                base = item.sale_rate * qty
                line_discount = base * item.discount_percentage / Decimal('100')
                taxable_before_bill_discount = base - line_discount
                allocated_bill_discount = taxable_before_bill_discount * bill_discount_ratio
                taxable = (taxable_before_bill_discount - allocated_bill_discount).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                discount = (line_discount + allocated_bill_discount).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                gst = (taxable * rate / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

                if supplier_code == buyer_code:
                    cgst = (gst / 2).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                    sgst = gst - cgst
                    igst = Decimal('0.00')
                else:
                    cgst = Decimal('0.00')
                    sgst = Decimal('0.00')
                    igst = gst

                rows.append({
                    'item': item, 'qty': qty, 'free_qty': free_qty,
                    'rate': rate, 'discount': discount, 'taxable': taxable,
                    'gst': gst, 'cgst': cgst, 'sgst': sgst, 'igst': igst,
                    'disposition': disposition, 'qc_ok': qc_ok,
                })
                sum_taxable += taxable
                sum_discount += discount
                sum_gst += gst
                sum_cgst += cgst
                sum_sgst += sgst
                sum_igst += igst

            if not rows:
                raise ValidationError("Enter at least one positive returned billed/free quantity.")

            remarks = (request.POST.get('remarks') or '').strip()
            challan = (request.POST.get('delivery_challan_number') or '').strip()
            settlement = 'CUSTOMER_ACCOUNT'
            sum_gst = sum_gst.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            sum_taxable = sum_taxable.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            sum_discount = sum_discount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            sum_reference_gst = Decimal('0.00') if note_type == 'GST' else sum_gst
            booked_gst = sum_gst if note_type == 'GST' else Decimal('0.00')
            net_amount = sum_taxable + (sum_gst if note_type == 'GST' else sum_reference_gst)
            eligibility_note = (
                f"GST adjustment eligible up to {eligible_until.isoformat()} subject to return filing, recipient ITC reversal and records."
                if gst_allowed else
                "Commercial credit only; GST reference is retained for reconciliation and does not reduce output tax liability."
            )
            note = SalesReturn.objects.create(
                return_number=from_number,
                customer=customer,
                original_invoice=invoice,
                return_date=return_date,
                note_type=note_type,
                return_reason=reason,
                gross_amount=sum_taxable,
                discount_amount=sum_discount,
                gst_amount=booked_gst,
                tax_reference_amount=sum_reference_gst,
                cgst_amount=sum_cgst if note_type == 'GST' else 0,
                sgst_amount=sum_sgst if note_type == 'GST' else 0,
                igst_amount=sum_igst if note_type == 'GST' else 0,
                net_amount=net_amount,
                gstin_snapshot=original_customer_gstin,
                tax_snapshot_estimated=estimated_tax_used,
                historical_tax_rate_confirmed=historical_tax_confirmed,
                delivery_challan_number=challan,
                settlement_mode=settlement,
                gst_adjustment_allowed=gst_allowed,
                gst_adjustment_note=eligibility_note,
                recipient_itc_compliance_confirmed=request.POST.get('recipient_itc_compliance_confirmed') == 'on',
                tax_incidence_not_passed=False,
                annual_return_status_confirmed=request.POST.get('annual_return_status_confirmed') == 'on',
                annual_return_filed_date=annual_filed_date,
                gst_adjustment_eligible_until=eligible_until,
                remarks=remarks,
                created_by=request.user,
            )

            for row in rows:
                item = row['item']
                return_item_total = row['taxable'] + (row['gst'] if note_type == 'GST' else row['gst'])
                SalesReturnItem.objects.create(
                    sales_return=note,
                    sales_invoice_item=item,
                    product=item.product,
                    batch=item.batch,
                    sale_rate=item.sale_rate,
                    quantity=row['qty'],
                    free_quantity=row['free_qty'],
                    discount_amount=row['discount'],
                    taxable_amount=row['taxable'],
                    gst_rate_snapshot=row['rate'],
                    gst_amount=row['gst'] if note_type == 'GST' else 0,
                    tax_reference_amount=row['gst'] if note_type == 'COMMERCIAL' else 0,
                    cgst_amount=row['cgst'] if note_type == 'GST' else 0,
                    sgst_amount=row['sgst'] if note_type == 'GST' else 0,
                    igst_amount=row['igst'] if note_type == 'GST' else 0,
                    stock_disposition=row['disposition'],
                    qc_approved=row['qc_ok'],
                    total_amount=return_item_total,
                )

                physical_return_qty = row['qty'] + row['free_qty']
                batch = ProductBatch.objects.select_for_update().get(pk=item.batch_id)
                if row['disposition'] == 'SALEABLE':
                    if batch.expiry_date and batch.expiry_date < datetime.date.today():
                        raise ValidationError(f"{item.product.name}: expired goods cannot enter saleable stock.")
                    batch.quantity += physical_return_qty
                elif row['disposition'] == 'QUARANTINE':
                    batch.quarantine_quantity += physical_return_qty
                elif row['disposition'] == 'DAMAGED':
                    batch.damaged_quantity += physical_return_qty
                elif row['disposition'] == 'EXPIRED':
                    batch.expired_quantity += physical_return_qty
                batch.save()

            # Current AR is maintained in opening_balance by this application.
            # A credit note reduces what the customer owes, or creates a customer credit.
            customer.opening_balance -= net_amount
            customer.save(update_fields=['opening_balance'])

            log_activity(
                request, action='CREATE', model_name='SalesReturn',
                object_id=note.id, object_repr=note.return_number,
                description=f"Issued {note.note_type} Credit Note {note.return_number} against {invoice.invoice_number} for {customer.name}, ₹{net_amount}",
            )
            invalidate_list_cache('product_batches')
            invalidate_list_cache('sales_invoices')
            invalidate_list_cache('cust_outstanding_inv')
            invalidate_list_cache('cust_credit_notes')
            messages.success(request, f"Credit Note {note.return_number} issued against invoice {invoice.invoice_number}.")
            return redirect('sales_return_list')

        except ValidationError as error:
            messages.error(request, message_of(error))
            return redirect('sales_return_create')
        except (InvalidOperation, ValueError, TypeError) as error:
            messages.error(request, "Invalid return data. Check quantities and selections.")
            return redirect('sales_return_create')

    return render(request, 'sale/return_form.html', {
        'customers': customers,
        'page_title': 'New B2B Credit Note / Sales Return',
        'user_perms': get_user_permissions_context(request.user),
    })


@login_required
@transaction.atomic
def sales_return_delete(request, pk):
    from wholesaleApp.models.sales import SalesReturn, SalesReturnItem
    from wholesaleApp.models.financial_year import is_date_in_closed_fy
    from wholesaleApp.utils.list_helpers import invalidate_list_cache
    from wholesaleApp.views.security_helpers import has_feature_access, log_activity

    if not has_feature_access(request.user, 'sales_return_delete'):
        messages.error(request, "Access Denied: You do not have permission to void Credit Notes.")
        return redirect('sales_return_list')

    if request.method != 'POST':
        return redirect('sales_return_list')

    note = get_object_or_404(SalesReturn.objects.select_for_update(), pk=pk)
    if is_date_in_closed_fy(note.return_date):
        messages.error(request, "Credit Note is in a closed Financial Year and cannot be voided.")
        return redirect('sales_return_list')
    if note.gst_adjustment_allowed or note.is_adjusted or note.adjusted_invoice_id:
        messages.error(request, "A GST-adjustable or already-adjusted Credit Note cannot be deleted. Use the documented corrective/contra process.")
        return redirect('sales_return_list')
    if note.items.filter(stock_disposition='SALEABLE').exists():
        messages.error(
            request,
            "This Credit Note includes returned stock already posted to saleable inventory. Use a documented corrective/contra entry instead of deleting it."
        )
        return redirect('sales_return_list')

    customer = note.customer
    for item in note.items.select_related('batch'):
        batch = ProductBatch.objects.select_for_update().get(pk=item.batch_id)
        physical_qty = item.quantity + item.free_quantity
        if item.stock_disposition == 'SALEABLE':
            if batch.quantity < physical_qty:
                messages.error(request, f"{item.product.name}: returned stock has already moved. Credit Note cannot be voided safely.")
                return redirect('sales_return_list')
            batch.quantity -= physical_qty
        elif item.stock_disposition == 'QUARANTINE':
            if batch.quarantine_quantity < physical_qty:
                messages.error(request, "Quarantine stock quantity has changed. Credit Note cannot be voided safely.")
                return redirect('sales_return_list')
            batch.quarantine_quantity -= physical_qty
        elif item.stock_disposition == 'DAMAGED':
            if batch.damaged_quantity < physical_qty:
                messages.error(request, "Damaged stock quantity has changed. Credit Note cannot be voided safely.")
                return redirect('sales_return_list')
            batch.damaged_quantity -= physical_qty
        elif item.stock_disposition == 'EXPIRED':
            if batch.expired_quantity < physical_qty:
                messages.error(request, "Expired stock quantity has changed. Credit Note cannot be voided safely.")
                return redirect('sales_return_list')
            batch.expired_quantity -= physical_qty
        batch.save()

    customer.opening_balance += note.net_amount
    customer.save(update_fields=['opening_balance'])
    number = note.return_number
    log_activity(request, action='DELETE', model_name='SalesReturn', object_id=note.id,
                 object_repr=number, description=f"Voided commercial Credit Note {number}.")
    note.delete()
    invalidate_list_cache('product_batches')
    invalidate_list_cache('sales_invoices')
    invalidate_list_cache('cust_outstanding_inv')
    messages.success(request, f"Commercial Credit Note {number} voided and balances reversed.")
    return redirect('sales_return_list')



def invoice_email_bulk(request):
    """View to filter sales invoices by date and customer, and manually trigger email notifications."""
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context, log_activity
    
    if not has_feature_access(request.user, 'sales_view'):
        messages.error(request, "Access Denied: You do not have permission to email bills.")
        return redirect('home')

    customers = CustomerMaster.objects.filter(status=True, is_deleted=False)
    
    start_date_str = request.GET.get('start_date', '')
    end_date_str = request.GET.get('end_date', '')
    customer_id = request.GET.get('customer', '')

    invoices = SalesInvoice.objects.all().select_related('customer')

    # Apply filters
    if start_date_str:
        invoices = invoices.filter(invoice_date__gte=start_date_str)
    if end_date_str:
        invoices = invoices.filter(invoice_date__lte=end_date_str)
    if customer_id:
        invoices = invoices.filter(customer_id=customer_id)

    # Default to last 30 days if no filter applied to prevent loading too much data
    if not start_date_str and not end_date_str and not customer_id:
        today = datetime.date.today()
        thirty_days_ago = today - datetime.timedelta(days=30)
        invoices = invoices.filter(invoice_date__gte=thirty_days_ago)
        # Populate defaults for the HTML date inputs
        start_date_str = thirty_days_ago.strftime('%Y-%m-%d')
        end_date_str = today.strftime('%Y-%m-%d')

    if request.method == 'POST':
        invoice_ids = request.POST.getlist('invoice_ids')
        if not invoice_ids:
            messages.warning(request, "No invoices were selected.")
            return redirect(request.get_full_path())

        from wholesaleApp.utils.email_utils import send_invoice_email_async
        selected_invoices = SalesInvoice.objects.filter(id__in=invoice_ids).select_related('customer')
        sent_count = 0
        skipped_count = 0

        for inv in selected_invoices:
            if inv.customer.email and inv.customer.email.strip():
                send_invoice_email_async(inv)
                sent_count += 1
            else:
                skipped_count += 1

        # Log the bulk action if log_activity is available
        try:
            log_activity(
                request,
                action='BULK_EMAIL',
                model_name='SalesInvoice',
                description=f"Manually triggered bulk email queue for {sent_count} invoices (skipped {skipped_count} due to missing email address)."
            )
        except Exception:
            pass

        if sent_count > 0:
            msg = f"Successfully queued {sent_count} invoice email(s) for sending in the background."
            if skipped_count > 0:
                msg += f" {skipped_count} invoice(s) were skipped because the customer has no email address."
            messages.success(request, msg)
        else:
            messages.error(request, f"Failed to send: All {skipped_count} selected invoice(s) belong to customers with no email address.")

        return redirect(request.get_full_path())

    import urllib.parse
    ordered_invoices = invoices.order_by('-invoice_date', '-id').select_related('tenant').prefetch_related('items__product')
    for inv in ordered_invoices:
        items_list = []
        for item in inv.items.all():
            items_list.append(f"- {item.product.name}: {item.quantity} Qty @ Rs. {item.sale_rate}")
        items_text = "\n".join(items_list)
        
        tenant_name = inv.tenant.company_name if inv.tenant else "easyPharma"
        text = (
            f"Dear {inv.customer.name},\n\n"
            f"Thank you for billing with *{tenant_name}*.\n\n"
            f"Your Invoice *{inv.invoice_number}* dated *{inv.invoice_date.strftime('%d-%m-%Y')}* is ready.\n\n"
            f"*Items Billed*:\n{items_text}\n\n"
            f"*Total Payable*: *Rs. {inv.net_amount}*\n\n"
            f"We look forward to serving you again."
        )
        inv.whatsapp_url = f"https://wa.me/{inv.customer.mobile}?text={urllib.parse.quote(text)}"

    context = {
        'invoices': ordered_invoices,
        'customers': customers,
        'start_date': start_date_str,
        'end_date': end_date_str,
        'selected_customer': customer_id,
        'page_title': 'Bulk Email Sales Bills',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'sale/invoice_email_bulk.html', context)


@login_required
def delivery_management(request):
    """Show all sales bills created for today and allow authorized staff to complete/cancel delivery."""
    from django.utils import timezone
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context, log_activity
    from django.contrib.auth.models import User

    if not has_feature_access(request.user, 'sales_view'):
        messages.error(request, "Access Denied: You do not have permission to access Delivery Management.")
        return redirect('home')

    tenant = getattr(request, 'tenant', None)
    if not tenant:
        messages.error(request, "No active Tenant/Firm detected.")
        return redirect('home')

    today = timezone.localdate()
    delivery_staff = User.objects.filter(
        profile__tenant=tenant,
        profile__role__in=['Delivery Boy', 'Salesman', 'MR']
    ).select_related('profile').order_by('username')
    areas = AreaMaster.objects.all().order_by('city')
    selected_area = request.GET.get('area', '')
    selected_staff = request.GET.get('staff', '')
    selected_status = request.GET.get('status', '')

    # Show every invoice for the current business date, not only Pending bills.
    orders = SalesInvoice.objects.filter(
        tenant=tenant,
        invoice_date=today
    ).select_related('customer', 'customer__area', 'assigned_delivery_boy', 'assigned_delivery_boy__profile')

    if selected_area:
        orders = orders.filter(customer__area_id=selected_area)
    if selected_staff:
        orders = orders.filter(assigned_delivery_boy_id=selected_staff)
    if selected_status in ['Pending', 'Delivered', 'Cancelled']:
        orders = orders.filter(status=selected_status)

    if request.method == 'POST':
        action = request.POST.get('action')
        invoice_id = request.POST.get('invoice_id')

        if action == 'update_status' and invoice_id:
            new_status = request.POST.get('new_status')
            if new_status not in ['Delivered', 'Cancelled']:
                messages.error(request, "Invalid delivery status.")
            else:
                invoice = get_object_or_404(
                    SalesInvoice.objects.select_for_update() if False else SalesInvoice.objects,
                    id=invoice_id,
                    tenant=tenant,
                    invoice_date=today,
                )
                if invoice.status != 'Pending':
                    messages.warning(request, f"Bill {invoice.invoice_number} is already {invoice.status.lower()}.")
                else:
                    old_status = invoice.status
                    invoice.status = new_status
                    invoice.save(update_fields=['status'])
                    messages.success(request, f"Bill {invoice.invoice_number} marked as {new_status}.")
                    try:
                        log_activity(
                            request,
                            action='UPDATE_STATUS',
                            model_name='SalesInvoice',
                            object_id=invoice.id,
                            object_repr=invoice.invoice_number,
                            description=f"Updated today's delivery status from {old_status} to {new_status}."
                        )
                    except Exception:
                        pass
        elif action == 'assign':
            staff_id = request.POST.get('delivery_staff')
            invoice_ids = request.POST.getlist('invoice_ids')
            if invoice_id:
                invoice_ids.append(invoice_id)
            invoice_ids = list(dict.fromkeys(value for value in invoice_ids if value))
            try:
                staff_user = User.objects.get(
                    id=staff_id,
                    profile__tenant=tenant,
                    profile__role__in=['Delivery Boy', 'Salesman', 'MR'],
                )
                assigned_count = SalesInvoice.objects.filter(
                    id__in=invoice_ids,
                    tenant=tenant,
                    invoice_date=today,
                    status='Pending',
                ).update(assigned_delivery_boy=staff_user)
                if assigned_count:
                    messages.success(request, f"{assigned_count} bill(s) assigned to {staff_user.username}.")
                else:
                    messages.warning(request, "No eligible pending bills were selected for assignment.")
            except (User.DoesNotExist, TypeError, ValueError):
                messages.error(request, "Selected staff member does not belong to this firm.")

        return redirect(request.get_full_path())

    # KPI counts follow the active area/staff/status filters.
    total_orders_count = orders.count()
    pending_orders_count = orders.filter(status='Pending').count()
    completed_orders_count = orders.filter(status='Delivered').count()
    cancelled_orders_count = orders.filter(status='Cancelled').count()

    context = {
        'orders': orders.order_by('status', 'invoice_date', 'id'),
        'unassigned_invoices': orders.filter(assigned_delivery_boy__isnull=True),
        'total_orders_count': total_orders_count,
        'pending_orders_count': pending_orders_count,
        'completed_orders_count': completed_orders_count,
        'cancelled_orders_count': cancelled_orders_count,
        'delivery_staff': delivery_staff,
        'areas': areas,
        'selected_area': selected_area,
        'selected_staff': selected_staff,
        'selected_status': selected_status,
        'today': today,
        'page_title': 'Delivery Management',
        'user_perms': get_user_permissions_context(request.user),
    }
    return render(request, 'sale/delivery_management.html', context)
