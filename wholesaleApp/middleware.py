from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Q

from wholesaleApp.models.tenant import Tenant, get_current_tenant, set_current_tenant


class TenantMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    @staticmethod
    def _get_profile(user):
        try:
            return user.profile
        except (AttributeError, ObjectDoesNotExist):
            return None

    def __call__(self, request):
        # Preserve an outer context used by nested requests and Django tests.
        previous_tenant = get_current_tenant()
        set_current_tenant(None)
        tenant = None
        user = getattr(request, "user", None)

        if user is not None and user.is_authenticated:
            profile = self._get_profile(user)
            is_platform_admin = bool(
                user.is_superuser or (profile and profile.is_super_admin)
            )

            # A session tenant is valid only if this user is authorized to access it.
            accessible_tenants = Tenant.objects.filter(is_active=True)
            if not is_platform_admin:
                access_filter = Q(user=user)
                if profile is not None:
                    access_filter |= Q(user_profiles__user=user)
                accessible_tenants = accessible_tenants.filter(access_filter).distinct()

            session_tenant_id = request.session.get("active_tenant_id")
            if session_tenant_id:
                tenant = accessible_tenants.filter(pk=session_tenant_id).first()
                if tenant is None:
                    request.session.pop("active_tenant_id", None)

            if tenant is None and profile is not None and profile.tenant_id:
                tenant = accessible_tenants.filter(pk=profile.tenant_id).first()

            if tenant is None:
                tenant = accessible_tenants.filter(user=user).order_by("pk").first()

            if tenant is None and is_platform_admin:
                tenant = accessible_tenants.order_by("pk").first()

            if tenant is not None:
                request.session["active_tenant_id"] = tenant.pk

        request.tenant = tenant
        set_current_tenant(tenant)
        try:
            return self.get_response(request)
        finally:
            set_current_tenant(previous_tenant)
