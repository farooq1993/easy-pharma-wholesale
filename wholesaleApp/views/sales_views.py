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

        # 1. Pre-validate stock availability & pharma compliance (no expired medicine sales)
        validated_batches = []
        for i in range(len(product_ids)):
            product_id = int(product_ids[i])
            batch_id = batch_ids[i]
            qty = Decimal(quantities[i])
            free_qty = Decimal(free_quantities[i]) if free_quantities[i] else Decimal('0.0000')
            total_requested = qty + free_qty
            
            batch = ProductBatch.objects.select_related('product').filter(
                id=int(batch_id),
                product_id=product_id,
                product__status=True,
                product__is_deleted=False,
            ).first()
            if not batch:
                messages.error(request, "A product and batch do not match or are no longer available. Please select them again.")
                return redirect('invoice_create')
            validated_batches.append(batch)
            if batch.expiry_date and batch.expiry_date < parsed_date:
                messages.error(
                    request,
                    f"Pharma Compliance Violation: Cannot sell expired product! '{batch.product.name}' (Batch: {batch.batch_number}) expired on {batch.expiry_date.strftime('%d/%m/%Y')}."
                )
                return redirect('invoice_create')
            if batch.quantity < total_requested:
                messages.error(request, f"Insufficient stock for {batch.product.name} (Batch: {batch.batch_number}). Available: {batch.quantity}, Requested: {total_requested}")
                return redirect('invoice_create')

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
        
        cn_adjusted = Decimal(request.POST.get('cn_adjusted', 0) or 0)
        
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
            
            batch = validated_batches[i]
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
                is_retail=is_retail
            )
            
            # Deduct Batch Inventory stock
            batch.quantity -= total_requested
            batch.save()
            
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
        customer_id = request.POST.get('customer')
        if not customer_id:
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
            batch = item.batch
            batch.quantity += (item.quantity + item.free_quantity)
            batch.save()
            
        # Parse invoice_date to date object
        if isinstance(invoice_date, str):
            parsed_date = datetime.datetime.strptime(invoice_date, '%Y-%m-%d').date()
        else:
            parsed_date = invoice_date

        # 2. Check if new items have sufficient stock and are compliant with pharma expiry rules
        for i in range(len(product_ids)):
            batch_id = batch_ids[i]
            qty = Decimal(quantities[i])
            free_qty = Decimal(free_quantities[i]) if free_quantities[i] else Decimal('0.0000')
            
            batch = ProductBatch.objects.get(id=batch_id)
            if batch.expiry_date and batch.expiry_date < parsed_date:
                # Rollback temporary stock changes
                for old_item in old_items:
                    obatch = old_item.batch
                    obatch.quantity -= (old_item.quantity + old_item.free_quantity)
                    obatch.save()
                messages.error(
                    request,
                    f"Pharma Compliance Violation: Cannot sell expired product! '{batch.product.name}' (Batch: {batch.batch_number}) expired on {batch.expiry_date.strftime('%d/%m/%Y')}."
                )
                return redirect('invoice_edit', pk=pk)

            if batch.quantity < (qty + free_qty):
                # Rollback temporary stock changes by restoring them back to old state
                for old_item in old_items:
                    obatch = old_item.batch
                    obatch.quantity -= (old_item.quantity + old_item.free_quantity)
                    obatch.save()
                messages.error(request, f"Insufficient stock for batch {batch.batch_number}! Available: {batch.quantity}")
                return redirect('invoice_edit', pk=pk)
                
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
                is_retail=is_retail
            )
            # Deduct stock
            batch.quantity -= (qty + free_qty)
            batch.save()
            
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
    from wholesaleApp.models.financial_year import is_date_in_closed_fy
    if is_date_in_closed_fy(invoice.invoice_date):
        messages.error(request, "Action Denied: This invoice falls within a closed Financial Year and cannot be deleted.")
        return redirect('invoice_list')
    
    # 1. Restore inventory stock
    for item in invoice.items.all().select_related('batch'):
        batch = item.batch
        batch.quantity += (item.quantity + item.free_quantity)
        batch.save()
        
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
def sales_return_list(request):
    from wholesaleApp.models import SalesReturn
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context
    if not has_feature_access(request.user, 'sales_return_view'):
        messages.error(request, "Access Denied: You do not have permission to view Sales Returns.")
        return redirect('home')
        
    returns = SalesReturn.objects.all().select_related('customer')
    context = {
        'returns': returns,
        'page_title': 'Sales Returns',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'sale/return_list.html', context)


@transaction.atomic
def sales_return_create(request):
    from wholesaleApp.models import SalesReturn, SalesReturnItem, CustomerMaster, ProductMaster, ProductBatch
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context, log_activity
    if not has_feature_access(request.user, 'sales_return_create'):
        messages.error(request, "Access Denied: You do not have permission to create Sales Returns.")
        return redirect('sales_return_list')
    
    customers = CustomerMaster.objects.filter(status=True, is_deleted=False)
    products = ProductMaster.objects.filter(status=True, is_deleted=False)
    
    if request.method == 'POST':
        customer_id = request.POST.get('customer')
        return_number = request.POST.get('return_number')
        return_date = request.POST.get('return_date')
        from wholesaleApp.models.financial_year import is_date_in_closed_fy
        if is_date_in_closed_fy(return_date):
            messages.error(request, "Action Denied: The selected return date falls within a closed Financial Year.")
            return redirect('sales_return_list')
        gross_amount = Decimal(request.POST.get('gross_amount', 0))
        gst_amount = Decimal(request.POST.get('gst_amount', 0))
        net_amount = Decimal(request.POST.get('net_amount', 0))
        remarks = request.POST.get('remarks', '')
        
        customer = get_object_or_404(CustomerMaster, id=customer_id)
        
        # Create return
        s_return = SalesReturn.objects.create(
            customer=customer,
            return_number=return_number,
            return_date=return_date,
            gross_amount=gross_amount,
            gst_amount=gst_amount,
            net_amount=net_amount,
            remarks=remarks,
            created_by=request.user if request.user.is_authenticated else None
        )
        
        # Parse return items
        product_ids = request.POST.getlist('product[]')
        batch_ids = request.POST.getlist('batch[]')
        sale_rates = request.POST.getlist('sale_rate[]')
        quantities = request.POST.getlist('quantity[]')
        totals = request.POST.getlist('total_amount[]')
        
        for i in range(len(product_ids)):
            prod_id = product_ids[i]
            batch_id = batch_ids[i]
            s_rate = Decimal(sale_rates[i])
            qty = int(quantities[i])
            total_val = Decimal(totals[i])
            
            batch = get_object_or_404(ProductBatch, id=batch_id)
            
            # Create Sales Return Item
            SalesReturnItem.objects.create(
                sales_return=s_return,
                product_id=prod_id,
                batch=batch,
                sale_rate=s_rate,
                quantity=qty,
                total_amount=total_val
            )
            
            # Restore stock (add back to inventory)
            batch.quantity += qty
            batch.save()
            
        # Deduct return value from Customer Balance (reduces their outstanding dues)
        customer.opening_balance -= net_amount
        customer.save()
        
        log_activity(
            request,
            action='CREATE',
            model_name='SalesReturn',
            object_id=s_return.id,
            object_repr=s_return.return_number,
            description=f"Recorded sales return from {customer.name} for ₹{net_amount}"
        )
        
        messages.success(request, f"Sales Return '{return_number}' recorded successfully.")
        from wholesaleApp.utils.list_helpers import invalidate_list_cache
        invalidate_list_cache('product_batches')
        invalidate_list_cache('cust_credit_notes')
        return redirect('sales_return_list')
        
    context = {
        'customers': customers,
        'products': products,
        'page_title': 'New Sales Return',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'sale/return_form.html', context)


@transaction.atomic
def sales_return_delete(request, pk):
    from wholesaleApp.models import SalesReturn, ProductBatch
    from wholesaleApp.views.security_helpers import has_feature_access, log_activity
    if not has_feature_access(request.user, 'sales_return_delete'):
        messages.error(request, "Access Denied: You do not have permission to delete Sales Returns.")
        return redirect('sales_return_list')
    
    s_return = get_object_or_404(SalesReturn, pk=pk)
    from wholesaleApp.models.financial_year import is_date_in_closed_fy
    if is_date_in_closed_fy(s_return.return_date):
        messages.error(request, "Action Denied: This return falls within a closed Financial Year and cannot be deleted.")
        return redirect('sales_return_list')
    customer = s_return.customer
    
    # Revert inventory stock restoration
    for item in s_return.items.all().select_related('batch'):
        batch = item.batch
        batch.quantity = max(0, batch.quantity - item.quantity)
        batch.save()
        
    # Add amount back to customer balance (outstanding dues increase back)
    customer.opening_balance += s_return.net_amount
    customer.save()
    
    log_activity(
        request,
        action='DELETE',
        model_name='SalesReturn',
        object_id=s_return.id,
        object_repr=s_return.return_number,
        description=f"Deleted sales return from {customer.name} and adjusted stock"
    )
    
    s_return.delete()
    from wholesaleApp.utils.list_helpers import invalidate_list_cache
    invalidate_list_cache('product_batches')
    invalidate_list_cache('cust_credit_notes')
    messages.success(request, "Sales return deleted, stock reverted and customer balance adjusted.")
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
