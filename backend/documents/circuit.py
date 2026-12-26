"""Shared circuit breaker backed by Django cache (Redis in production).

When a downstream dependency (ocr-service / Ollama) fails repeatedly, the
breaker opens for a cooldown period and fails fast instead of piling up
blocked worker/web threads. While open, healthy parts of the app keep serving.

After cooldown, ONE half-open probe request is allowed through (`cache.add`
slot); its success closes the breaker or its failure reopens it.
"""
import logging
import os
import time

from django.core.cache import cache

log = logging.getLogger(__name__)


class CircuitOpenError(RuntimeError):
    def __init__(self, name: str, retry_after: float):
        super().__init__(f"{name} circuit breaker open (retry after {max(1, int(retry_after))}s)")
        self.name = name
        self.retry_after = retry_after


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def breaker_config() -> tuple[int, int, int]:
    return (
        max(1, _int_env("NBAI_BREAKER_FAILS", 5)),
        max(5, _int_env("NBAI_BREAKER_WINDOW", 60)),
        max(2, _int_env("NBAI_BREAKER_COOLDOWN", 30)),
    )


def _open_key(name: str) -> str:
    return f"cb_open:{name}"


def _fail_key(name: str) -> str:
    return f"cb_fails:{name}"


def _probe_key(name: str) -> str:
    return f"cb_probe:{name}"


def check(name: str) -> None:
    """Raise CircuitOpenError if circuit is open; otherwise allow (or reserve probe)."""
    try:
        if cache.get(_open_key(name)):
            retry_after = cache.get(_open_key(name) + ":until") or (time.time() + 30) - time.time()
            remaining = max(0.0, float(retry_after) - time.time())
            if remaining <= 0:
                # Cooldown expired -> half-open: only ONE probe allowed concurrently.
                if cache.add(_probe_key(name), 1, 120):
                    cache.delete(_open_key(name))
                    cache.delete(_open_key(name) + ":until")
                    return
                raise CircuitOpenError(name, _int_env("NBAI_BREAKER_COOLDOWN", 30))
            raise CircuitOpenError(name, remaining)
    except CircuitOpenError:
        raise
    except Exception:
        return  # cache unavailable -> fail-open (never break app on breaker bookkeeping)
    # Block any OTHER concurrent request while a half-open probe is in flight.
    # (Probe owner itself already passed above before _probe_key was set.)
    try:
        if cache.get(_probe_key(name)):
            raise CircuitOpenError(name, _int_env("NBAI_BREAKER_COOLDOWN", 30))
    except CircuitOpenError:
        raise
    except Exception:
        pass


def record_success(name: str) -> None:
    try:
        cache.delete(_fail_key(name))
        cache.delete(_open_key(name))
        cache.delete(_open_key(name) + ":until")
        cache.delete(_probe_key(name))
    except Exception:
        pass


def record_failure(name: str) -> None:
    fails_threshold, window, cooldown = breaker_config()
    try:
        fk = _fail_key(name)
        val = (cache.get(fk) or 0) + 1
        cache.set(fk, val, window)
        if val >= fails_threshold:
            cache.set(_open_key(name), 1, cooldown)
            cache.set(_open_key(name) + ":until", time.time() + cooldown, cooldown + 5)
            cache.delete(_probe_key(name))
            log.warning("circuit breaker OPEN for %s after %s failures (cooldown %ss)", name, val, cooldown)
    except Exception:
        pass


def state(name: str) -> dict:
    try:
        opened = bool(cache.get(_open_key(name)))
        until = float(cache.get(_open_key(name) + ":until") or 0)
        remaining = max(0.0, until - time.time()) if opened else 0.0
        is_open = opened and remaining > 0
        half_open = (not is_open) and bool(cache.get(_probe_key(name)))
        return {
            "name": name,
            "state": "open" if is_open else ("half_open" if half_open else "closed"),
            "retry_after_s": round(remaining, 1),
            "failures_in_window": cache.get(_fail_key(name)) or 0,
        }
    except Exception:
        return {"name": name, "state": "unknown", "retry_after_s": 0, "failures_in_window": 0}
