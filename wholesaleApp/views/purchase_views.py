from django.core.exceptions import ValidationError
from wholesaleApp.utils.validators import (
    check_purchase_reversal, message_of, validate_batch_update, validate_payment,
    validate_purchase, validate_purchase_return,
)
from asyncio.log import logger

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse
from decimal import Decimal
import json
from wholesaleApp.models import (
    SupplierMaster,
    CompanyMaster,
    ProductTypeMaster,
    ProductMaster,
    ProductBatch,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderReceipt,
    PurchaseOrderReceiptItem,
    PurchaseEntry,
    PurchaseEntryItem
)


def _supplier_state_context(request, supplier_queryset):
    from wholesaleApp.utils.gst import GST_STATE_CHOICES, gst_state_code

    suppliers = list(supplier_queryset)
    for supplier in suppliers:
        supplier.gst_state_code = gst_state_code(
            gstin=supplier.gstin,
            state_code=supplier.state_code,
            state_name=supplier.state,
        ) or ''

    tenant = getattr(request, 'tenant', None)
    tenant_state_code = gst_state_code(
        gstin=getattr(tenant, 'gstin', None),
        state_code=getattr(tenant, 'state_code', None),
    ) or ''
    return {
        'suppliers': suppliers,
        'state_choices': GST_STATE_CHOICES,
        'tenant_state_code': tenant_state_code,
    }


# ==================== AJAX API ENDPOINTS ====================
@login_required
def get_product_details(request, pk):
    """API endpoint to get product details like GST rate and packaging."""
    product = get_object_or_404(ProductMaster, pk=pk, is_deleted=False)
    data = {
        'id': product.id,
        'name': product.name,
        'pack_size': product.pack_size,
        'gst_rate': float(product.gst_rate),
        'hsn_code': product.hsn_code or ''
    }
    return JsonResponse(data)



@login_required
def po_last_purchase_rate(request):
    """Return the latest purchase rate for a product from the selected supplier."""
    from django.views.decorators.http import require_GET

    supplier_id = (request.GET.get('supplier_id') or '').strip()
    product_id = (request.GET.get('product_id') or '').strip()
    if not supplier_id.isdigit() or not product_id.isdigit():
        return JsonResponse({'found': False, 'message': 'Select a supplier and medicine.'}, status=400)

    supplier = get_object_or_404(SupplierMaster, pk=int(supplier_id), status=True, is_deleted=False)
    product = get_object_or_404(ProductMaster, pk=int(product_id), is_deleted=False)

    # Both models are tenant-scoped; the history query is restricted to the
    # same supplier + product and ordered by the actual supplier invoice date.
    last_item = (
        PurchaseEntryItem.objects
        .filter(product=product, purchase_entry__supplier=supplier)
        .select_related('purchase_entry')
        .order_by('-purchase_entry__invoice_date', '-purchase_entry_id', '-id')
        .first()
    )

    if not last_item:
        return JsonResponse({
            'found': False,
            'supplier_id': supplier.id,
            'product_id': product.id,
            'message': 'No previous purchase from this supplier.',
        })

    invoice = last_item.purchase_entry
    return JsonResponse({
        'found': True,
        'supplier_id': supplier.id,
        'product_id': product.id,
        'purchase_rate': str(last_item.purchase_rate),
        'invoice_date': invoice.invoice_date.isoformat() if invoice.invoice_date else '',
        'invoice_number': invoice.invoice_number or '',
        'purchase_unit': last_item.purchase_unit or '',
    })



@login_required
def api_supplier_purchase_orders(request):
    """List open purchase orders and their outstanding lines for a supplier."""
    from wholesaleApp.views.security_helpers import has_feature_access
    if not has_feature_access(request.user, 'purchase_create'):
        return JsonResponse({'status': 'error', 'message': 'You do not have permission to create purchase entries.'}, status=403)

    supplier_id = (request.GET.get('supplier_id') or '').strip()
    if not supplier_id.isdigit():
        return JsonResponse({'status': 'error', 'message': 'Select a valid supplier.'}, status=400)

    supplier = get_object_or_404(
        SupplierMaster.objects.filter(status=True, is_deleted=False),
        pk=int(supplier_id),
    )
    orders = (
        PurchaseOrder.objects
        .filter(supplier=supplier, status__in=['Sent', 'Partially Received'])
        .prefetch_related('items__product')
        .order_by('-po_date', '-id')
    )

    results = []
    for order in orders:
        lines = []
        for item in order.items.all():
            pending = max(0, int(item.quantity or 0) - int(item.received_quantity or 0))
            if pending <= 0:
                continue
            product = item.product
            lines.append({
                'po_item_id': item.id,
                'product_id': product.id,
                'product_name': product.name,
                'pack_size': product.pack_size or '',
                'gst_rate': str(product.gst_rate or 0),
                'units_per_strip': int(product.units_per_strip or 1),
                'strips_per_box': int(product.strips_per_box or 1),
                'ordered_quantity': int(item.quantity),
                'received_quantity': int(item.received_quantity or 0),
                'pending_quantity': pending,
                'expected_rate': str(item.expected_rate),
            })
        if lines:
            results.append({
                'id': order.id,
                'supplier_id': supplier.id,
                'po_number': order.po_number,
                'po_date': order.po_date.isoformat() if order.po_date else '',
                'status': order.status,
                'items': lines,
                'pending_item_count': len(lines),
                'pending_quantity': sum(line['pending_quantity'] for line in lines),
            })

    return JsonResponse({'status': 'success', 'supplier': supplier.name, 'purchase_orders': results})


# ==================== PURCHASE ORDER VIEWS ====================
@login_required
def po_list(request):
    from wholesaleApp.views.security_helpers import has_feature_access
    from django.core.paginator import Paginator
    from django.db.models import Q, Count, Sum
    import urllib.parse

    if not has_feature_access(request.user, 'po_view'):
        messages.error(request, "Access Denied: You do not have permission to view Purchase Orders.")
        return redirect('home')

    search = (request.GET.get('q') or '').strip()
    status_filter = (request.GET.get('status') or '').strip()
    supplier_filter = (request.GET.get('supplier') or '').strip()

    base_orders = PurchaseOrder.objects.all().select_related(
        'supplier', 'tenant', 'created_by'
    ).prefetch_related('items__product')

    summary = base_orders.aggregate(
        total=Count('id'),
        draft=Count('id', filter=Q(status='Draft')),
        sent=Count('id', filter=Q(status='Sent')),
        partially_received=Count('id', filter=Q(status='Partially Received')),
        completed=Count('id', filter=Q(status='Completed')),
        cancelled=Count('id', filter=Q(status='Cancelled')),
        value=Sum('net_amount', filter=Q(status__in=['Draft', 'Sent', 'Partially Received'])),
    )

    orders = base_orders
    if search:
        orders = orders.filter(
            Q(po_number__icontains=search) |
            Q(supplier__name__icontains=search) |
            Q(items__product__name__icontains=search)
        ).distinct()
    if status_filter in {'Draft', 'Sent', 'Partially Received', 'Completed', 'Cancelled'}:
        orders = orders.filter(status=status_filter)
    if supplier_filter.isdigit():
        orders = orders.filter(supplier_id=int(supplier_filter))

    orders = orders.order_by('-po_date', '-id')
    paginator = Paginator(orders, 25)
    page_obj = paginator.get_page(request.GET.get('page'))

    for order in page_obj.object_list:
        items_list = [
            f"- {item.product.name}: {item.quantity} packs"
            for item in order.items.all()
        ]
        tenant_name = order.tenant.company_name if order.tenant else "easyPharma"
        message_text = (
            f"Hello {order.supplier.name},\\n\\n"
            f"Please find Purchase Order *{order.po_number}* from *{tenant_name}*.\\n\\n"
            f"*Items Ordered*:\\n" + "\\n".join(items_list) +
            f"\\n\\n*Total Expected Value*: Rs. {order.net_amount}\\n\\n"
            "Please confirm the order."
        )
        mobile = ''.join(ch for ch in (order.supplier.mobile or '') if ch.isdigit())
        order.whatsapp_url = (
            f"https://wa.me/{mobile}?text={urllib.parse.quote(message_text)}"
            if mobile else ""
        )
        order.item_count = len(items_list)

    suppliers = SupplierMaster.objects.filter(
        status=True, is_deleted=False
    ).only('id', 'name').order_by('name')

    return render(request, 'purchase/po_list.html', {
        'orders': page_obj.object_list,
        'page_obj': page_obj,
        'paginator': paginator,
        'suppliers': suppliers,
        'summary': summary,
        'q': search,
        'status_filter': status_filter,
        'supplier_filter': supplier_filter,
        'page_title': 'Purchase Orders',
    })


@login_required
@transaction.atomic
def po_create(request):
    from wholesaleApp.views.security_helpers import has_feature_access
    from django.utils import timezone
    from django.core.exceptions import ValidationError
    from django.db import IntegrityError
    from decimal import InvalidOperation
    import uuid

    if not has_feature_access(request.user, 'po_create'):
        messages.error(request, "Access Denied: You do not have permission to create Purchase Orders.")
        return redirect('po_list')

    suppliers = SupplierMaster.objects.filter(
        status=True, is_deleted=False
    ).order_by('name')
    products = ProductMaster.objects.filter(
        status=True, is_deleted=False
    ).order_by('name')

    today = timezone.localdate()
    auto_po_number = f"PO-{today:%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
    errors = []
    initial_rows = []
    form_values = {
        'po_number': auto_po_number,
        'po_date': today.isoformat(),
        'supplier': '',
    }

    if request.method == 'POST':
        supplier_id = (request.POST.get('supplier') or '').strip()
        po_date = (request.POST.get('po_date') or '').strip()
        po_number = (request.POST.get('po_number') or '').strip() or auto_po_number
        product_ids = request.POST.getlist('product[]')
        quantities = request.POST.getlist('quantity[]')
        expected_rates = request.POST.getlist('expected_rate[]')
        form_values = {'po_number': po_number, 'po_date': po_date, 'supplier': supplier_id}

        if not supplier_id.isdigit():
            errors.append("Select a valid supplier.")
        else:
            supplier = suppliers.filter(pk=int(supplier_id)).first()
            if not supplier:
                errors.append("Selected supplier is inactive or unavailable.")

        from django.utils.dateparse import parse_date
        parsed_po_date = parse_date(po_date) if po_date else None
        if not parsed_po_date:
            errors.append("Enter a valid purchase order date.")

        if not po_number:
            errors.append("Purchase order number is required.")
        elif PurchaseOrder.objects.filter(po_number__iexact=po_number).exists():
            errors.append(f"Purchase Order number '{po_number}' already exists.")

        if not product_ids:
            errors.append("Add at least one medicine to the purchase order.")
        if not (len(product_ids) == len(quantities) == len(expected_rates)):
            errors.append("Some item rows are incomplete. Please review the order items.")

        seen_products = set()
        valid_lines = []
        for index, product_id in enumerate(product_ids):
            row = {
                'product': product_id,
                'quantity': quantities[index] if index < len(quantities) else '1',
                'expected_rate': expected_rates[index] if index < len(expected_rates) else '',
            }
            initial_rows.append(row)

            if not product_id.isdigit():
                errors.append(f"Row {index + 1}: select a valid medicine.")
                continue
            if product_id in seen_products:
                errors.append(f"Row {index + 1}: the same medicine is added more than once. Combine its quantity into one row.")
                continue
            seen_products.add(product_id)

            product = products.filter(pk=int(product_id)).first()
            if not product:
                errors.append(f"Row {index + 1}: selected medicine is inactive or unavailable.")
                continue

            try:
                qty = int(quantities[index])
                if qty <= 0:
                    raise ValueError
            except (ValueError, TypeError, IndexError):
                errors.append(f"Row {index + 1}: quantity must be a whole number greater than zero.")
                continue

            try:
                rate = Decimal(expected_rates[index])
                if not rate.is_finite() or rate < 0 or rate > Decimal('9999999999.99'):
                    raise InvalidOperation
            except (InvalidOperation, ValueError, TypeError, IndexError):
                errors.append(f"Row {index + 1}: enter a valid non-negative expected purchase rate.")
                continue

            valid_lines.append((product, qty, rate))

        if not errors:
            try:
                po = PurchaseOrder.objects.create(
                    po_number=po_number,
                    supplier=supplier,
                    po_date=parsed_po_date,
                    # A PO is Draft until the user actually sends it to the supplier.
                    status='Draft',
                    created_by=request.user,
                )
                net_amount = Decimal('0.00')
                for product, qty, rate in valid_lines:
                    line_total = (Decimal(qty) * rate).quantize(Decimal('0.01'))
                    net_amount += line_total
                    PurchaseOrderItem.objects.create(
                        purchase_order=po,
                        product=product,
                        quantity=qty,
                        expected_rate=rate,
                        total_amount=line_total,
                    )
                po.net_amount = net_amount.quantize(Decimal('0.01'))
                po.save(update_fields=['net_amount'])
                messages.success(
                    request,
                    f"Purchase Order {po.po_number} saved as Draft. Review it and send it to the supplier."
                )
                return redirect('po_list')
            except IntegrityError:
                errors.append("This Purchase Order number already exists. Please generate a new PO number and try again.")

    context = {
        'suppliers': suppliers,
        'products': products,
        'auto_po_number': auto_po_number,
        'form_values': form_values,
        'initial_rows': initial_rows,
        'form_errors': errors,
        'page_title': 'Create Purchase Order',
    }
    return render(request, 'purchase/po_form.html', context)


@login_required
def po_receive(request, pk):
    """Legacy URL: goods receiving is now completed through supplier Purchase Entry."""
    from django.urls import reverse

    from wholesaleApp.views.security_helpers import has_feature_access
    if not has_feature_access(request.user, 'purchase_create'):
        messages.error(request, "You do not have permission to record Purchase Entries.")
        return redirect('po_list')

    po = get_object_or_404(
        PurchaseOrder.objects.select_related('supplier'),
        pk=pk,
        status__in=['Sent', 'Partially Received'],
    )
    messages.info(
        request,
        f"Create the supplier invoice for {po.po_number}. Add the received batch, expiry, MRP and actual purchase rate before stock is posted."
    )
    return redirect(f"{reverse('purchase_entry_create')}?po_id={po.pk}")


@login_required
@transaction.atomic
def po_mark_sent(request, pk):
    from wholesaleApp.views.security_helpers import has_feature_access
    if request.method != 'POST':
        return redirect('po_list')
    if not has_feature_access(request.user, 'po_create'):
        messages.error(request, "You do not have permission to update Purchase Orders.")
        return redirect('po_list')
    po = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=pk)
    if po.status != 'Draft' or not po.items.exists():
        messages.error(request, "Only a Draft order containing items can be marked as Sent.")
    else:
        po.status = 'Sent'
        po.save(update_fields=['status', 'updated_at'])
        messages.success(request, f"{po.po_number} marked as Sent.")
    return redirect('po_list')



ALLOWED_PURCHASE_BILL_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.pdf'}
MAX_PURCHASE_BILL_SIZE = 10 * 1024 * 1024  # 10 MB

def _validate_purchase_bill_upload(uploaded_file):
    """Validate supplier bill attachments before writing stock/accounting records."""
    if not uploaded_file:
        return None
    import os
    extension = os.path.splitext(uploaded_file.name)[1].lower()
    if extension not in ALLOWED_PURCHASE_BILL_EXTENSIONS:
        return "Only JPG, PNG, WEBP images or PDF supplier bills are allowed."
    if uploaded_file.size > MAX_PURCHASE_BILL_SIZE:
        return "Supplier bill attachment must be 10 MB or smaller."
    content_type = (getattr(uploaded_file, 'content_type', '') or '').lower()
    allowed_types = {'image/jpeg', 'image/png', 'image/webp', 'application/pdf'}
    if content_type and content_type not in allowed_types:
        return "The uploaded file type is not supported. Please upload a bill image or PDF."
    return None

# ==================== PURCHASE ENTRY (INVOICE) VIEWS ====================
@login_required
def purchase_entry_list(request):
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context
    from wholesaleApp.utils.list_helpers import paginate_queryset, invalidate_list_cache
    from django.db.models import Q, Sum

    if not (has_feature_access(request.user, 'purchase_view') or has_feature_access(request.user, 'purchase_create')):
        messages.error(request, "Access Denied: You do not have permission to view Purchase Entries.")
        return redirect('home')

    # Query Parameters
    q = request.GET.get('q', '').strip()
    from_date = request.GET.get('from_date', '').strip()
    to_date = request.GET.get('to_date', '').strip()
    payment_type = request.GET.get('payment_type', '').strip()
    supplier_id = request.GET.get('supplier', '').strip()

    # Base Queryset
    entries = PurchaseEntry.objects.all().select_related('supplier', 'created_by')

    # Search filter
    if q:
        entries = entries.filter(
            Q(invoice_number__icontains=q) |
            Q(supplier__name__icontains=q)
        )

    # Date Range filter
    if from_date:
        entries = entries.filter(invoice_date__gte=from_date)
    if to_date:
        entries = entries.filter(invoice_date__lte=to_date)

    # Payment Type filter
    if payment_type in ['Cash', 'Credit']:
        entries = entries.filter(payment_type=payment_type)

    # Supplier filter
    if supplier_id and supplier_id.isdigit():
        entries = entries.filter(supplier_id=int(supplier_id))

    # Aggregates across filtered dataset
    summary = entries.aggregate(
        total_gross=Sum('gross_amount'),
        total_discount=Sum('discount_amount'),
        total_gst=Sum('gst_amount'),
        total_net=Sum('net_amount'),
    )

    # Sorting
    entries = entries.order_by('-invoice_date', '-id')

    # Pagination
    page_data = paginate_queryset(request, entries, default_per_page=25)

    # Filter Suppliers dropdown list
    filter_suppliers = SupplierMaster.objects.filter(is_deleted=False).only('id', 'name').order_by('name')

    context = {
        'page_obj': page_data['page_obj'],
        'paginator': page_data['paginator'],
        'extra_query': page_data['extra_query'],
        'per_page': page_data['per_page'],
        'total_count': page_data['total_count'],
        'summary': summary,
        'filter_suppliers': filter_suppliers,
        'q': q,
        'from_date': from_date,
        'to_date': to_date,
        'payment_type': payment_type,
        'supplier_id': supplier_id,
        'page_title': 'Purchase Entries (Supplier Bills)',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'purchase/entry_list.html', context)

@login_required
@transaction.atomic
def purchase_entry_create(request):
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context
    if not has_feature_access(request.user, 'purchase_create'):
        messages.error(request, "Access Denied: You do not have permission to record Purchase Entries.")
        return redirect('home')
        
    suppliers = SupplierMaster.objects.filter(status=True, is_deleted=False).order_by('name')
    products = ProductMaster.objects.filter(status=True, is_deleted=False).select_related('company', 'product_type').prefetch_related('batches').order_by('name')
    companies = CompanyMaster.objects.filter(status=True, is_deleted=False).order_by('name')
    product_types = ProductTypeMaster.objects.filter(status=True, is_deleted=False).order_by('name')
    
    if request.method == 'POST':
        supplier_id = request.POST.get('supplier')
        invoice_number = (request.POST.get('invoice_number') or '').strip()
        if not invoice_number:
            messages.error(request, "Validation Error: Invoice number is required.")
            return redirect('purchase_entry_create')
            
        existing_invoice = PurchaseEntry.objects.filter(invoice_number__iexact=invoice_number).first()
        if existing_invoice:
            messages.error(
                request,
                f"Duplicate Invoice Error: Invoice No. '{invoice_number}' already exists in the system! (Recorded on {existing_invoice.invoice_date.strftime('%d-%m-%Y')} from supplier '{existing_invoice.supplier.name}'). Duplicate invoice numbers are not allowed."
            )
            return redirect('purchase_entry_create')

        invoice_date = request.POST.get('invoice_date')
        from wholesaleApp.models.financial_year import is_date_in_closed_fy
        if is_date_in_closed_fy(invoice_date):
            messages.error(request, "Action Denied: The selected invoice date falls within a closed Financial Year.")
            return redirect('purchase_entry_list')
        bill_attachment = request.FILES.get('bill_attachment')
        upload_error = _validate_purchase_bill_upload(bill_attachment)
        if upload_error:
            messages.error(request, upload_error)
            return redirect('purchase_entry_create')

        try:
            validate_purchase(request.POST)
        except ValidationError as error:
            messages.error(request, message_of(error))
            return redirect('purchase_entry_create')
        from django.utils.dateparse import parse_date
        product_ids = request.POST.getlist('product[]')
        batches = request.POST.getlist('batch_number[]')
        expiries = request.POST.getlist('expiry_date[]')

        # Optional source PO: a supplier invoice may fulfil a sent/partially
        # received PO. Validate every linked line and prevent receiving more
        # billed stock units than remain on that exact PO line.
        source_po_id = (request.POST.get('purchase_order_id') or '').strip()
        source_po = None
        po_item_ids = request.POST.getlist('po_item_id[]')
        if len(po_item_ids) < len(product_ids):
            po_item_ids.extend([''] * (len(product_ids) - len(po_item_ids)))

        po_items_by_id = {}
        po_receipt_deltas = {}
        if source_po_id:
            if not source_po_id.isdigit():
                messages.error(request, "Invalid Purchase Order selected.")
                return redirect('purchase_entry_create')
            source_po = get_object_or_404(
                PurchaseOrder.objects.select_for_update(),
                pk=int(source_po_id),
                status__in=['Sent', 'Partially Received'],
            )
            if str(source_po.supplier_id) != str(supplier_id):
                messages.error(request, "Selected Purchase Order does not belong to the selected supplier.")
                return redirect('purchase_entry_create')
            po_items_by_id = {
                str(item.id): item
                for item in PurchaseOrderItem.objects.select_for_update().filter(
                    purchase_order=source_po
                ).select_related('product')
            }
        elif any(value.strip() for value in po_item_ids):
            messages.error(request, "Select the source Purchase Order before importing its items.")
            return redirect('purchase_entry_create')

        for row_index, po_item_id in enumerate(po_item_ids):
            po_item_id = (po_item_id or '').strip()
            if not po_item_id:
                continue
            po_item = po_items_by_id.get(po_item_id)
            if not source_po or not po_item:
                messages.error(request, f"Row {row_index + 1}: PO item does not belong to the selected Purchase Order.")
                return redirect('purchase_entry_create')
            if row_index >= len(product_ids) or str(product_ids[row_index]) != str(po_item.product_id):
                messages.error(request, f"Row {row_index + 1}: imported medicine does not match its Purchase Order line.")
                return redirect('purchase_entry_create')

            try:
                billed_qty = int(request.POST.getlist('quantity[]')[row_index])
                unit_value = (request.POST.getlist('purchase_unit[]')[row_index] or 'STRIP').upper()
                factor = max(1, int(po_item.product.strips_per_box or 1)) if unit_value == 'BOX' else 1
                billed_stock_qty = billed_qty * factor
                if billed_qty <= 0:
                    raise ValueError
            except (ValueError, TypeError, IndexError):
                messages.error(request, f"Row {row_index + 1}: invalid received quantity for PO item.")
                return redirect('purchase_entry_create')

            po_receipt_deltas[po_item.id] = po_receipt_deltas.get(po_item.id, 0) + billed_stock_qty

        for po_item_id, billed_stock_qty in po_receipt_deltas.items():
            po_item = po_items_by_id[str(po_item_id)]
            pending_qty = max(0, int(po_item.quantity) - int(po_item.received_quantity or 0))
            if billed_stock_qty > pending_qty:
                messages.error(
                    request,
                    f"{po_item.product.name}: invoice quantity ({billed_stock_qty} packs) exceeds the PO pending quantity ({pending_qty} packs)."
                )
                return redirect('purchase_entry_create')

        if source_po and not po_receipt_deltas:
            messages.error(request, "Import at least one outstanding Purchase Order item before saving this invoice.")
            return redirect('purchase_entry_create')

        payment_type = request.POST.get('payment_type', 'Credit')
        gross_amount = Decimal(request.POST.get('gross_amount', 0))
        discount_amount = Decimal(request.POST.get('discount_amount', 0))
        gst_amount = Decimal(request.POST.get('gst_amount', 0))
        net_amount = Decimal(request.POST.get('net_amount', 0))
        
        # Create the purchase entry
        entry = PurchaseEntry.objects.create(
            purchase_order=source_po,
            supplier_id=supplier_id,
            invoice_number=invoice_number,
            invoice_date=invoice_date,
            bill_attachment_data=bill_attachment.read() if bill_attachment else None,
            bill_attachment_name=bill_attachment.name if bill_attachment else '',
            bill_attachment_content_type=getattr(bill_attachment, 'content_type', '') if bill_attachment else '',
            payment_type=payment_type,
            gross_amount=gross_amount,
            discount_amount=discount_amount,
            gst_amount=gst_amount,
            net_amount=net_amount,
            created_by=request.user if request.user.is_authenticated else None
        )
        
        # Extract item rows (validated above before creating the entry).
        mrps = request.POST.getlist('mrp[]')
        p_rates = request.POST.getlist('purchase_rate[]')
        s_rates = request.POST.getlist('sale_rate[]')
        wholesale_rates = request.POST.getlist('wholesale_rate[]')
        rate_cs = request.POST.getlist('rate_c[]')
        quantities = request.POST.getlist('quantity[]')
        free_quantities = request.POST.getlist('free_quantity[]')
        free_units = request.POST.getlist('free_unit[]')
        purchase_units = request.POST.getlist('purchase_unit[]')
        discounts = request.POST.getlist('discount_percentage[]')
        totals = request.POST.getlist('total_amount[]')
        
        for i in range(len(product_ids)):
            prod_id = product_ids[i]
            batch_no = batches[i].strip()
            exp_date = parse_date(expiries[i].strip())
            mrp_val = Decimal(mrps[i])
            pr_val = Decimal(p_rates[i])
            sr_val = Decimal(s_rates[i])
            wr_val = Decimal(wholesale_rates[i]) if (i < len(wholesale_rates) and wholesale_rates[i]) else Decimal('0.00')
            rc_val = Decimal(rate_cs[i]) if (i < len(rate_cs) and rate_cs[i]) else Decimal('0.00')
            qty = int(quantities[i])
            free_qty = int(free_quantities[i]) if free_quantities[i] else 0
            disc_pct = Decimal(discounts[i]) if discounts[i] else Decimal('0.00')
            total_val = Decimal(totals[i])
            
            product = ProductMaster.objects.get(pk=prod_id, is_deleted=False)
            unit_value = (purchase_units[i] if i < len(purchase_units) else 'STRIP').upper()
            purchase_unit = 'BOX' if unit_value == 'BOX' else 'STRIP'
            free_unit_value = (free_units[i] if i < len(free_units) else purchase_unit).upper()
            free_unit = 'BOX' if free_unit_value == 'BOX' else 'STRIP'
            strips_per_box = max(1, int(product.strips_per_box or 1))
            purchase_factor = strips_per_box if purchase_unit == 'BOX' else 1
            free_factor = strips_per_box if free_unit == 'BOX' else 1
            stock_qty = (Decimal(qty) * Decimal(purchase_factor)) + (Decimal(free_qty) * Decimal(free_factor))
            # JS sends purchase/wholesale/rate-C rates normalized per strip.
            # Do not divide them a second time here. MRP remains unchanged.
            pr_per_strip = pr_val
            sr_per_strip = sr_val
            wr_per_strip = wr_val
            rc_per_strip = rc_val

            PurchaseEntryItem.objects.create(
                purchase_entry=entry,
                purchase_order_item=po_items_by_id.get((po_item_ids[i] or '').strip()) if source_po and (po_item_ids[i] or '').strip() else None,
                product=product, batch_number=batch_no,
                expiry_date=exp_date, mrp=mrp_val, purchase_rate=pr_per_strip,
                sale_rate=sr_per_strip, wholesale_rate=wr_per_strip, rate_c=rc_per_strip,
                quantity=qty, free_quantity=free_qty, purchase_unit=purchase_unit,
                free_unit=free_unit, strips_per_box_snapshot=strips_per_box,
                stock_quantity=stock_qty, discount_percentage=disc_pct, total_amount=total_val
            )

            batch, created = ProductBatch.objects.get_or_create(
                product=product, batch_number=batch_no, expiry_date=exp_date,
                mrp=mrp_val, purchase_rate=pr_per_strip, sale_rate=sr_per_strip,
                defaults={'quantity': 0, 'wholesale_rate': wr_per_strip, 'rate_c': rc_per_strip}
            )
            batch.quantity += stock_qty
            batch.wholesale_rate = wr_per_strip
            batch.rate_c = rc_per_strip
            batch.save()
            
        # Mark the billed quantity against each source PO line. Free quantity
        # adds physical stock, but does not satisfy the supplier's ordered quantity.
        if source_po:
            for po_item_id, billed_stock_qty in po_receipt_deltas.items():
                po_item = po_items_by_id[str(po_item_id)]
                po_item.received_quantity = int(po_item.received_quantity or 0) + billed_stock_qty
                po_item.save(update_fields=['received_quantity'])

            remaining_po_qty = sum(
                max(0, int(item.quantity) - int(item.received_quantity or 0))
                for item in po_items_by_id.values()
            )
            source_po.status = 'Completed' if remaining_po_qty == 0 else 'Partially Received'
            source_po.save(update_fields=['status', 'updated_at'])

        # 3. Update Supplier balance if Credit type
        if entry.payment_type == 'Credit':
            supplier = SupplierMaster.objects.get(id=supplier_id)
            supplier.opening_balance += entry.net_amount
            supplier.save()
            
        from wholesaleApp.views.security_helpers import log_activity
        log_activity(
            request, 'CREATE', 'PurchaseEntry', entry.invoice_number,
            object_id=entry.id,
            description=f"Created Purchase Entry #{entry.invoice_number} from supplier {entry.supplier.name} for Net Amount ₹{entry.net_amount}"
        )
        from wholesaleApp.utils.list_helpers import invalidate_list_cache
        invalidate_list_cache('purchase_entries')
        invalidate_list_cache('product_batches')
            
        messages.success(request, f"Purchase Entry #{entry.invoice_number} recorded successfully! Stock added for {len(product_ids)} items.")
        return redirect('purchase_entry_list')
        
    preselected_po = None
    preselected_supplier_id = ''
    preselected_supplier_name = ''
    requested_po_id = (request.GET.get('po_id') or '').strip()
    if requested_po_id.isdigit():
        preselected_po = PurchaseOrder.objects.filter(
            pk=int(requested_po_id),
            status__in=['Sent', 'Partially Received'],
        ).select_related('supplier').first()
        if preselected_po:
            preselected_supplier_id = str(preselected_po.supplier_id)
            preselected_supplier_name = preselected_po.supplier.name

    context = {
        **_supplier_state_context(request, suppliers),
        'preselected_po': preselected_po,
        'preselected_supplier_id': preselected_supplier_id,
        'preselected_supplier_name': preselected_supplier_name,
        'products': products,
        'companies': companies,
        'product_types': product_types,
        'page_title': 'Add Purchase Entry (Supplier Bill)',
        'user_perms': get_user_permissions_context(request.user),
        'can_view_sensitive_pricing': bool(
            request.user.is_superuser or
            (hasattr(request.user, 'profile') and request.user.profile.is_tenant_admin)
        )
    }
    return render(request, 'purchase/entry_form.html', context)


@login_required

@login_required
def purchase_bill_attachment(request, pk):
    """Stream a private bill only to users with purchase access in the active tenant."""
    from django.http import FileResponse, Http404
    from wholesaleApp.views.security_helpers import has_feature_access

    if not (
        has_feature_access(request.user, 'purchase_view')
        or has_feature_access(request.user, 'purchase_create')
        or has_feature_access(request.user, 'purchase_edit')
    ):
        messages.error(request, "Access denied: you do not have permission to view purchase bills.")
        return redirect('home')

    entry = get_object_or_404(PurchaseEntry, pk=pk)
    if not entry.bill_attachment_data:
        raise Http404("No supplier bill is attached to this purchase entry.")

    from io import BytesIO
    import mimetypes
    import os
    content_type = entry.bill_attachment_content_type or mimetypes.guess_type(entry.bill_attachment_name)[0] or "application/octet-stream"
    safe_name = os.path.basename(entry.bill_attachment_name or f"purchase-bill-{entry.pk}")
    response = FileResponse(
        BytesIO(bytes(entry.bill_attachment_data)),
        content_type=content_type,
        as_attachment=True,
        filename=safe_name,
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response

def purchase_entry_print(request, pk):
    from wholesaleApp.views.security_helpers import has_feature_access
    if not (has_feature_access(request.user, 'purchase_view') or has_feature_access(request.user, 'purchase_create')):
        messages.error(request, "Access Denied: You do not have permission to view Purchase Entries.")
        return redirect('home')
        
    entry = get_object_or_404(PurchaseEntry.objects.select_related('supplier', 'tenant').prefetch_related('items__product'), pk=pk)
    context = {
        'entry': entry,
        'page_title': f"Purchase Voucher - {entry.invoice_number}"
    }
    return render(request, 'purchase/entry_print.html', context)



@login_required
@transaction.atomic
def purchase_entry_edit(request, pk):
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context
    if not has_feature_access(request.user, 'purchase_edit'):
        messages.error(request, "Access Denied: You do not have permission to edit Purchase Entries.")
        return redirect('purchase_entry_list')
        
    entry = get_object_or_404(PurchaseEntry, pk=pk)
    from wholesaleApp.models.financial_year import is_date_in_closed_fy
    if is_date_in_closed_fy(entry.invoice_date):
        messages.error(request, "Action Denied: This purchase entry falls within a closed Financial Year and cannot be modified.")
        return redirect('purchase_entry_list')
    suppliers = SupplierMaster.objects.filter(status=True, is_deleted=False)
    products = ProductMaster.objects.filter(status=True, is_deleted=False)
    
    if request.method == 'POST':
        supplier_id = request.POST.get('supplier')
        invoice_number = (request.POST.get('invoice_number') or '').strip()
        if not invoice_number:
            messages.error(request, "Validation Error: Invoice number is required.")
            return redirect('purchase_entry_edit', pk=entry.pk)
            
        existing_invoice = PurchaseEntry.objects.filter(invoice_number__iexact=invoice_number).exclude(pk=entry.pk).first()
        if existing_invoice:
            messages.error(
                request,
                f"Duplicate Invoice Error: Invoice No. '{invoice_number}' is already used by another Purchase Entry (#{existing_invoice.id}, Supplier: '{existing_invoice.supplier.name}', Date: {existing_invoice.invoice_date.strftime('%d-%m-%Y')}). Duplicate invoice numbers are not allowed."
            )
            return redirect('purchase_entry_edit', pk=entry.pk)

        invoice_date = request.POST.get('invoice_date')
        if is_date_in_closed_fy(invoice_date):
            messages.error(request, "Action Denied: The selected invoice date falls within a closed Financial Year.")
            return redirect('purchase_entry_list')
        bill_attachment = request.FILES.get('bill_attachment')
        upload_error = _validate_purchase_bill_upload(bill_attachment)
        if upload_error:
            messages.error(request, upload_error)
            return redirect('purchase_entry_edit', pk=entry.pk)

        try:
            validate_purchase(request.POST, entry=entry)
        except ValidationError as error:
            messages.error(request, message_of(error))
            return redirect('purchase_entry_edit', pk=entry.pk)

        # Read the edited invoice lines and preserve PO item links from the edit form.
        from django.utils.dateparse import parse_date
        product_ids = request.POST.getlist('product[]')
        batches = request.POST.getlist('batch_number[]')
        expiries = request.POST.getlist('expiry_date[]')
        mrps = request.POST.getlist('mrp[]')
        p_rates = request.POST.getlist('purchase_rate[]')
        s_rates = request.POST.getlist('sale_rate[]')
        wholesale_rates = request.POST.getlist('wholesale_rate[]')
        rate_cs = request.POST.getlist('rate_c[]')
        quantities = request.POST.getlist('quantity[]')
        free_quantities = request.POST.getlist('free_quantity[]')
        free_units = request.POST.getlist('free_unit[]')
        purchase_units = request.POST.getlist('purchase_unit[]')
        discounts = request.POST.getlist('discount_percentage[]')
        totals = request.POST.getlist('total_amount[]')
        po_item_ids = request.POST.getlist('po_item_id[]')
        if len(po_item_ids) < len(product_ids):
            po_item_ids.extend([''] * (len(product_ids) - len(po_item_ids)))

        if not product_ids:
            messages.error(request, "Add at least one medicine before updating the purchase invoice.")
            return redirect('purchase_entry_edit', pk=entry.pk)

        # Resolve the source PO from the invoice header or any existing linked line.
        old_items = list(entry.items.select_related('purchase_order_item__purchase_order', 'product'))
        source_po = entry.purchase_order
        if not source_po:
            source_po = next(
                (item.purchase_order_item.purchase_order
                 for item in old_items if item.purchase_order_item_id),
                None
            )

        po_items_by_id = {}
        old_po_receipt_deltas = {}
        new_po_receipt_deltas = {}
        if source_po:
            source_po = PurchaseOrder.objects.select_for_update().get(pk=source_po.pk)
            if source_po.status == 'Cancelled':
                messages.error(request, "This invoice is linked to a cancelled Purchase Order and cannot be updated.")
                return redirect('purchase_entry_edit', pk=entry.pk)
            if str(source_po.supplier_id) != str(supplier_id):
                messages.error(request, "Supplier cannot be changed because this invoice is linked to a Purchase Order for another supplier.")
                return redirect('purchase_entry_edit', pk=entry.pk)

            po_items_by_id = {
                str(item.id): item
                for item in PurchaseOrderItem.objects.select_for_update()
                .filter(purchase_order=source_po)
                .select_related('product')
            }

            # Temporarily account for this invoice's previous receipt so the
            # replacement rows are checked against the true remaining quantity.
            for old_item in old_items:
                po_item = old_item.purchase_order_item
                if not po_item or po_item.purchase_order_id != source_po.pk:
                    continue
                factor = (
                    max(1, int(old_item.strips_per_box_snapshot or 1))
                    if old_item.purchase_unit == 'BOX' else 1
                )
                old_po_receipt_deltas[po_item.id] = (
                    old_po_receipt_deltas.get(po_item.id, 0)
                    + int(old_item.quantity or 0) * factor
                )

        elif any((value or '').strip() for value in po_item_ids):
            messages.error(request, "This invoice has no source Purchase Order. Reload it before adding PO-linked lines.")
            return redirect('purchase_entry_edit', pk=entry.pk)

        for index, po_item_id in enumerate(po_item_ids):
            po_item_id = (po_item_id or '').strip()
            if not po_item_id:
                continue
            po_item = po_items_by_id.get(po_item_id)
            if not source_po or not po_item:
                messages.error(request, f"Row {index + 1}: selected PO item does not belong to this invoice's Purchase Order.")
                return redirect('purchase_entry_edit', pk=entry.pk)
            if index >= len(product_ids) or str(product_ids[index]) != str(po_item.product_id):
                messages.error(request, f"Row {index + 1}: medicine does not match its linked Purchase Order line.")
                return redirect('purchase_entry_edit', pk=entry.pk)

            try:
                billed_qty = int(quantities[index])
                product = ProductMaster.objects.get(pk=product_ids[index], is_deleted=False)
                unit_value = (purchase_units[index] if index < len(purchase_units) else 'STRIP').upper()
                factor = max(1, int(product.strips_per_box or 1)) if unit_value == 'BOX' else 1
                billed_stock_qty = billed_qty * factor
                if billed_qty <= 0:
                    raise ValueError
            except (ValueError, TypeError, IndexError, ProductMaster.DoesNotExist):
                messages.error(request, f"Row {index + 1}: enter a valid billed quantity and purchase unit.")
                return redirect('purchase_entry_edit', pk=entry.pk)

            new_po_receipt_deltas[po_item.id] = new_po_receipt_deltas.get(po_item.id, 0) + billed_stock_qty

        for po_item_id, new_qty in new_po_receipt_deltas.items():
            po_item = po_items_by_id[str(po_item_id)]
            old_qty = old_po_receipt_deltas.get(po_item.id, 0)
            available_before_edit = max(
                0,
                int(po_item.quantity or 0) - (int(po_item.received_quantity or 0) - old_qty)
            )
            if new_qty > available_before_edit:
                messages.error(
                    request,
                    f"{po_item.product.name}: edited invoice quantity ({new_qty} packs) exceeds the PO quantity available after reversing this invoice ({available_before_edit} packs)."
                )
                return redirect('purchase_entry_edit', pk=entry.pk)

        payment_type = request.POST.get('payment_type', 'Credit')
        gross_amount = Decimal(request.POST.get('gross_amount', 0))
        discount_amount = Decimal(request.POST.get('discount_amount', 0))
        gst_amount = Decimal(request.POST.get('gst_amount', 0))
        net_amount = Decimal(request.POST.get('net_amount', 0))
        
        # 1. Revert previous stock additions
        for item in old_items:
            # Look up batch in database to revert stock
            try:
                batch = ProductBatch.objects.get(
                    product=item.product,
                    batch_number=item.batch_number,
                    expiry_date=item.expiry_date,
                    mrp=item.mrp,
                    purchase_rate=item.purchase_rate,
                    sale_rate=item.sale_rate
                )
                old_stock_qty = item.stock_quantity or Decimal(item.quantity + item.free_quantity)
                # Validated above: the new lines put back at least what was sold.
                batch.quantity -= old_stock_qty
                batch.save()
            except ProductBatch.DoesNotExist:
                pass
                
        # 2. Revert supplier outstanding balance if it was a Credit purchase
        if entry.payment_type == 'Credit':
            old_supplier = entry.supplier
            old_supplier.opening_balance -= entry.net_amount
            old_supplier.save()
            
        # 3. Delete old items
        entry.items.all().delete()
        
        # 4. Save updated entry headers
        entry.supplier_id = supplier_id
        entry.purchase_order = source_po
        entry.invoice_number = invoice_number
        entry.invoice_date = invoice_date
        entry.payment_type = payment_type
        entry.gross_amount = gross_amount
        entry.discount_amount = discount_amount
        entry.gst_amount = gst_amount
        entry.net_amount = net_amount
        if bill_attachment:
            entry.bill_attachment_data = bill_attachment.read()
            entry.bill_attachment_name = bill_attachment.name
            entry.bill_attachment_content_type = getattr(bill_attachment, 'content_type', '')
        entry.save()
        
        # 5. Extract item rows
        
        for i in range(len(product_ids)):
            prod_id = product_ids[i]
            batch_no = batches[i].strip()
            exp_date = expiries[i]
            mrp_val = Decimal(mrps[i])
            pr_val = Decimal(p_rates[i])
            sr_val = Decimal(s_rates[i])
            wr_val = Decimal(wholesale_rates[i]) if (i < len(wholesale_rates) and wholesale_rates[i]) else Decimal('0.00')
            rc_val = Decimal(rate_cs[i]) if (i < len(rate_cs) and rate_cs[i]) else Decimal('0.00')
            qty = int(quantities[i])
            free_qty = int(free_quantities[i]) if free_quantities[i] else 0
            disc_pct = Decimal(discounts[i]) if discounts[i] else Decimal('0.00')
            total_val = Decimal(totals[i])
            
            product = ProductMaster.objects.get(pk=prod_id, is_deleted=False)
            unit_value = (purchase_units[i] if i < len(purchase_units) else 'STRIP').upper()
            purchase_unit = 'BOX' if unit_value == 'BOX' else 'STRIP'
            free_unit_value = (free_units[i] if i < len(free_units) else purchase_unit).upper()
            free_unit = 'BOX' if free_unit_value == 'BOX' else 'STRIP'
            strips_per_box = max(1, int(product.strips_per_box or 1))
            purchase_factor = strips_per_box if purchase_unit == 'BOX' else 1
            free_factor = strips_per_box if free_unit == 'BOX' else 1
            stock_qty = (Decimal(qty) * Decimal(purchase_factor)) + (Decimal(free_qty) * Decimal(free_factor))
            # JS sends purchase/wholesale/rate-C rates normalized per strip.
            # Do not divide them a second time here. MRP remains unchanged.
            pr_per_strip = pr_val
            sr_per_strip = sr_val
            wr_per_strip = wr_val
            rc_per_strip = rc_val

            PurchaseEntryItem.objects.create(
                purchase_entry=entry,
                purchase_order_item=po_items_by_id.get((po_item_ids[i] or '').strip()) if source_po and (po_item_ids[i] or '').strip() else None,
                product=product, batch_number=batch_no,
                expiry_date=exp_date, mrp=mrp_val, purchase_rate=pr_per_strip,
                sale_rate=sr_per_strip, wholesale_rate=wr_per_strip, rate_c=rc_per_strip,
                quantity=qty, free_quantity=free_qty, purchase_unit=purchase_unit,
                free_unit=free_unit, strips_per_box_snapshot=strips_per_box,
                stock_quantity=stock_qty, discount_percentage=disc_pct, total_amount=total_val
            )

            batch, created = ProductBatch.objects.get_or_create(
                product=product, batch_number=batch_no, expiry_date=exp_date,
                mrp=mrp_val, purchase_rate=pr_per_strip, sale_rate=sr_per_strip,
                defaults={'quantity': 0, 'wholesale_rate': wr_per_strip, 'rate_c': rc_per_strip}
            )
            batch.quantity += stock_qty
            batch.wholesale_rate = wr_per_strip
            batch.rate_c = rc_per_strip
            batch.save()
            
        # Reconcile Purchase Order received quantities after replacing invoice lines.
        if source_po:
            for po_item in po_items_by_id.values():
                old_qty = old_po_receipt_deltas.get(po_item.id, 0)
                new_qty = new_po_receipt_deltas.get(po_item.id, 0)
                if old_qty or new_qty:
                    po_item.received_quantity = max(
                        0,
                        int(po_item.received_quantity or 0) - old_qty + new_qty
                    )
                    po_item.save(update_fields=['received_quantity'])

            ordered_total = sum(int(item.quantity or 0) for item in po_items_by_id.values())
            received_total = sum(int(item.received_quantity or 0) for item in po_items_by_id.values())
            if received_total <= 0:
                source_po.status = 'Sent'
            elif received_total >= ordered_total:
                source_po.status = 'Completed'
            else:
                source_po.status = 'Partially Received'
            source_po.save(update_fields=['status', 'updated_at'])

        # 6. Update Supplier balance if new type is Credit
        if entry.payment_type == 'Credit':
            new_supplier = entry.supplier
            new_supplier.opening_balance += entry.net_amount
            new_supplier.save()

        from wholesaleApp.views.security_helpers import log_activity
        log_activity(
            request, 'UPDATE', 'PurchaseEntry', entry.invoice_number,
            object_id=entry.id,
            description=f"Updated Purchase Entry #{entry.invoice_number} for Net Amount ₹{entry.net_amount}"
        )
            
        from wholesaleApp.utils.list_helpers import invalidate_list_cache
        invalidate_list_cache('purchase_entries')
        invalidate_list_cache('product_batches')
            
        messages.success(request, f"Purchase Entry {entry.invoice_number} updated successfully!")
        return redirect('purchase_entry_list')
        
    context = {
        'entry': entry,
        **_supplier_state_context(request, suppliers),
        'products': products,
        'page_title': f'Edit Purchase Entry {entry.invoice_number}',
        'user_perms': get_user_permissions_context(request.user),
        'can_view_sensitive_pricing': bool(
            request.user.is_superuser or
            (hasattr(request.user, 'profile') and request.user.profile.is_tenant_admin)
        )
    }
    return render(request, 'purchase/entry_edit.html', context)


@login_required
@transaction.atomic
def purchase_entry_delete(request, pk):
    from wholesaleApp.views.security_helpers import has_feature_access, log_activity
    if not has_feature_access(request.user, 'purchase_delete'):
        messages.error(request, "Access Denied: You do not have permission to delete/cancel Purchase Entries.")
        return redirect('purchase_entry_list')
        
    entry = get_object_or_404(PurchaseEntry, pk=pk)
    from wholesaleApp.models.financial_year import is_date_in_closed_fy
    if is_date_in_closed_fy(entry.invoice_date):
        messages.error(request, "Action Denied: This purchase entry falls within a closed Financial Year and cannot be deleted.")
        return redirect('purchase_entry_list')
    
    try:
        check_purchase_reversal(list(entry.items.all()))
    except ValidationError as error:
        messages.error(request, message_of(error))
        return redirect('purchase_entry_list')
    
    # Reverse linked PO quantities before stock and invoice records are removed.
    if entry.purchase_order_id or entry.items.filter(purchase_order_item__isnull=False).exists():
        touched_orders = {}
        for linked_item in entry.items.select_related('purchase_order_item__purchase_order', 'product'):
            po_item = linked_item.purchase_order_item
            if not po_item:
                continue
            unit_factor = (
                max(1, int(linked_item.strips_per_box_snapshot or 1))
                if linked_item.purchase_unit == 'BOX' else 1
            )
            billed_units = int(linked_item.quantity or 0) * unit_factor
            po_item.received_quantity = max(0, int(po_item.received_quantity or 0) - billed_units)
            po_item.save(update_fields=['received_quantity'])
            if po_item.purchase_order_id:
                touched_orders[po_item.purchase_order_id] = po_item.purchase_order

        for linked_order in touched_orders.values():
            ordered_total = sum(int(line.quantity or 0) for line in linked_order.items.all())
            received_total = sum(int(line.received_quantity or 0) for line in linked_order.items.all())
            if received_total <= 0:
                linked_order.status = 'Sent'
            elif received_total >= ordered_total:
                linked_order.status = 'Completed'
            else:
                linked_order.status = 'Partially Received'
            linked_order.save(update_fields=['status', 'updated_at'])

    # 1. Revert stock additions
    for item in entry.items.all():
        try:
            batch = ProductBatch.objects.get(
                product=item.product,
                batch_number=item.batch_number,
                expiry_date=item.expiry_date,
                mrp=item.mrp,
                purchase_rate=item.purchase_rate,
                sale_rate=item.sale_rate
            )
            old_stock_qty = item.stock_quantity or Decimal(item.quantity + item.free_quantity)
            batch.quantity = max(Decimal('0'), batch.quantity - old_stock_qty)
            batch.save()
        except ProductBatch.DoesNotExist:
            pass
            
    # 2. Subtract from supplier outstanding balance if it was Credit
    if entry.payment_type == 'Credit':
        supplier = entry.supplier
        supplier.opening_balance -= entry.net_amount
        supplier.save()
        
    log_activity(
        request, 'DELETE', 'PurchaseEntry', entry.invoice_number,
        object_id=entry.id,
        description=f"Deleted Purchase Entry #{entry.invoice_number} of Net Amount ₹{entry.net_amount}"
    )
        
    entry.delete()

    from wholesaleApp.utils.list_helpers import invalidate_list_cache
    invalidate_list_cache('purchase_entries')
    invalidate_list_cache('product_batches')

    messages.success(request, f"Purchase Entry {entry.invoice_number} deleted and stock reverted successfully!")
    return redirect('purchase_entry_list')


# ==================== SUPPLIER PAYMENTS ====================
@transaction.atomic
def supplier_payment_list(request):
    from wholesaleApp.models import SupplierPayment
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context
    if not has_feature_access(request.user, 'supplier_payment_view'):
        messages.error(request, "Access Denied: You do not have permission to view Supplier Payments.")
        return redirect('home')
    
    payments = SupplierPayment.objects.all().select_related('supplier')
    context = {
        'payments': payments,
        'page_title': 'Supplier Payments',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'purchase/payment_list.html', context)


@transaction.atomic
def supplier_payment_create(request):
    from wholesaleApp.models import SupplierPayment, SupplierMaster
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context, log_activity
    if not has_feature_access(request.user, 'supplier_payment_create'):
        messages.error(request, "Access Denied: You do not have permission to record Supplier Payments.")
        return redirect('supplier_payment_list')
    
    suppliers = SupplierMaster.objects.filter(status=True, is_deleted=False)
    
    if request.method == 'POST':
        supplier_id = request.POST.get('supplier')
        payment_date = request.POST.get('payment_date')
        from wholesaleApp.models.financial_year import is_date_in_closed_fy
        if is_date_in_closed_fy(payment_date):
            messages.error(request, "Action Denied: The selected payment date falls within a closed Financial Year.")
            return redirect('supplier_payment_list')
        try:
            amount = validate_payment(request.POST)
        except ValidationError as error:
            messages.error(request, message_of(error))
            return redirect('supplier_payment_create')
        payment_mode = request.POST.get('payment_mode', 'Cash')
        reference_no = request.POST.get('reference_no', '')
        remarks = request.POST.get('remarks', '')
        
        supplier = get_object_or_404(SupplierMaster, id=supplier_id)
        
        payment = SupplierPayment.objects.create(
            supplier=supplier,
            payment_date=payment_date,
            amount=amount,
            payment_mode=payment_mode,
            reference_no=reference_no,
            remarks=remarks,
            created_by=request.user if request.user.is_authenticated else None
        )
        
        # Deduct from supplier balance (since we paid them, our liability decreases)
        supplier.opening_balance -= amount
        supplier.save()
        
        log_activity(
            request,
            action='CREATE',
            model_name='SupplierPayment',
            object_id=payment.id,
            object_repr=f"Payment to {supplier.name}",
            description=f"Paid ₹{amount} via {payment_mode}"
        )
        
        messages.success(request, f"Payment of ₹{amount} to {supplier.name} recorded successfully.")
        return redirect('supplier_payment_list')
        
    context = {
        'suppliers': suppliers,
        'page_title': 'Record Supplier Payment',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'purchase/payment_form.html', context)


@transaction.atomic
def supplier_payment_delete(request, pk):
    from wholesaleApp.models import SupplierPayment
    from wholesaleApp.views.security_helpers import has_feature_access, log_activity
    if not has_feature_access(request.user, 'supplier_payment_delete'):
        messages.error(request, "Access Denied: You do not have permission to delete Supplier Payments.")
        return redirect('supplier_payment_list')
    
    payment = get_object_or_404(SupplierPayment, pk=pk)
    from wholesaleApp.models.financial_year import is_date_in_closed_fy
    if is_date_in_closed_fy(payment.payment_date):
        messages.error(request, "Action Denied: This payment falls within a closed Financial Year and cannot be deleted.")
        return redirect('supplier_payment_list')
    supplier = payment.supplier
    
    # Add amount back to supplier balance
    supplier.opening_balance += payment.amount
    supplier.save()
    
    log_activity(
        request,
        action='DELETE',
        model_name='SupplierPayment',
        object_id=payment.id,
        object_repr=f"Payment to {supplier.name}",
        description=f"Reverted payment of ₹{payment.amount}"
    )
    
    payment.delete()
    messages.success(request, "Supplier payment deleted and balance adjusted.")
    return redirect('supplier_payment_list')


# ==================== PURCHASE RETURNS ====================
@transaction.atomic
def purchase_return_list(request):
    from wholesaleApp.models import PurchaseReturn
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context
    if not has_feature_access(request.user, 'purchase_return_view'):
        messages.error(request, "Access Denied: You do not have permission to view Purchase Returns.")
        return redirect('home')
    
    returns = PurchaseReturn.objects.all().select_related('supplier')
    context = {
        'returns': returns,
        'page_title': 'Purchase Returns',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'purchase/return_list.html', context)


@transaction.atomic
def purchase_return_create(request):
    from wholesaleApp.models import PurchaseReturn, PurchaseReturnItem, SupplierMaster, ProductMaster, ProductBatch
    from wholesaleApp.views.security_helpers import has_feature_access, get_user_permissions_context, log_activity
    if not has_feature_access(request.user, 'purchase_return_create'):
        messages.error(request, "Access Denied: You do not have permission to create Purchase Returns.")
        return redirect('purchase_return_list')
    
    suppliers = SupplierMaster.objects.filter(status=True, is_deleted=False).order_by('name')
    products = ProductMaster.objects.filter(status=True, is_deleted=False).select_related('company').order_by('name')
    
    if request.method == 'POST':
        supplier_id = request.POST.get('supplier')
        return_number = request.POST.get('return_number')
        return_date = request.POST.get('return_date')
        return_reason = request.POST.get('return_reason', '').strip()
        user_remarks = request.POST.get('remarks', '').strip()
        
        from wholesaleApp.models.financial_year import is_date_in_closed_fy
        if is_date_in_closed_fy(return_date):
            messages.error(request, "Action Denied: The selected return date falls within a closed Financial Year.")
            return redirect('purchase_return_list')
            
        if not supplier_id:
            messages.error(request, "Validation Error: Please select a supplier.")
            return redirect('purchase_return_create')
            
        try:
            validate_purchase_return(request.POST)
        except ValidationError as error:
            messages.error(request, message_of(error))
            return redirect('purchase_return_create')
        supplier = get_object_or_404(SupplierMaster, id=supplier_id)
        
        # Parse return items
        product_ids = request.POST.getlist('product[]')
        batches = request.POST.getlist('batch_number[]')
        batch_ids = request.POST.getlist('batch_id[]')
        expiries = request.POST.getlist('expiry_date[]')
        p_rates = request.POST.getlist('purchase_rate[]')
        quantities = request.POST.getlist('quantity[]')
        
        if not product_ids:
            messages.error(request, "Validation Error: Please add at least one product to the return.")
            return redirect('purchase_return_create')
            
        items_to_create = []
        total_gross = Decimal('0.00')
        total_gst = Decimal('0.00')
        
        for i in range(len(product_ids)):
            prod_id = product_ids[i]
            if not prod_id:
                continue
            batch_no = batches[i] if i < len(batches) else ''
            batch_id = batch_ids[i] if i < len(batch_ids) and batch_ids[i] else None
            exp_date = expiries[i] if i < len(expiries) else None
            pr_val = Decimal(p_rates[i]) if i < len(p_rates) and p_rates[i] else Decimal('0.00')
            qty = Decimal(quantities[i]) if i < len(quantities) and quantities[i] else Decimal('0')
            
            if qty <= 0:
                continue
                
            # Locate batch in inventory
            batch = None
            if batch_id:
                batch = ProductBatch.objects.filter(id=batch_id).select_related('product').first()
            if not batch:
                batch = ProductBatch.objects.filter(product_id=prod_id, batch_number=batch_no).select_related('product').first()
                
            # Pharma stock validation: Cannot return more than available stock
            if batch and qty > batch.quantity:
                messages.error(request, f"Pharma Rule Violation: Cannot return {int(qty)} packs of '{batch.product.name}' (Batch: {batch.batch_number}). Current stock in inventory is only {int(batch.quantity)} packs!")
                return redirect('purchase_return_create')
                
            prod = batch.product if batch else ProductMaster.objects.filter(id=prod_id).first()
            line_taxable = round(qty * pr_val, 2)
            gst_pct = prod.gst_rate if prod and prod.gst_rate is not None else Decimal('12.00')
            line_gst = round(line_taxable * (gst_pct / Decimal('100.00')), 2)
            
            total_gross += line_taxable
            total_gst += line_gst
            
            items_to_create.append({
                'product_id': prod_id,
                'batch_number': batch_no,
                'expiry_date': exp_date if exp_date else (batch.expiry_date if batch else return_date),
                'purchase_rate': pr_val,
                'quantity': int(qty),
                'total_amount': line_taxable,
                'batch': batch
            })
            
        if not items_to_create:
            messages.error(request, "Validation Error: No valid return items found.")
            return redirect('purchase_return_create')
            
        total_net = total_gross + total_gst
        combined_remarks = f"[{return_reason}] {user_remarks}".strip() if return_reason else user_remarks
        
        # Create return master record
        p_return = PurchaseReturn.objects.create(
            supplier=supplier,
            return_number=return_number,
            return_date=return_date,
            gross_amount=total_gross,
            gst_amount=total_gst,
            net_amount=total_net,
            remarks=combined_remarks,
            created_by=request.user if request.user.is_authenticated else None
        )
        
        # Save items and deduct stock
        for itm in items_to_create:
            PurchaseReturnItem.objects.create(
                purchase_return=p_return,
                product_id=itm['product_id'],
                batch_number=itm['batch_number'],
                expiry_date=itm['expiry_date'],
                purchase_rate=itm['purchase_rate'],
                quantity=itm['quantity'],
                total_amount=itm['total_amount']
            )
            b = itm['batch']
            if b:
                b.quantity = max(Decimal('0'), b.quantity - Decimal(itm['quantity']))
                b.save()
                
        # Deduct debit note value from Supplier Balance
        supplier.opening_balance -= total_net
        supplier.save()
        
        log_activity(
            request,
            action='CREATE',
            model_name='PurchaseReturn',
            object_id=p_return.id,
            object_repr=p_return.return_number,
            description=f"Created purchase return {p_return.return_number} to {supplier.name} for ₹{total_net}"
        )
        
        from wholesaleApp.utils.list_helpers import invalidate_list_cache
        invalidate_list_cache('product_batches')
        messages.success(request, f"Purchase Return / Debit Note '{return_number}' created successfully. ₹{total_net} credited to supplier ledger.")
        return redirect('purchase_return_list')
        
    product_catalog = {}
    for p in products:
        product_catalog[str(p.id)] = {
            'id': p.id,
            'name': p.name,
            'pack': p.pack_size or '',
            'company': p.company.name if p.company else '',
            'gst': float(p.gst_rate if p.gst_rate is not None else 12.0)
        }
        
    context = {
        'suppliers': suppliers,
        'products': products,
        'product_catalog_json': json.dumps(product_catalog),
        'page_title': 'New Purchase Return',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'purchase/return_form.html', context)


@transaction.atomic
def purchase_return_delete(request, pk):
    from wholesaleApp.models import PurchaseReturn, ProductBatch
    from wholesaleApp.views.security_helpers import has_feature_access, log_activity
    if not has_feature_access(request.user, 'purchase_return_delete'):
        messages.error(request, "Access Denied: You do not have permission to delete Purchase Returns.")
        return redirect('purchase_return_list')
    
    p_return = get_object_or_404(PurchaseReturn, pk=pk)
    from wholesaleApp.models.financial_year import is_date_in_closed_fy
    if is_date_in_closed_fy(p_return.return_date):
        messages.error(request, "Action Denied: This return falls within a closed Financial Year and cannot be deleted.")
        return redirect('purchase_return_list')
    supplier = p_return.supplier
    
    # Restore stock for return items
    for item in p_return.items.all():
        try:
            batch = ProductBatch.objects.get(
                product=item.product,
                batch_number=item.batch_number,
                expiry_date=item.expiry_date
            )
            batch.quantity += item.quantity
            batch.save()
        except ProductBatch.DoesNotExist:
            pass
            
    # Add amount back to supplier balance (our liability increases back)
    supplier.opening_balance += p_return.net_amount
    supplier.save()
    
    log_activity(
        request,
        action='DELETE',
        model_name='PurchaseReturn',
        object_id=p_return.id,
        object_repr=p_return.return_number,
        description=f"Deleted purchase return to {supplier.name} and restored stock"
    )
    
    p_return.delete()
    from wholesaleApp.utils.list_helpers import invalidate_list_cache
    invalidate_list_cache('product_batches')
    messages.success(request, "Purchase return deleted and stock restored.")
    return redirect('purchase_return_list')


@login_required
def po_email_send(request, pk):
    """View to trigger manual sending of a PO to the supplier via email."""
    from wholesaleApp.views.security_helpers import has_feature_access
    if not has_feature_access(request.user, 'po_view'):
        messages.error(request, "Access Denied: You do not have permission to access Purchase Orders.")
        return redirect('po_list')
    from wholesaleApp.utils.email_utils import send_po_email_async
    
    po = get_object_or_404(PurchaseOrder, id=pk)
    
    if not po.supplier.email or not po.supplier.email.strip():
        messages.error(request, f"Supplier '{po.supplier.name}' has no email address configured. Cannot send email.")
    else:
        send_po_email_async(po)
        messages.success(request, f"Purchase Order {po.po_number} email queued successfully in the background.")
        
    return redirect('po_list')



@login_required
def scan_purchase_bill(request):
    """AI scan supplier purchase bill and return validated item data."""
    import random
    import calendar
    import logging
    from datetime import date, datetime

    from django.http import JsonResponse
    from django.utils.dateparse import parse_date

    from wholesaleApp.models import (
        SupplierMaster,
        CompanyMaster,
        ProductTypeMaster,
        ProductMaster,
    )
    from wholesaleApp.utils.ocr_service import extract_purchase_bill_data

    logger = logging.getLogger(__name__)

    if request.method != "POST":
        return JsonResponse({
            "status": "error",
            "message": "Invalid request method."
        }, status=400)

    def normalize_expiry(raw_value):
        """
        Return expiry in the pharmacy-friendly MM/YY format for the AI preview.
        The final purchase form converts this to YYYY-MM-DD for the DateField.
        Accept ISO dates and MM/YY or MM/YYYY from OCR.
        Invalid or missing values return an empty string.
        """
        if not raw_value:
            return ""

        value = str(raw_value).strip()
        if not value:
            return ""

        # Gemini may return YYYY-MM-DD even though invoice expiry is month/year.
        parsed = parse_date(value)
        if parsed:
            return parsed.strftime("%m/%y")

        value = value.replace("-", "/").replace(".", "/").strip()
        for fmt in ("%m/%y", "%m/%Y"):
            try:
                parsed = datetime.strptime(value, fmt).date()
                return parsed.strftime("%m/%y")
            except ValueError:
                continue

        return ""

    def safe_float(value, default=0.0):
        try:
            result = float(value)
            return result if result >= 0 else default
        except (TypeError, ValueError):
            return default

    def safe_int(value, default=0):
        try:
            return max(0, int(float(value)))
        except (TypeError, ValueError):
            return default

    bill_file = request.FILES.get("bill_file") or request.FILES.get("file")
    sample_type = (request.POST.get("sample_type") or "").strip().lower()

    if not bill_file and not sample_type:
        return JsonResponse({
            "status": "error",
            "message": "Please upload a purchase bill photo or PDF."
        }, status=400)

    payment_mode = "Credit"
    extracted_via_ai = False
    supplier_name = "CUBIT LIFE SCIENCES LLP"
    invoice_number = "CLI25379"
    invoice_date = date.today().isoformat()
    scanned_items = []

    # ---------------------------------------------------------
    # 1. AI OCR extraction
    # ---------------------------------------------------------
    if bill_file and not sample_type:
        try:
            ai_data = extract_purchase_bill_data(bill_file)

            if isinstance(ai_data, dict) and ai_data.get("items"):
                supplier_name = (
                    ai_data.get("supplier_name")
                    or "UNKNOWN SUPPLIER"
                )
                invoice_number = (
                    ai_data.get("invoice_number")
                    or f"INV-{random.randint(10000, 99999)}"
                )
                invoice_date = (
                    ai_data.get("purchase_date")
                    or date.today().isoformat()
                )
                payment_mode = (
                    ai_data.get("payment_mode") or "Credit"
                )

                for item in ai_data.get("items", []):
                    if not isinstance(item, dict):
                        continue

                    # PTS is the supplier's stockist purchase rate on common
                    # wholesale invoices. Prefer PTS, then explicit purchase-rate
                    # aliases. PTR is a separate retailer price and is not a fallback.
                    raw_purchase_rate = next(
                        (
                            item.get(key)
                            for key in (
                                "pts",
                                "purchase_rate",
                                "purchase_price",
                                "pur_rate",
                                "purchaseRate",
                                "net_rate",
                                "rate",
                            )
                            if item.get(key) not in (None, "")
                        ),
                        None
                    )
                    purchase_rate = safe_float(raw_purchase_rate, 0.0)

                    mrp = safe_float(
                        item.get("mrp"),
                        purchase_rate * 1.3
                    )

                    scanned_items.append({
                        "product_name": (
                            item.get("name")
                            or item.get("product_name")
                            or "MEDICINE ITEM"
                        ),
                        "pack_size": item.get("pack_size") or "10 TAB",
                        "batch_number": (
                            item.get("batch_number") or ""
                        ),
                        "expiry_date": normalize_expiry(
                            item.get("expiry_date")
                        ),
                        "quantity": safe_int(item.get("quantity"), 1),
                        "free_quantity": safe_int(
                            item.get("free_quantity"), 0
                        ),
                        "purchase_rate": purchase_rate,
                        "wholesale_rate": safe_float(
                            item.get("wholesale_rate"),
                            round(purchase_rate * 1.05, 2)
                        ),
                        "sale_rate": safe_float(
                            item.get("sale_rate"),
                            mrp if mrp > 0 else purchase_rate * 1.15
                        ),
                        "mrp": mrp,
                        "gst_rate": safe_float(
                            item.get("tax_percentage")
                            or item.get("gst_rate"),
                            12.0
                        ),
                        "discount_percent": safe_float(
                            item.get("discount_percent"),
                            0.0
                        )
                    })

                extracted_via_ai = bool(scanned_items)

        except Exception:
            logger.exception("AI purchase bill extraction failed")

    # ---------------------------------------------------------
    # 2. Demo/preset data fallback
    # ---------------------------------------------------------
    if not extracted_via_ai:
        if sample_type == "cipla":
            supplier_name = "CIPLA WHOLESALE AGENCIES"
            invoice_number = f"CIP-{random.randint(10000, 99999)}"
            invoice_date = date.today().isoformat()

            scanned_items = [
                {
                    "product_name": "CIPCAL 500 TABLET",
                    "pack_size": "15 TAB",
                    "batch_number": "CP9821",
                    "expiry_date": "2027-08-31",
                    "quantity": 50,
                    "free_quantity": 5,
                    "purchase_rate": 62.00,
                    "wholesale_rate": 72.00,
                    "sale_rate": 78.00,
                    "mrp": 86.50,
                    "gst_rate": 12.00,
                    "discount_percent": 5.0
                },
                {
                    "product_name": "ASTHALIN SYRUP 100ML",
                    "pack_size": "100ML",
                    "batch_number": "AS1142",
                    "expiry_date": "2026-11-30",
                    "quantity": 20,
                    "free_quantity": 2,
                    "purchase_rate": 18.50,
                    "wholesale_rate": 21.00,
                    "sale_rate": 23.50,
                    "mrp": 26.00,
                    "gst_rate": 12.00,
                    "discount_percent": 3.0
                },
                {
                    "product_name": "FORACORT 200 INHALER",
                    "pack_size": "1 INH",
                    "batch_number": "FC7719",
                    "expiry_date": "2027-04-30",
                    "quantity": 10,
                    "free_quantity": 0,
                    "purchase_rate": 340.00,
                    "wholesale_rate": 390.00,
                    "sale_rate": 415.00,
                    "mrp": 450.00,
                    "gst_rate": 12.00,
                    "discount_percent": 8.0
                }
            ]

        elif sample_type == "mankind":
            supplier_name = "MANKIND PHARMA LTD"
            invoice_number = f"MKD-{random.randint(10000, 99999)}"
            invoice_date = date.today().isoformat()

            scanned_items = [
                {
                    "product_name": "MANFORCE 50MG TAB",
                    "pack_size": "9 TAB",
                    "batch_number": "MF4430",
                    "expiry_date": "2027-10-31",
                    "quantity": 30,
                    "free_quantity": 3,
                    "purchase_rate": 42.00,
                    "wholesale_rate": 48.00,
                    "sale_rate": 52.00,
                    "mrp": 60.00,
                    "gst_rate": 12.00,
                    "discount_percent": 5.0
                },
                {
                    "product_name": "MOXIKIND CV 625 TAB",
                    "pack_size": "10 TAB",
                    "batch_number": "MX8812",
                    "expiry_date": "2026-06-30",
                    "quantity": 25,
                    "free_quantity": 0,
                    "purchase_rate": 115.00,
                    "wholesale_rate": 135.00,
                    "sale_rate": 148.00,
                    "mrp": 175.00,
                    "gst_rate": 12.00,
                    "discount_percent": 7.5
                },
                {
                    "product_name": "GASS-O-FAST SACHET 5G",
                    "pack_size": "5G",
                    "batch_number": "GF1092",
                    "expiry_date": "2026-12-31",
                    "quantity": 100,
                    "free_quantity": 10,
                    "purchase_rate": 6.50,
                    "wholesale_rate": 7.80,
                    "sale_rate": 8.50,
                    "mrp": 10.00,
                    "gst_rate": 12.00,
                    "discount_percent": 2.0
                }
            ]

        else:
            supplier_name = "CUBIT LIFE SCIENCES LLP"
            invoice_number = "CLI25379"
            invoice_date = date.today().isoformat()

            scanned_items = [
                {
                    "product_name": "DEXFOS-P SUSP",
                    "pack_size": "60 MLBO",
                    "batch_number": "DFPL701",
                    "expiry_date": "2027-05-31",
                    "quantity": 240,
                    "free_quantity": 0,
                    "purchase_rate": 14.50,
                    "wholesale_rate": 16.50,
                    "sale_rate": 18.00,
                    "mrp": 60.94,
                    "gst_rate": 5.00,
                    "discount_percent": 0.0
                },
                {
                    "product_name": "ETOFOS-90 TAB",
                    "pack_size": "10X10BO",
                    "batch_number": "EF9T705",
                    "expiry_date": "2027-11-30",
                    "quantity": 10,
                    "free_quantity": 2,
                    "purchase_rate": 180.00,
                    "wholesale_rate": 210.00,
                    "sale_rate": 230.00,
                    "mrp": 1070.00,
                    "gst_rate": 5.00,
                    "discount_percent": 0.0
                }
            ]

    # ---------------------------------------------------------
    # 3. Supplier matching
    # ---------------------------------------------------------
    supplier_obj = SupplierMaster.objects.filter(
        name__iexact=supplier_name,
        is_deleted=False
    ).first()

        # ---------------------------------------------------------
    # 3. Match existing supplier - do not auto-create
    # ---------------------------------------------------------
    supplier_name = (supplier_name or "").strip()
    supplier_obj = None

    if supplier_name:
        supplier_obj = SupplierMaster.objects.filter(
            name__iexact=supplier_name,
            is_deleted=False,
            status=True
        ).first()

        if not supplier_obj:
            first_word = supplier_name.split()[0]
            supplier_obj = SupplierMaster.objects.filter(
                name__icontains=first_word,
                is_deleted=False,
                status=True
            ).first()

    # Supplier not found: user must select it from Supplier Master.
    supplier_id = supplier_obj.pk if supplier_obj else None

    # ---------------------------------------------------------
    # 4. Default company and product type
    # ---------------------------------------------------------
    default_company = CompanyMaster.objects.filter(
        is_deleted=False
    ).first()

    if not default_company:
        default_company = CompanyMaster.objects.create(
            name="GENERAL PHARMA"
        )

    default_type = ProductTypeMaster.objects.filter(
        is_deleted=False
    ).first()

    if not default_type:
        default_type = ProductTypeMaster.objects.create(
            name="TABLET"
        )

    # ---------------------------------------------------------
    # 5. Product matching and response preparation
    # ---------------------------------------------------------
    enhanced_items = []
    missing_count = 0

    for item in scanned_items:
        product_name = str(
            item.get("product_name") or "MEDICINE ITEM"
        ).strip()

        matched_product = ProductMaster.objects.filter(
            name__iexact=product_name,
            is_deleted=False
        ).first()

        if not matched_product:
            first_word = product_name.split()[0] if product_name.split() else ""
            if first_word:
                matched_product = ProductMaster.objects.filter(
                    name__icontains=first_word,
                    is_deleted=False
                ).first()

        is_missing = False

        if not matched_product:
            is_missing = True
            missing_count += 1

            matched_product = ProductMaster.objects.create(
                name=product_name,
                company=default_company,
                product_type=default_type,
                pack_size=item.get("pack_size") or "10 TAB",
                gst_rate=item.get("gst_rate", 12.0),
                hsn_code="30049099",
                status=True
            )

        enhanced_items.append({
            "product_id": matched_product.id,
            "product_name": matched_product.name,
            "pack_size": matched_product.pack_size,
            "hsn_code": matched_product.hsn_code or "",
            "batch_number": item.get("batch_number") or "",
            "expiry_date": normalize_expiry(item.get("expiry_date")),
            "quantity": item.get("quantity", 0),
            "free_quantity": item.get("free_quantity", 0),
            "purchase_rate": item.get("purchase_rate", 0),
            "wholesale_rate": item.get("wholesale_rate", 0),
            "sale_rate": item.get("sale_rate", 0),
            "mrp": item.get("mrp", 0),
            "gst_rate": float(matched_product.gst_rate),
            "discount_percent": item.get("discount_percent", 0),
            "is_missing_master": is_missing
        })

    return JsonResponse({
        "status": "success",
        "supplier_id": supplier_id, #supplier_obj.id,
        "supplier_name": supplier_name,
        "invoice_number": invoice_number,
        "invoice_date": invoice_date,
        "payment_mode": payment_mode,
        "items": enhanced_items,
        "missing_count": missing_count,
        "total_scanned_count": len(enhanced_items)
    })


@login_required
def check_purchase_invoice_number(request):
    """
    AJAX endpoint for real-time duplicate check of Supplier Invoice Number for current tenant.
    Query params: ?invoice_number=INV-001&entry_id=123 (optional)
    """
    invoice_number = (request.GET.get('invoice_number') or '').strip()
    entry_id = (request.GET.get('entry_id') or '').strip()

    if not invoice_number:
        return JsonResponse({'exists': False})

    qs = PurchaseEntry.objects.filter(invoice_number__iexact=invoice_number)
    if entry_id and entry_id.isdigit():
        qs = qs.exclude(id=int(entry_id))

    existing = qs.select_related('supplier').first()
    if existing:
        supplier_name = existing.supplier.name if existing.supplier else 'Unknown Supplier'
        inv_date = existing.invoice_date.strftime('%d-%m-%Y') if existing.invoice_date else ''
        return JsonResponse({
            'exists': True,
            'invoice_number': existing.invoice_number,
            'supplier_name': supplier_name,
            'invoice_date': inv_date,
            'net_amount': f"{existing.net_amount:.2f}",
            'entry_id': existing.id,
            'message': f"Invoice No. '{existing.invoice_number}' already exists! Recorded for supplier '{supplier_name}' on {inv_date} (Net: ₹{existing.net_amount}). Duplicate invoice numbers are not allowed."
        })

    return JsonResponse({'exists': False})


# ==================== BATCH MRP & EXPIRY CHANGE VIEWS (PUT REQUEST API) ====================
@login_required
def batch_update_list(request):
    """
    Dedicated view for searching and updating Product Batches (MRP, Expiry, Multi-Tier Rates).
    Accessible from Purchase Menu: Batch MRP & Exp Change.
    """
    from wholesaleApp.views.security_helpers import has_feature_access
    from wholesaleApp.utils.list_helpers import paginate_queryset
    from django.db.models import Q
    from datetime import date, timedelta

    if not has_feature_access(request.user, 'purchase_view') and not has_feature_access(request.user, 'product_view'):
        messages.error(request, "Access Denied: You do not have permission to access Batch Management.")
        return redirect('home')

    q = (request.GET.get('q') or '').strip()
    company_id = (request.GET.get('company') or '').strip()
    stock_filter = (request.GET.get('stock') or 'in_stock').strip()
    expiry_filter = (request.GET.get('expiry') or 'all').strip()

    batches = ProductBatch.objects.select_related('product', 'product__company').filter(product__is_deleted=False)

    if stock_filter == 'in_stock':
        batches = batches.filter(quantity__gt=0)
    elif stock_filter == 'out_of_stock':
        batches = batches.filter(quantity__lte=0)

    today = date.today()
    if expiry_filter == 'expired':
        batches = batches.filter(expiry_date__lt=today)
    elif expiry_filter == 'near_expiry':
        ninety_days = today + timedelta(days=90)
        batches = batches.filter(expiry_date__gte=today, expiry_date__lte=ninety_days)

    if q:
        batches = batches.filter(
            Q(product__name__icontains=q) |
            Q(batch_number__icontains=q) |
            Q(product__hsn_code__icontains=q) |
            Q(product__company__name__icontains=q)
        )

    if company_id and company_id.isdigit():
        batches = batches.filter(product__company_id=int(company_id))

    batches = batches.order_by('product__name', 'expiry_date')
    page_data = paginate_queryset(request, batches, default_per_page=25)

    companies = CompanyMaster.objects.filter(status=True, is_deleted=False).order_by('name')

    context = {
        'page_obj': page_data['page_obj'],
        'paginator': page_data['paginator'],
        'extra_query': page_data['extra_query'],
        'per_page': page_data['per_page'],
        'total_count': page_data['total_count'],
        'companies': companies,
        'q': q,
        'company_id': company_id,
        'stock_filter': stock_filter,
        'expiry_filter': expiry_filter,
        'today': today,
        'page_title': 'Batch MRP & Expiry Change'
    }
    return render(request, 'purchase/batch_update_list.html', context)


@login_required
def api_batch_update(request, pk):
    """
    RESTful API endpoint to update an existing batch's Batch No, Expiry, MRP, and Rates.
    Strictly accepts HTTP PUT requests as requested.
    """
    from wholesaleApp.views.security_helpers import has_feature_access, log_activity
    from datetime import datetime

    if not has_feature_access(request.user, 'purchase_edit') and not has_feature_access(request.user, 'product_edit'):
        return JsonResponse({'status': 'error', 'message': 'Access Denied: You do not have permission to modify batch details.'}, status=403)

    if request.method != 'PUT':
        return JsonResponse({'status': 'error', 'message': f"Method {request.method} not allowed. Please use HTTP PUT request."}, status=405)

    batch = get_object_or_404(ProductBatch, pk=pk)

    try:
        data = json.loads(request.body.decode('utf-8'))
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': f"Invalid JSON payload: {str(e)}"}, status=400)

    try:
        validate_batch_update(data, batch)
    except ValidationError as error:
        return JsonResponse({'status': 'error', 'message': message_of(error)}, status=400)

    old_batch_no = batch.batch_number
    old_mrp = batch.mrp
    old_exp = batch.expiry_date

    # Batch Number
    if 'batch_number' in data and data['batch_number']:
        batch.batch_number = str(data['batch_number']).strip()

    # Expiry Date (accepts YYYY-MM-DD or MM/YY or MM/YYYY)
    if 'expiry_date' in data and data['expiry_date']:
        exp_str = str(data['expiry_date']).strip()
        try:
            if len(exp_str) == 5 and '/' in exp_str: # MM/YY
                m, y = exp_str.split('/')
                exp_date = datetime.strptime(f"20{y}-{m}-01", "%Y-%m-%d").date()
            elif len(exp_str) == 7 and '/' in exp_str: # MM/YYYY
                m, y = exp_str.split('/')
                exp_date = datetime.strptime(f"{y}-{m}-01", "%Y-%m-%d").date()
            else:
                exp_date = datetime.strptime(exp_str, "%Y-%m-%d").date()
            batch.expiry_date = exp_date
        except Exception:
            return JsonResponse({'status': 'error', 'message': f"Invalid expiry date format: '{exp_str}'. Use YYYY-MM-DD or MM/YY."}, status=400)

    # MRP
    if 'mrp' in data:
        try:
            batch.mrp = Decimal(str(data['mrp']))
        except Exception:
            pass

    # Purchase Rate
    if 'purchase_rate' in data:
        try:
            batch.purchase_rate = Decimal(str(data['purchase_rate']))
        except Exception:
            pass

    # Sale Rate (Rate A)
    if 'sale_rate' in data:
        try:
            batch.sale_rate = Decimal(str(data['sale_rate']))
        except Exception:
            pass

    # Wholesale Rate (Rate B)
    if 'wholesale_rate' in data:
        try:
            batch.wholesale_rate = Decimal(str(data['wholesale_rate']))
        except Exception:
            pass

    # Special Rate (Rate C)
    if 'rate_c' in data:
        try:
            batch.rate_c = Decimal(str(data['rate_c']))
        except Exception:
            pass

    batch.save()
    from wholesaleApp.utils.list_helpers import invalidate_list_cache
    invalidate_list_cache('product_batches')

    # Log activity
    log_activity(
        request,
        "UPDATE",
        "ProductBatch",
        batch.batch_number,
        object_id=batch.id,
        description=f"Batch {batch.batch_number} for {batch.product.name} updated via PUT: MRP ₹{old_mrp}->₹{batch.mrp}, Exp {old_exp}->{batch.expiry_date}, S.Rate ₹{batch.sale_rate}."
    )

    return JsonResponse({
        'status': 'success',
        'message': f"Batch '{batch.batch_number}' updated successfully!",
        'batch': {
            'id': batch.id,
            'product_name': batch.product.name,
            'product_pack': batch.product.pack_size,
            'batch_number': batch.batch_number,
            'expiry_date': batch.expiry_date.strftime('%Y-%m-%d'),
            'expiry_display': batch.expiry_date.strftime('%m/%y'),
            'mrp': f"{batch.mrp:.2f}",
            'purchase_rate': f"{batch.purchase_rate:.2f}",
            'sale_rate': f"{batch.sale_rate:.2f}",
            'wholesale_rate': f"{batch.wholesale_rate:.2f}",
            'rate_c': f"{batch.rate_c:.2f}",
            'quantity': f"{batch.quantity:.2f}"
        }
    })
