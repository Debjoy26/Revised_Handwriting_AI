"""Role-based access control (RBAC) permission classes.

Roles are derived ONLY from server-side User flags (`is_staff` / `is_superuser`),
never from client-supplied payload fields (which are rejected in MeView).
"""
from rest_framework import permissions


class IsStaffAdmin(permissions.BasePermission):
    """Staff/admin operators only (e.g. /api/ops/metrics/, admin tooling)."""

    message = "Admin role required."

    def has_permission(self, request, view):
        u = getattr(request, "user", None)
        return bool(u and u.is_authenticated and (u.is_staff or u.is_superuser))


def user_role(user) -> str:
    if getattr(user, "is_superuser", False):
        return "superadmin"
    if getattr(user, "is_staff", False):
        return "admin"
    return "user"
