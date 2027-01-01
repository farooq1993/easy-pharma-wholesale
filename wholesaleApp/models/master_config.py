"""Configurable, industry-neutral master data for multi-industry tenants."""
from django.core.exceptions import ValidationError
from django.db import models
from wholesaleApp.models.tenant import TenantModel


class IndustryProfile(TenantModel):
    INDUSTRY_CHOICES = (
        ("pharma", "Pharmaceuticals"),
        ("fmcg", "FMCG"),
        ("electronics", "Electronics"),
        ("garments", "Garments & Apparel"),
        ("hardware", "Hardware & Building Materials"),
        ("general", "General Wholesale"),
        ("other", "Other"),
    )
    industry = models.CharField(max_length=32, choices=INDUSTRY_CHOICES, default="pharma")
    display_name = models.CharField(max_length=120, blank=True)
    settings = models.JSONField(default=dict, blank=True)
    is_configured = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Industry Profile"
        verbose_name_plural = "Industry Profiles"
        constraints = [
            models.UniqueConstraint(fields=("tenant",), name="uniq_industry_profile_per_tenant")
        ]

    def clean(self):
        if not isinstance(self.settings, dict):
            raise ValidationError({"settings": "Industry settings must be a JSON object."})

    def __str__(self):
        return f"{self.get_industry_display()} — {self.tenant}"


class ProductAttributeDefinition(TenantModel):
    DATA_TYPES = (
        ("text", "Text"),
        ("number", "Number"),
        ("decimal", "Decimal"),
        ("boolean", "Yes / No"),
        ("date", "Date"),
        ("choice", "Dropdown"),
    )
    name = models.CharField(max_length=100)
    key = models.SlugField(max_length=64)
    data_type = models.CharField(max_length=16, choices=DATA_TYPES, default="text")
    is_required = models.BooleanField(default=False)
    is_filterable = models.BooleanField(default=False)
    options = models.JSONField(default=list, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("sort_order", "name")
        constraints = [
            models.UniqueConstraint(fields=("tenant", "key"), name="uniq_product_attribute_key_per_tenant")
        ]

    def clean(self):
        if not isinstance(self.options, list):
            raise ValidationError({"options": "Options must be a JSON list."})
        if self.data_type == "choice" and not self.options:
            raise ValidationError({"options": "Add at least one option for a dropdown attribute."})
        if self.data_type != "choice" and self.options:
            raise ValidationError({"options": "Options are only supported for dropdown attributes."})

    def __str__(self):
        return self.name
