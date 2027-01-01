from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Q

from wholesaleApp.models.tenant import Tenant, set_current_tenant


class TenantMiddleware:
    """Resolve only tenants the current user is authorised to access."""

    def __init__(self, get_response):
        self.get_response = get_response

    @staticmethod
    def _get_profile(user):
        try:
            return user.profile
        except (AttributeError, ObjectDoesNotExist):
            return None

    def _get_accessible_tenants(self, user, is_platform_admin):
        tenants = Tenant.objects.filter(is_active=True)
        if is_platform_admin:
            return tenants
        return tenants.filter(Q(user=user) | Q(user_profiles__user=user)).distinct()

    def __call__(self, request):
        # Always clear any stale context before resolving this request.
        set_current_tenant(None)
        tenant = None

        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            profile = self._get_profile(user)
            is_platform_admin = bool(
                user.is_superuser or (profile and profile.is_super_admin)
            )
            accessible_tenants = self._get_accessible_tenants(user, is_platform_admin)

            session_tenant_id = request.session.get("active_tenant_id")
            if session_tenant_id:
                tenant = accessible_tenants.filter(pk=session_tenant_id).first()
                if tenant is None:
                    # Never keep an unauthorised or inactive tenant in the session.
                    request.session.pop("active_tenant_id", None)

            if tenant is None and profile and profile.tenant_id:
                tenant = accessible_tenants.filter(pk=profile.tenant_id).first()

            if tenant is None:
                tenant = accessible_tenants.filter(user=user).order_by("pk").first()

            # Platform admins may enter the first active firm when no firm is selected.
            if tenant is None and is_platform_admin:
                tenant = accessible_tenants.order_by("pk").first()

            if tenant is not None:
                request.session["active_tenant_id"] = tenant.pk

        request.tenant = tenant
        set_current_tenant(tenant)
        try:
            return self.get_response(request)
        finally:
            set_current_tenant(None)
