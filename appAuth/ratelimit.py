import ipaddress
import logging
import random
from datetime import timedelta

from django.db import connection, transaction
from django.utils import timezone

from .models import RateLimitCounter

logger = logging.getLogger(__name__)

PURGE_CHANCE = 0.01


def _parse_ip(value):
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def _is_loopback(value):
    ip = _parse_ip(value)
    return ip is not None and ip.is_loopback


def client_ip(request):
    remote = (request.META.get("REMOTE_ADDR") or "").strip()
    if _is_loopback(remote):
        real = (request.META.get("HTTP_X_REAL_IP") or "").strip()
        if _parse_ip(real) is not None:
            return real
    return remote or "0.0.0.0"


def limiter_ip(request):
    ip = _parse_ip(client_ip(request))
    if ip is None:
        return "unknown"
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def _upsert(key, window_seconds):
    now = timezone.now()
    fresh_expiry = now + timedelta(seconds=window_seconds)
    table = connection.ops.quote_name(RateLimitCounter._meta.db_table)
    sql = (
        f"INSERT INTO {table} (key, count, expires_at) VALUES (%s, 1, %s) "
        f"ON CONFLICT (key) DO UPDATE SET "
        f"count = CASE WHEN {table}.expires_at <= %s THEN 1 ELSE {table}.count + 1 END, "
        f"expires_at = CASE WHEN {table}.expires_at <= %s THEN %s ELSE {table}.expires_at END "
        f"RETURNING count, expires_at"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, [key, fresh_expiry, now, now, fresh_expiry])
        return cursor.fetchone()


def _purge():
    try:
        RateLimitCounter.objects.filter(expires_at__lt=timezone.now()).delete()
    except Exception:
        logger.exception("rate limiter purge failed")


def hit(scope, ident, limit, window_seconds):
    key = f"{scope}:{ident}"[:200]
    try:
        with transaction.atomic():
            count, expires_at = _upsert(key, window_seconds)
    except Exception:
        logger.exception("rate limiter failed, allowing the request")
        return True, 0
    if random.random() < PURGE_CHANCE:
        _purge()
    if count <= limit:
        return True, 0
    left = max(1, int((expires_at - timezone.now()).total_seconds()))
    return False, left


def trip(scope, seconds):
    try:
        RateLimitCounter.objects.update_or_create(
            key=f"trip:{scope}",
            defaults={"count": 1, "expires_at": timezone.now() + timedelta(seconds=seconds)},
        )
    except Exception:
        logger.exception("rate limiter trip failed")


def is_tripped(scope):
    try:
        return RateLimitCounter.objects.filter(
            key=f"trip:{scope}", expires_at__gt=timezone.now()
        ).exists()
    except Exception:
        logger.exception("rate limiter breaker check failed, treating as tripped")
        return True
