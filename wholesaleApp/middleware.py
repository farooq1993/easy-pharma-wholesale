from django.contrib.messages import constants as message_levels
from django.contrib.messages import get_messages
from django.http import JsonResponse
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


class KeepFormOnErrorMiddleware:
    """Keep a filled form on screen when the server rejects it.

    Forms marked ``data-keep-form`` are posted in the background with the
    ``X-Keep-Form`` header. A rejected save then returns only the error text, so
    the page does not reload and nothing the user typed is lost.
    Must be listed after ``MessageMiddleware``.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.method != 'POST' or request.headers.get('X-Keep-Form') != '1':
            return response

        storage = get_messages(request)
        queued = getattr(storage, '_queued_messages', [])  # added by this request
        errors = [str(m) for m in queued if m.level >= message_levels.ERROR]
        saved = any(m.level == message_levels.SUCCESS for m in queued)
        if errors and not saved:
            # Shown on this page now, so do not repeat them on the next one.
            queued[:] = [m for m in queued if m.level < message_levels.ERROR]
            return JsonResponse({'errors': errors})
        if response.status_code in (301, 302, 303):
            return JsonResponse({'redirect': response['Location']})
        return response
