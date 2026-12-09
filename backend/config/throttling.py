"""Write-path throttles. Reads are never throttled (polling must stay cheap).

Note: DRF binds THROTTLE_RATES at import time, so get_rate() reads the
live settings on every call. That keeps rates configurable (env vars,
override_settings in tests) instead of frozen to the import-time dict.
"""
import math
import time

from django.core.cache import cache
from rest_framework.exceptions import APIException
from rest_framework.throttling import BaseThrottle, ScopedRateThrottle


class WriteThrottle(ScopedRateThrottle):
    def get_rate(self):
        from rest_framework.settings import api_settings

        try:
            return api_settings.DEFAULT_THROTTLE_RATES[self.scope]
        except KeyError:
            raise APIException(f"No throttle rate set for '{self.scope}' scope", code=500)

    def allow_request(self, request, view):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return True
        return super().allow_request(request, view)


class OcrQuotaThrottle(BaseThrottle):
    """Per-user OCR budget: sliding window in cache, 429 + Retry-After when spent.

    Counts OCR-costly writes only (uploads + targeted re-reads); safe reads
    always pass so status polling, review, and export never trip it. Distinct
    from *busy*: being over quota answers 429 immediately, while an occupied
    engine still surfaces as "processing" on poll.

    Single-process cache assumption (same as the rest of this stack): run more
    workers only behind a shared cache (Redis), otherwise each process keeps
    its own budget.
    """

    scope = "ocr"
    DEFAULT_RATE = "30/min"

    def get_rate(self):
        from rest_framework.settings import api_settings

        rates = getattr(api_settings, "DEFAULT_THROTTLE_RATES", None) or {}
        return rates.get(self.scope, self.DEFAULT_RATE)

    @staticmethod
    def _parse(rate):
        """Parse "30/min" (DRF style) and extended "5/10s" (N per M seconds).

        DRF itself only understands a bare unit ("s"/"m"/"h"/"d" as the
        first character), so multi-second windows like "1/2s" need this.
        """
        import re

        num, _, period = str(rate).partition("/")
        num = int(num)
        m = re.match(r"^\s*(\d*)\s*([smhd])", (period or "m").strip().lower())
        mult = int(m.group(1)) if m and m.group(1) else 1
        unit = m.group(2) if m else "m"
        seconds = mult * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
        return num, seconds

    def allow_request(self, request, view):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return True
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return True  # anonymous writes are covered by the auth scope
        num, period = self._parse(self.get_rate())
        now = time.time()
        key = f"throttle_ocr_{user.pk}"
        history = [t for t in (cache.get(key) or []) if t > now - period]
        if len(history) >= num:
            self._wait = max(1, math.ceil(history[0] + period - now))
            cache.set(key, history, period)
            return False
        history.append(now)
        cache.set(key, history, period)
        return True

    def wait(self):
        wait = getattr(self, "_wait", None)
        return wait if wait else None
