"""Structured JSON logging, request tracing (X-Request-ID), UTC timestamps,
API latency sampling for p50/p95/p99, and API access logs.

No DB models imported at module top level (safe for LOGGING formatter init).
"""
import contextvars
import json
import logging
import math
import re
import time
import uuid
from datetime import datetime, timezone as dt_timezone

from django.core.cache import cache

TRACE_ID: contextvars.ContextVar[str] = contextvars.ContextVar("nbai_trace_id", default="")
_SAFE_TRACE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def get_trace_id() -> str:
    return TRACE_ID.get() or ""


def ensure_trace_id() -> str:
    tid = TRACE_ID.get()
    if not tid:
        tid = uuid.uuid4().hex
        TRACE_ID.set(tid)
    return tid


def set_trace_id(tid: str) -> None:
    TRACE_ID.set(tid or uuid.uuid4().hex)


class JsonLogFormatter(logging.Formatter):
    """Single-line JSON log per record, always with ISO-8601 UTC timestamp + trace_id."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.now(dt_timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        tid = get_trace_id() or getattr(record, "trace_id", "") or ""
        out = {
            "ts": ts,
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "trace_id": tid,
        }
        for extra in ("method", "path", "status", "ms", "user_id", "job_id", "kind", "lane", "queue_pos", "route", "target_ms"):
            if hasattr(record, extra):
                out[extra] = getattr(record, extra)
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)[:2000]
        try:
            return json.dumps(out, default=str, ensure_ascii=False)
        except Exception:
            return json.dumps({"ts": ts, "level": record.levelname, "msg": str(record.getMessage())})


def normalize_path(path: str) -> str:
    """Collapse UUIDs and numeric segments so latency buckets don't explode."""
    s = _UUID_RE.sub("<id>", path or "")
    return re.sub(r"/\d+(/|$)", r"/<id>\1", s)


def _lat_key(bucket: str) -> str:
    import hashlib

    return "nbai_lat:" + hashlib.sha1(bucket.encode("utf-8")).hexdigest()[:20]


def record_latency(bucket: str, ms: float, window: int = 200) -> None:
    """Store recent durations for p95 computation (best-effort, never throws)."""
    try:
        key = _lat_key(bucket)
        arr = cache.get(key) or []
        arr.append(round(float(ms), 2))
        if len(arr) > window:
            arr = arr[-window:]
        cache.set(key, arr, 3600)
        idx = cache.get("nbai_lat_index") or []
        if bucket not in idx:
            idx = (idx + [bucket])[-200:]
            cache.set("nbai_lat_index", idx, 3600)
    except Exception:
        pass


def percentile(sorted_vals: list[float], p: float) -> float | None:
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * p
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return round(sorted_vals[int(k)], 2)
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo), 2)


def latency_summary() -> dict:
    out = {}
    try:
        idx = cache.get("nbai_lat_index") or []
        for bucket in idx:
            arr = sorted(cache.get(_lat_key(bucket)) or [])
            if arr:
                out[bucket] = {
                    "samples": len(arr),
                    "p50_ms": percentile(arr, 0.50),
                    "p95_ms": percentile(arr, 0.95),
                    "p99_ms": percentile(arr, 0.99),
                }
    except Exception:
        pass
    return out


class ObservabilityMiddleware:
    """Assigns/propagates X-Request-ID, records p95 samples and JSON access log."""

    def __init__(self, get_response):
        self.get_response = get_response
        self.log = logging.getLogger("nbai.access")

    def __call__(self, request):
        raw = (request.META.get("HTTP_X_REQUEST_ID") or "").strip()
        tid = raw if _SAFE_TRACE.match(raw) else uuid.uuid4().hex
        token = TRACE_ID.set(tid)
        t0 = time.perf_counter()
        status = 500
        response = None
        try:
            response = self.get_response(request)
            status = response.status_code
            return response
        finally:
            ms = round((time.perf_counter() - t0) * 1000, 2)
            try:
                if response is not None:
                    response["X-Request-ID"] = tid
                uid = None
                u = getattr(request, "user", None)
                if u is not None and getattr(u, "is_authenticated", False):
                    uid = u.pk
                if request.path.startswith("/api/"):
                    extra = {
                        "method": request.method,
                        "path": normalize_path(request.path),
                        "status": status,
                        "ms": ms,
                        "user_id": uid,
                    }
                    self.log.info("http.request", extra=extra)
                    record_latency(f"{request.method} {normalize_path(request.path)}", ms)
            except Exception:
                pass
            TRACE_ID.reset(token)
