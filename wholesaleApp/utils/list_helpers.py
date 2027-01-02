from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
from django.core.cache import cache
from wholesaleApp.models.tenant import get_current_tenant
import hashlib
import json
import time
import logging

logger = logging.getLogger(__name__)


def _resolve_tenant_id(tenant_id):
    if tenant_id is not None:
        return tenant_id
    tenant = get_current_tenant()
    return tenant.id if tenant else None


def _safe_cache_get(key, default=None):
    """Return a cache value, treating an unavailable Redis server as a cache miss."""
    try:
        return cache.get(key, default)
    except Exception as exc:
        logger.warning("Cache GET failed for %s; continuing without cache: %s", key, exc)
        return default


def _safe_cache_set(key, value, timeout=86400):
    """Cache writes must never break a database-backed user operation."""
    try:
        cache.set(key, value, timeout=timeout)
        return True
    except Exception as exc:
        logger.warning("Cache SET failed for %s; continuing without cache: %s", key, exc)
        return False


def get_cache_version(prefix, tenant_id=None):
    """Retrieve/init cache version; fall back to a unique version if Redis is down."""
    tenant_id = _resolve_tenant_id(tenant_id)
    v_key = f"{prefix}_ver_{tenant_id or 'all'}"
    version = _safe_cache_get(v_key)
    if isinstance(version, int) and version:
        return version
    version = int(time.time() * 1000)
    _safe_cache_set(v_key, version, timeout=86400)
    return version


def invalidate_list_cache(prefix, tenant_id=None):
    """Invalidate cached lists without making Redis availability a write dependency."""
    tenant_id = _resolve_tenant_id(tenant_id)
    v_key = f"{prefix}_ver_{tenant_id or 'all'}"
    current = _safe_cache_get(v_key)
    new_version = current + 1 if isinstance(current, int) else int(time.time() * 1000)
    _safe_cache_set(v_key, new_version, timeout=86400)

    # Also invalidate global 'all' if tenant-specific. Failure is non-fatal.
    if tenant_id:
        all_key = f"{prefix}_ver_all"
        curr_all = _safe_cache_get(all_key)
        new_all = curr_all + 1 if isinstance(curr_all, int) else int(time.time() * 1000)
        _safe_cache_set(all_key, new_all, timeout=86400)
    return new_version


def make_cache_key(prefix, tenant_id, params_dict):
    """Construct a deterministic cache key based on version and query parameters."""
    tenant_id = _resolve_tenant_id(tenant_id)
    version = get_cache_version(prefix, tenant_id)
    # Sort keys for deterministic JSON serialization
    serialized = json.dumps(params_dict, sort_keys=True, default=str)
    param_hash = hashlib.md5(serialized.encode('utf-8')).hexdigest()[:12]
    return f"{prefix}_{tenant_id or 'all'}_v{version}_{param_hash}"

def paginate_queryset(request, queryset, default_per_page=25, allowed_per_page=(10, 25, 50, 100)):
    """
    Standard server-side paginator helper.
    Preserves all active request GET query parameters in extra_query string.
    """
    try:
        per_page = int(request.GET.get('per_page', default_per_page))
        if per_page not in allowed_per_page:
            per_page = default_per_page
    except (ValueError, TypeError):
        per_page = default_per_page

    paginator = Paginator(queryset, per_page)
    page_number = request.GET.get('page', 1)
    
    try:
        page_obj = paginator.get_page(page_number)
    except (PageNotAnInteger, EmptyPage):
        page_obj = paginator.get_page(1)

    # Build query string excluding 'page' to append to pagination links
    params = request.GET.copy()
    if 'page' in params:
        del params['page']
    extra_query = params.urlencode()

    return {
        'page_obj': page_obj,
        'paginator': paginator,
        'per_page': per_page,
        'extra_query': extra_query,
        'total_count': paginator.count
    }
