from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render, get_object_or_404
from django.utils.text import slugify\nfrom django.views.decorators.http import require_POST
from wholesaleApp.models import IndustryProfile, ProductAttributeDefinition
from wholesaleApp.views.security_helpers import has_feature_access


@login_required
def master_configuration(request):
    if not has_feature_access(request.user, "product_view"):
        messages.error(request, "You do not have permission to view Master Configuration.")
        return redirect("home")
    tenant = getattr(request, "tenant", None)\n    profile = IndustryProfile.objects.filter(tenant=tenant).first() if tenant else None
    attributes = ProductAttributeDefinition.objects.filter(is_active=True, tenant=tenant) if tenant else ProductAttributeDefinition.objects.none()
    if request.method == "POST":
        if not tenant:\n            messages.error(request, "No active tenant selected.")\n            return redirect("home")\n        if not getattr(request, "tenant", None):\n        messages.error(request, "No active tenant selected.")\n        return redirect("home")\n    if not has_feature_access(request.user, "product_edit"):
            messages.error(request, "You do not have permission to update Master Configuration.")
            return redirect("master_configuration")
        industry = request.POST.get("industry", "pharma")
        if industry not in dict(IndustryProfile.INDUSTRY_CHOICES):
            messages.error(request, "Select a valid industry.")
            return redirect("master_configuration")
        if profile is None:
            profile = IndustryProfile(tenant=tenant, industry=industry, display_name=request.POST.get("display_name", "").strip(), is_configured=True)
        else:
            profile.industry = industry
            profile.display_name = request.POST.get("display_name", "").strip()
            profile.is_configured = True
        profile.save()
        messages.success(request, "Industry profile saved.")
        return redirect("master_configuration")
    return render(request, "master/configuration.html", {
        "profile": profile, "attributes": attributes,
        "industry_choices": IndustryProfile.INDUSTRY_CHOICES,
        "data_types": ProductAttributeDefinition.DATA_TYPES,
        "page_title": "Master Configuration",
    })


@login_required
def product_attribute_create(request):
    if not getattr(request, "tenant", None):\n        messages.error(request, "No active tenant selected.")\n        return redirect("home")\n    if not has_feature_access(request.user, "product_create"):
        messages.error(request, "You do not have permission to add product attributes.")
        return redirect("master_configuration")
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        key = slugify(request.POST.get("key") or name).replace("-", "_")[:64]
        data_type = request.POST.get("data_type", "text")
        raw_options = request.POST.get("options", "")
        options = [item.strip() for item in raw_options.splitlines() if item.strip()]
        attribute = ProductAttributeDefinition(name=name, key=key, data_type=data_type,
            is_required=request.POST.get("is_required") == "on",
            is_filterable=request.POST.get("is_filterable") == "on", options=options)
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
def product_attribute_toggle(request, pk):
    if request.method != "POST":
        return redirect("master_configuration")
    if not has_feature_access(request.user, "product_edit"):
        messages.error(request, "You do not have permission to update product attributes.")
        return redirect("master_configuration")
    attribute = get_object_or_404(ProductAttributeDefinition, pk=pk, tenant=getattr(request, "tenant", None))
    attribute.is_active = not attribute.is_active
    attribute.save(update_fields=["is_active", "updated_at"])
    messages.success(request, "Attribute status updated.")
    return redirect("master_configuration")
