from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render, get_object_or_404
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from wholesaleApp.models import IndustryProfile, ProductAttributeDefinition
from wholesaleApp.views.security_helpers import has_feature_access


@login_required
def master_configuration(request):
    tenant = getattr(request, "tenant", None)
    if not tenant:
        messages.error(request, "No active tenant selected.")
        return redirect("home")
    if not has_feature_access(request.user, "product_view"):
        messages.error(request, "You do not have permission to view Master Configuration.")
        return redirect("home")

    profile = IndustryProfile.objects.filter(tenant=tenant).first()
    attributes = ProductAttributeDefinition.objects.filter(
        is_active=True, tenant=tenant
    ).order_by("sort_order", "name")

    if request.method == "POST":
        if not has_feature_access(request.user, "product_edit"):
            messages.error(request, "You do not have permission to update Master Configuration.")
            return redirect("master_configuration")
        # Tenant industry is selected at creation and cannot be changed through this screen.
        messages.info(request, "Industry is fixed at tenant creation. Contact an administrator for a controlled migration.")
        return redirect("master_configuration")

    return render(request, "master/configuration.html", {
        "profile": profile,
        "attributes": attributes,
        "industry_choices": IndustryProfile.INDUSTRY_CHOICES,
        "data_types": ProductAttributeDefinition.DATA_TYPES,
        "page_title": "Master Configuration",
    })


@login_required
@require_POST
def product_attribute_create(request):
    tenant = getattr(request, "tenant", None)
    if not tenant:
        messages.error(request, "No active tenant selected.")
        return redirect("home")
    if not has_feature_access(request.user, "product_create"):
        messages.error(request, "You do not have permission to add product attributes.")
        return redirect("master_configuration")

    name = request.POST.get("name", "").strip()
    key = slugify(request.POST.get("key") or name).replace("-", "_")[:64]
    data_type = request.POST.get("data_type", "text")
    options = [item.strip() for item in request.POST.get("options", "").splitlines() if item.strip()]
    attribute = ProductAttributeDefinition(
        tenant=tenant,
        name=name,
        key=key,
        data_type=data_type,
        is_required=request.POST.get("is_required") == "on",
        is_filterable=request.POST.get("is_filterable") == "on",
        options=options,
    )
    try:
        if not name or not key:
            raise ValidationError("Attribute name is required.")
        attribute.full_clean()
        attribute.save()
        messages.success(request, "Product attribute created.")
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect("master_configuration")


@login_required
@require_POST
def product_attribute_toggle(request, pk):
    tenant = getattr(request, "tenant", None)
    if not tenant:
        messages.error(request, "No active tenant selected.")
        return redirect("home")
    if not has_feature_access(request.user, "product_edit"):
        messages.error(request, "You do not have permission to update product attributes.")
        return redirect("master_configuration")
    attribute = get_object_or_404(ProductAttributeDefinition, pk=pk, tenant=tenant)
    attribute.is_active = not attribute.is_active
    attribute.save(update_fields=["is_active", "updated_at"])
    messages.success(request, "Attribute status updated.")
    return redirect("master_configuration")
