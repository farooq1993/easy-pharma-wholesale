from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import transaction
from django.db.models import Q
import logging
import re
from wholesaleApp.models.tenant import Tenant
from wholesaleApp.views.security_helpers import get_user_permissions_context, tenant_owner_required, log_activity
from wholesaleApp.utils.gst import GST_STATE_CODES, GST_STATE_CHOICES, gst_state_code

logger = logging.getLogger(__name__)

@tenant_owner_required
def tenant_list(request):
    """List tenants/firms accessible to the logged-in user."""
    is_admin = request.user.is_superuser or (hasattr(request.user, 'profile') and request.user.profile.is_super_admin)
    if is_admin:
        tenants = Tenant.objects.all().select_related('user')
    else:
        # Tenant Owner only sees their own firm
        tenants = Tenant.objects.filter(Q(user=request.user) | Q(user_profiles__user=request.user)).distinct().select_related('user')

    context = {
        'tenants': tenants,
        'page_title': 'Tenant / Firm Management',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'tenant/tenant_list.html', context)


@tenant_owner_required
def tenant_create(request):
    """Create a new tenant/firm and assign Owner user."""
    from django.contrib.auth.models import User
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        company_name = request.POST.get('company_name', '').strip()
        address = request.POST.get('address', '').strip()
        city = request.POST.get('city', '').strip()
        state_code = request.POST.get('state_code', '').strip()
        phone = request.POST.get('phone', '').strip()
        email = request.POST.get('email', '').strip()
        gstin = request.POST.get('gstin', '').strip()
        gst_dealer_type = request.POST.get('gst_dealer_type', 'Regular').strip()
        dl_number = request.POST.get('dl_number', '').strip()
        dl_expiry_date = request.POST.get('dl_expiry_date', '').strip() or None
        is_active = request.POST.get('is_active') == 'on'
        business_mode = request.POST.get('business_mode', 'Wholesale').strip()
        industry = request.POST.get('industry', 'pharma').strip()
        from wholesaleApp.models import IndustryProfile
        valid_industries = dict(IndustryProfile.INDUSTRY_CHOICES)
        industry_error = None if industry in valid_industries else 'Select a valid business industry.'
        owner_mode = request.POST.get('owner_mode', 'current').strip()
        owner_user_id = request.POST.get('owner_user_id')
        owner_username = request.POST.get('owner_username', '').strip()
        owner_password = request.POST.get('owner_password', '')
        owner_password_confirm = request.POST.get('owner_password_confirm', '')
        owner_error = None

        if owner_mode == 'new':
            if not owner_username:
                owner_error = "Enter a username for the new Owner account."
            elif User.objects.filter(username__iexact=owner_username).exists():
                owner_error = "This username is already in use. Choose another username."
            elif len(owner_password) < 8:
                owner_error = "Owner password must be at least 8 characters."
            elif owner_password != owner_password_confirm:
                owner_error = "Owner passwords do not match."
        elif owner_mode == 'existing':
            if not owner_user_id or not User.objects.filter(pk=owner_user_id).exists():
                owner_error = "Select a valid existing Owner user."
        elif owner_mode != 'current':
            owner_error = "Select how the Owner account should be created."

        gstin_state_code = gst_state_code(gstin=gstin)
        state_error = None
        if state_code not in GST_STATE_CODES:
            state_error = "Select a valid State / UT for the business address."
        elif gstin_state_code and gstin_state_code != state_code:
            state_error = "Business State / UT must match the state code in the GSTIN."

        if owner_error or state_error or industry_error:
            messages.error(request, owner_error or state_error or industry_error)
            owner_users = User.objects.all().order_by('username')
            return render(request, 'tenant/tenant_form.html', {
                'tenant': Tenant(),
                'owner_users': owner_users,
                'page_title': 'Create New Tenant (Firm / Shop)',
                'state_choices': GST_STATE_CHOICES,
                'selected_state_code': state_code,
                'city_value': city,
                'form_data': request.POST,'owner_mode': owner_mode,
                'user_perms': get_user_permissions_context(request.user),
            })
        
        owner_user = request.user
        if owner_mode == 'existing':
            owner_user = User.objects.get(pk=owner_user_id)
        
        if Tenant.objects.filter(name__iexact=name).exists():
            messages.error(request, f"Tenant with name '{name}' already exists.")
        else:
            with transaction.atomic():
                if owner_mode == 'new':
                    owner_user = User.objects.create_user(
                        username=owner_username,
                        email=email,
                        password=owner_password,
                    )

                tenant = Tenant.objects.create(
                    user=owner_user,
                    name=name,
                    company_name=company_name,
                    address=address,
                    city=city,
                    state_code=state_code,
                    phone=phone,
                    email=email,
                    gstin=gstin,
                    gst_dealer_type=gst_dealer_type,
                    dl_number=dl_number,
                    dl_expiry_date=dl_expiry_date,
                    is_active=is_active,
                    business_mode=business_mode,
                    industry=industry,
                )
                # Tenant creation can happen while the request is scoped to an
                # existing tenant. Switch context only for this new tenant-owned
                # profile write, then restore the request context.
                from wholesaleApp.models.tenant import get_current_tenant, set_current_tenant
                previous_tenant = get_current_tenant()
                try:
                    set_current_tenant(tenant)
                    IndustryProfile.objects.create(
                        tenant=tenant,
                        industry=industry,
                        display_name=company_name,
                        is_configured=True,
                    )
                finally:
                    set_current_tenant(previous_tenant)
            log_activity(request, "CREATE", "Tenant", tenant.company_name, object_id=tenant.id, description=f"New firm/tenant '{company_name}' created for user '{owner_user.username}'.")
            
            # Link owner user's profile to the new tenant
            if hasattr(owner_user, 'profile'):
                profile = owner_user.profile
                profile.tenant = tenant
                if not owner_user.is_superuser:
                    profile.role = 'Owner'
                profile.save()
            
            if owner_user == request.user or (hasattr(request.user, 'profile') and not request.user.profile.tenant):
                request.session['active_tenant_id'] = tenant.id

            messages.success(request, f"Tenant '{name}' created successfully for owner '{owner_user.username}'.")
            return redirect('tenant_list')
            
    owner_users = User.objects.all().order_by('username')
    context = {
        'tenant': Tenant(),
        'owner_users': owner_users,
        'page_title': 'Create New Tenant (Firm / Shop)',
        'state_choices': GST_STATE_CHOICES,
        'selected_state_code': '',
        'city_value': '','owner_mode': 'new',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'tenant/tenant_form.html', context)


@tenant_owner_required
def tenant_edit(request, pk):
    """Edit details of an existing tenant/firm."""
    from django.contrib.auth.models import User
    tenant = get_object_or_404(Tenant, id=pk)
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        company_name = request.POST.get('company_name', '').strip()
        address = request.POST.get('address', '').strip()
        city = request.POST.get('city', '').strip()
        state_code = request.POST.get('state_code', '').strip()
        phone = request.POST.get('phone', '').strip()
        email = request.POST.get('email', '').strip()
        gstin = request.POST.get('gstin', '').strip()
        gst_dealer_type = request.POST.get('gst_dealer_type', 'Regular').strip()
        dl_number = request.POST.get('dl_number', '').strip()
        dl_expiry_date = request.POST.get('dl_expiry_date', '').strip() or None
        is_active = request.POST.get('is_active') == 'on'
        business_mode = request.POST.get('business_mode', 'Wholesale').strip()
        # Industry is intentionally immutable after tenant creation: changing it requires
        # an explicit data migration so existing stock and transaction semantics stay safe.
        industry = tenant.industry
        owner_user_id = request.POST.get('owner_user_id')

        gstin_state_code = gst_state_code(gstin=gstin)
        state_error = None
        if state_code not in GST_STATE_CODES:
            state_error = "Select a valid State / UT for the business address."
        elif gstin_state_code and gstin_state_code != state_code:
            state_error = "Business State / UT must match the state code in the GSTIN."

        if state_error:
            messages.error(request, state_error)
            owner_users = User.objects.all().order_by('username')
            return render(request, 'tenant/tenant_form.html', {
                'tenant': tenant,
                'owner_users': owner_users,
                'page_title': f"Edit Tenant: {tenant.name}",
                'state_choices': GST_STATE_CHOICES,
                'selected_state_code': state_code,
                'city_value': city,
                'form_data': request.POST,
                'user_perms': get_user_permissions_context(request.user),
            })
        
        if owner_user_id:
            target_user = User.objects.filter(id=owner_user_id).first()
            if target_user:
                tenant.user = target_user
                if hasattr(target_user, 'profile'):
                    target_user.profile.tenant = tenant
                    if not target_user.is_superuser:
                        target_user.profile.role = 'Owner'
                    target_user.profile.save()

        if Tenant.objects.filter(name__iexact=name).exclude(id=pk).exists():
            messages.error(request, f"Tenant with name '{name}' already exists.")
        else:
            tenant.name = name
            tenant.company_name = company_name
            tenant.address = address
            tenant.city = city
            tenant.state_code = state_code
            tenant.phone = phone
            tenant.email = email
            tenant.gstin = gstin
            tenant.gst_dealer_type = gst_dealer_type
            tenant.dl_number = dl_number
            tenant.dl_expiry_date = dl_expiry_date
            tenant.is_active = is_active
            tenant.business_mode = business_mode
            tenant.save()
            log_activity(request, "UPDATE", "Tenant", tenant.company_name, object_id=tenant.id, description=f"Tenant '{name}' updated.")
            messages.success(request, f"Tenant '{name}' updated successfully.")
            return redirect('tenant_list')
            
    owner_users = User.objects.all().order_by('username')
    context = {
        'tenant': tenant,
        'owner_users': owner_users,
        'page_title': f"Edit Tenant: {tenant.name}",
        'state_choices': GST_STATE_CHOICES,
        'selected_state_code': gst_state_code(gstin=tenant.gstin, state_code=tenant.state_code) or '',
        'city_value': tenant.city,
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'tenant/tenant_form.html', context)


def tenant_email_settings(request):
    """View for Tenant Admin/Owner to configure SMTP details for sending bills."""
    from wholesaleApp.models.tenant import TenantEmailConfig
    
    # Check permissions
    is_admin = request.user.is_superuser
    if not is_admin and hasattr(request.user, 'profile'):
        is_admin = request.user.profile.is_tenant_admin or request.user.profile.is_super_admin
        
    if not is_admin:
        messages.error(request, "Access Denied: You do not have permission to manage email settings.")
        return redirect('home')

    tenant = getattr(request, 'tenant', None)
    if not tenant:
        messages.error(request, "No active Tenant/Firm detected in the context.")
        return redirect('home')

    # Get or create SMTP config for this tenant
    config, created = TenantEmailConfig.objects.get_or_create(tenant=tenant)

    if request.method == 'POST':
        email_host = request.POST.get('email_host', '').strip()
        email_port = request.POST.get('email_port', '').strip()
        email_use_tls = request.POST.get('email_use_tls') == 'on'
        email_use_ssl = request.POST.get('email_use_ssl') == 'on'
        email_host_user = request.POST.get('email_host_user', '').strip()
        email_host_password = request.POST.get('email_host_password', '').strip()
        default_from_email = request.POST.get('default_from_email', '').strip()
        is_active = request.POST.get('is_active') == 'on'

        # Basic validations
        if not email_host or not email_host_user or not email_port:
            messages.error(request, "SMTP Host, Port, and Username/Email are required.")
        else:
            try:
                config.email_host = email_host
                config.email_port = int(email_port)
                config.email_use_tls = email_use_tls
                config.email_use_ssl = email_use_ssl
                config.email_host_user = email_host_user
                
                # Only update password if a new value is entered
                if email_host_password:
                    config.email_host_password = email_host_password
                    
                config.default_from_email = default_from_email
                config.is_active = is_active
                config.save()
                log_activity(request, "UPDATE", "TenantEmailConfig", tenant.company_name, object_id=config.id, description=f"SMTP Email settings for '{tenant.company_name}' updated.")
                
                messages.success(request, f"SMTP Email configuration for '{tenant.company_name}' updated successfully.")
                return redirect('tenant_email_settings')
            except ValueError:
                messages.error(request, "Invalid Port number.")
            except Exception as e:
                logger.error(f"Error updating SMTP settings for tenant {tenant.id}: {e}")
                messages.error(request, f"Error saving configuration: {str(e)}")

    context = {
        'config': config,
        'tenant': tenant,
        'page_title': 'Email Configuration (SMTP)',
        'user_perms': get_user_permissions_context(request.user)
    }
    return render(request, 'tenant/email_settings.html', context)

@login_required
@tenant_owner_required
def tenant_payment_settings(request):
    """Manage bank and UPI details for the currently active tenant."""
    tenant = getattr(request, 'tenant', None)
    if not tenant:
        messages.error(request, "No active firm found.")
        return redirect('home')

    # Preserve submitted values when validation fails.
    form_data = {
        'bank_account_name': tenant.bank_account_name or '',
        'bank_name': tenant.bank_name or '',
        'bank_account_number': tenant.bank_account_number or '',
        'bank_ifsc': tenant.bank_ifsc or '',
        'bank_branch': tenant.bank_branch or '',
        'upi_id': tenant.upi_id or '',
    }

    if request.method == 'POST':
        form_data = {
            'bank_account_name': request.POST.get('bank_account_name', '').strip(),
            'bank_name': request.POST.get('bank_name', '').strip(),
            'bank_account_number': request.POST.get('bank_account_number', '').strip().replace(' ', ''),
            'bank_ifsc': request.POST.get('bank_ifsc', '').strip().upper().replace(' ', ''),
            'bank_branch': request.POST.get('bank_branch', '').strip(),
            'upi_id': request.POST.get('upi_id', '').strip(),
        }
        account_number = form_data['bank_account_number']
        ifsc = form_data['bank_ifsc']
        upi_id = form_data['upi_id']

        if account_number and not account_number.isdigit():
            messages.error(request, "Bank account number must contain digits only.")
        elif ifsc and not re.fullmatch(r'[A-Z]{4}0[A-Z0-9]{6}', ifsc):
            messages.error(request, "Enter a valid IFSC code: 4 letters, then 0, followed by 6 letters or digits (11 characters total).")
        elif upi_id and not re.fullmatch(r'[A-Za-z0-9._-]{2,}@[A-Za-z0-9.-]{2,}', upi_id):
            messages.error(request, "Enter a valid UPI ID, e.g. firm@okaxis.")
        else:
            tenant.bank_account_name = form_data['bank_account_name']
            tenant.bank_name = form_data['bank_name']
            tenant.bank_account_number = account_number
            tenant.bank_ifsc = ifsc
            tenant.bank_branch = form_data['bank_branch']
            tenant.upi_id = upi_id
            tenant.save(update_fields=[
                'bank_account_name', 'bank_name', 'bank_account_number',
                'bank_ifsc', 'bank_branch', 'upi_id', 'updated_at'
            ])
            log_activity(request, "UPDATE", "TenantPaymentDetails", tenant.company_name,
                         object_id=tenant.id, description="Firm bank and UPI payment details updated.")
            messages.success(request, "Bank and UPI payment details saved successfully.")
            return redirect('tenant_payment_settings')

    return render(request, 'tenant/payment_settings.html', {
        'tenant': tenant,
        'form_data': form_data,
        'page_title': 'Firm Profile & Payment Details',
        'user_perms': get_user_permissions_context(request.user),
    })
