"""Operations metrics endpoint (RBAC: staff/admin only).

Exposes UTC timestamp, queue depths by lane/status, circuit breaker states,
Redis cache health, and request p50/p95/p99 latency percentiles.
"""
import logging
import os
import time

from django.conf import settings
from django.core.cache import cache
from django.db.models import Count
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsStaffAdmin
from config.observability import latency_summary
from .circuit import state as circuit_state
from .models import Job

_BOOT = time.time()


class OpsMetricsView(APIView):
    permission_classes = [IsStaffAdmin]
    throttle_classes = []

    def get(self, request):
        now_ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        lanes = {}
        for row in Job.objects.values("lane", "status").annotate(n=Count("id")):
            lanes.setdefault(row["lane"], {})[row["status"]] = row["n"]
        cache_ok = True
        try:
            cache.set("nbai_ops_ping", 1, 10)
            cache_ok = cache.get("nbai_ops_ping") == 1
        except Exception:
            cache_ok = False
        lat = latency_summary()
        target_ms = float(getattr(settings, "P95_TARGET_MS", 1000.0) or 1000.0)
        min_samples = int(os.environ.get("NBAI_P95_MIN_SAMPLES", "20") or 20)
        alerts = sorted(
            b for b, st in lat.items()
            if (st.get("p95_ms") or 0) > target_ms and st.get("samples", 0) >= min_samples
        )
        if alerts:
            logging.getLogger("nbai.ops").warning(
                "latency.p95_above_target routes=%s target_ms=%s",
                alerts, target_ms, extra={"target_ms": target_ms},
            )
        return Response({
            "ts": now_ts,
            "uptime_s": round(time.time() - _BOOT, 1),
            "cache_ok": cache_ok,
            "queues": lanes,
            "circuits": [circuit_state("ocr_http"), circuit_state("ocr_reread")],
            "latency": lat,
            "p95_target_ms": target_ms,
            "p95_min_samples": min_samples,
            "p95_alerts": alerts,
            "p95_ok": not alerts,
        })
