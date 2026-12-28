"""Production /admin lockdown middleware.

When ADMIN_LOCKDOWN is enabled:
- `/admin` and `/admin/*` return 404 (no login form exposed) unless:
  1. User is ALREADY authenticated via a staff/superuser session (login via main app `/`), and
  2. If ADMIN_ALLOWED_IPS is non-empty, client IP is in that allowlist.

Client IP respects trusted proxy count (`NUM_PROXIES`) so X-Forwarded-For spoofing
from clients cannot bypass the optional IP allowlist.
"""
from django.conf import settings
from django.http import HttpResponseNotFound
from rest_framework.settings import api_settings


def client_ip_for_request(request) -> str:
    xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    num_proxies = int(getattr(api_settings, "NUM_PROXIES", 1) or 0)
    if xff and num_proxies > 0:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if len(parts) >= num_proxies:
            return parts[-num_proxies]
        if parts:
            return parts[0]
    return (request.META.get("REMOTE_ADDR") or "").strip()


class AdminLockdownMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(settings, "ADMIN_LOCKDOWN", False):
            path = request.path or ""
            if path == "/admin" or path.startswith("/admin/"):
                u = getattr(request, "user", None)
                is_staff_session = bool(
                    u is not None and getattr(u, "is_authenticated", False)
                    and (getattr(u, "is_staff", False) or getattr(u, "is_superuser", False))
                )
                ip_ok = True
                allowed_raw = (getattr(settings, "ADMIN_ALLOWED_IPS", "") or "").strip()
                if allowed_raw:
                    allowed = {item.strip() for item in allowed_raw.split(",") if item.strip()}
                    ip_ok = client_ip_for_request(request) in allowed
                if not (is_staff_session and ip_ok):
                    return HttpResponseNotFound()
        return self.get_response(request)
