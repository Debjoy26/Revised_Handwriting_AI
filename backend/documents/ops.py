"""Operations metrics endpoint (RBAC: staff/admin only).

Exposes UTC timestamp, queue depths by lane/status, circuit breaker states,
Redis cache health, and request p50/p95/p99 latency percentiles.
"""
import time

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
        return Response({
            "ts": now_ts,
            "uptime_s": round(time.time() - _BOOT, 1),
            "cache_ok": cache_ok,
            "queues": lanes,
            "circuits": [circuit_state("ocr_http"), circuit_state("ocr_reread")],
            "latency": latency_summary(),
        })
