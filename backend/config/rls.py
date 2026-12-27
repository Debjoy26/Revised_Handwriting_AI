"""PostgreSQL Row-Level Security middleware (defense-in-depth on `/api/`).

Active only when `NBAI_RLS_ENABLED=1` AND database engine is PostgreSQL.
For each `/api/` request:
- Resolves `request.user` BEFORE switching role (so session/auth lookups run
  with normal privileges and `request.user` is cached).
- Opens a single transaction, runs `SET LOCAL ROLE nbai_web` (NOLOGIN role with
  RLS policies enforced, NOBYPASSRLS) and sets `app.current_user_id` to that
  user's id (empty string for anonymous -> policies match zero rows).
- On commit/rollback `SET LOCAL ROLE` and `SET LOCAL` config automatically reset,
  so pooled connections never leak a role or user id to the next request.

Workers, migrations, management commands, and `/admin/` never pass through this
middleware, so cross-user job execution and admin tools work normally.
"""
import os

from django.db import connection, transaction


# Narrow public-auth / account self-service endpoints that legitimately read or
# write auth_user (login/signup/password reset/account deletion via MeView.delete).
# Every document/page/job/export/spelling endpoint still runs under strict RLS.
ACCOUNT_PATH_PREFIXES = (
    "/api/login",
    "/api/logout",
    "/api/signup",
    "/api/password",
    "/api/verify-email",
    "/api/csrf",
    "/api/me",
)


class RlsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            os.environ.get("NBAI_RLS_ENABLED", "0") != "1"
            or connection.vendor != "postgresql"
            or not request.path.startswith("/api/")
            or request.path.startswith(ACCOUNT_PATH_PREFIXES)
        ):
            return self.get_response(request)

        u = getattr(request, "user", None)
        uid = str(u.pk) if (u is not None and u.is_authenticated) else ""
        if not uid:
            # Anonymous non-auth /api/ requests: data views enforce IsAuthenticated.
            return self.get_response(request)
        try:
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute("SET LOCAL ROLE nbai_web")
                    cur.execute("SELECT set_config('app.current_user_id', %s, true)", [uid])
                return self.get_response(request)
        finally:
            # Explicitly RESET ROLE (Postgres SET LOCAL survives inner savepoint
            # release if an outer transaction is open, e.g. ATOMIC_REQUESTS or
            # test harnesses — never leak nbai_web role to subsequent code).
            try:
                with connection.cursor() as cur:
                    cur.execute("RESET ROLE")
                    cur.execute("SELECT set_config('app.current_user_id', '', true)")
            except Exception:
                pass
