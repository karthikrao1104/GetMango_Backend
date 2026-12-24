import hashlib
import time

from django.conf import settings
from django.core.cache import cache
from rest_framework.exceptions import Throttled


def get_client_ip(request) -> str:
    """Return client IP safely, trusting X-Forwarded-For only up to TRUSTED_PROXY_COUNT."""
    trusted_proxies = getattr(settings, 'TRUSTED_PROXY_COUNT', 0)
    if trusted_proxies > 0:
        xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
        if xff:
            parts = [p.strip() for p in xff.split(',') if p.strip()]
            if len(parts) >= trusted_proxies:
                return parts[-trusted_proxies]
            if parts:
                return parts[0]
    return request.META.get('REMOTE_ADDR', 'unknown') or 'unknown'


def _hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:32]


def enforce_rate_limit(request, scope: str, limit: int, window_seconds: int, extra_key: str = '') -> None:
    """Simple fixed-window rate limiter backed by Django's configured cache."""
    if not getattr(settings, 'RATE_LIMIT_ENABLED', True):
        return
    ip = get_client_ip(request)
    window_bucket = int(time.time()) // window_seconds
    raw_identifier = f'{scope}:{ip}:{extra_key}:{window_bucket}'
    cache_key = f'rl:{scope}:{_hash_key(raw_identifier)}'

    # add() is atomic across standard cache backends
    added = cache.add(cache_key, 1, timeout=window_seconds + 5)
    if added:
        count = 1
    else:
        try:
            count = cache.incr(cache_key)
        except ValueError:
            cache.set(cache_key, 1, timeout=window_seconds + 5)
            count = 1

    if count > limit:
        retry_after = max(1, window_seconds - (int(time.time()) % window_seconds))
        raise Throttled(
            wait=retry_after,
            detail='Too many attempts. Please wait a moment and try again.',
        )
