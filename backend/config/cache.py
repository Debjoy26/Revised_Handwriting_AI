"""Resilient Redis cache backend: shared across processes/replicas, never fatal.

If Redis is unreachable or times out, every cache operation degrades safely
(returns default / fails open on locks-add so throttles don't take down the site)
instead of raising a 500 to users. Warnings are rate-limited to avoid log floods.
"""
import logging
import time

from django.core.cache.backends.redis import RedisCache

log = logging.getLogger(__name__)
_LAST_WARN = {"t": 0.0}


def _warn(op: str, e: Exception) -> None:
    now = time.time()
    if now - _LAST_WARN["t"] > 30:
        _LAST_WARN["t"] = now
        log.warning("cache backend unavailable on %s (%s: %s) — degrading safely", op, type(e).__name__, e)


class ResilientRedisCache(RedisCache):
    def get(self, key, default=None, version=None):
        try:
            return super().get(key, default=default, version=version)
        except Exception as e:
            _warn("get", e)
            return default

    def set(self, key, value, timeout=None, version=None):
        try:
            return super().set(key, value, timeout=timeout, version=version)
        except Exception as e:
            _warn("set", e)
            return False

    def add(self, key, value, timeout=None, version=None):
        try:
            return super().add(key, value, timeout=timeout, version=version)
        except Exception as e:
            _warn("add", e)
            return True  # fail-open: never block traffic because cache is down

    def delete(self, key, version=None):
        try:
            return super().delete(key, version=version)
        except Exception as e:
            _warn("delete", e)
            return False

    def get_many(self, keys, version=None):
        try:
            return super().get_many(keys, version=version)
        except Exception as e:
            _warn("get_many", e)
            return {}

    def set_many(self, data, timeout=None, version=None):
        try:
            return super().set_many(data, timeout=timeout, version=version) or []
        except Exception as e:
            _warn("set_many", e)
            return []

    def delete_many(self, keys, version=None):
        try:
            super().delete_many(keys, version=version)
        except Exception as e:
            _warn("delete_many", e)

    def has_key(self, key, version=None):
        try:
            return super().has_key(key, version=version)
        except Exception as e:
            _warn("has_key", e)
            return False

    def touch(self, key, timeout=None, version=None):
        try:
            return super().touch(key, timeout=timeout, version=version)
        except Exception as e:
            _warn("touch", e)
            return False

    def clear(self):
        try:
            super().clear()
        except Exception as e:
            _warn("clear", e)
