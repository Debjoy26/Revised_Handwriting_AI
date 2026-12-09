"""Append-only audit trail: who did what, when. Never edited, never deleted via the app."""
from django.contrib.auth.models import User
from django.db import models


class AuditLog(models.Model):
    created = models.DateTimeField(auto_now_add=True, db_index=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_entries")
    username = models.CharField(max_length=150, blank=True, default="")
    action = models.CharField(max_length=64, db_index=True)
    detail = models.TextField(blank=True, default="")
    ip = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        ordering = ["-created"]

    def __str__(self) -> str:
        return f"{self.created:%Y-%m-%d %H:%M:%S} {self.username or '-'} {self.action}"


def client_ip(request) -> str:
    if request is None:
        return ""
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return str(request.META.get("REMOTE_ADDR", ""))[:64]


def log(request, action: str, detail: str = "", user=None) -> None:
    """Best-effort: audit must never break the request it records."""
    try:
        u = user
        if u is None and request is not None and getattr(request, "user", None) is not None and request.user.is_authenticated:
            u = request.user
        AuditLog.objects.create(
            user=u if getattr(u, "pk", None) else None,
            username=getattr(u, "username", "") or "",
            action=action,
            detail=str(detail)[:2000],
            ip=client_ip(request),
        )
    except Exception:
        pass
