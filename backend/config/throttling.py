"""Write-path throttles. Reads are never throttled (polling must stay cheap).

Note: DRF binds THROTTLE_RATES at import time, so get_rate() reads the
live settings on every call. That keeps rates configurable (env vars,
override_settings in tests) instead of frozen to the import-time dict.
"""
from rest_framework.exceptions import APIException
from rest_framework.throttling import ScopedRateThrottle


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
