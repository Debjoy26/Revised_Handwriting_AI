"""PostgreSQL Row-Level Security (RLS) defense-in-depth on user-content tables.

Additive & reversible. Runs only on PostgreSQL (no-op on SQLite).

Model:
- `nbai_web` is a NOLOGIN, NOSUPERUSER, NOBYPASSRLS role used via `SET LOCAL ROLE`
  by `config.rls.RlsMiddleware` ONLY for web HTTP `/api/` requests inside a
  per-request transaction, with `app.current_user_id` set to the session user.
- Workers (`runworker`), `migrate`, shell, and `/admin/` do NOT use this role —
  background workers must process jobs for all users.
- Even if a view ever forgot an `owner=` filter, Postgres itself refuses to
  return/update/delete another user's rows (and rejects INSERT/UPDATE WITH CHECK).
"""
from django.db import migrations

ROLE = "nbai_web"

OWNER_COL_TABLES = [
    ("documents_document", "owner_id"),
    ("documents_job", "owner_id"),
    ("documents_idempotencyrecord", "owner_id"),
    ("spelling_personalword", "user_id"),
    ("accounts_profile", "user_id"),
]

ALL_RLS_TABLES = [t for t, _ in OWNER_COL_TABLES] + ["documents_page"]

# Session table has no RLS policy: session rows are already accessed solely by
# the unguessable random session_key cookie; needed for rolling session saves.
GRANT_TABLES = ALL_RLS_TABLES + ["audit_auditlog", "django_session"]

UID_SQL = "NULLIF(current_setting('app.current_user_id', true), '')::int"


def apply_rls(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cur:
        cur.execute(
            f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') "
            f"THEN CREATE ROLE {ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE; END IF; END $$;"
        )
        cur.execute("GRANT USAGE ON SCHEMA public TO nbai_web;")
        cur.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {', '.join(GRANT_TABLES)} TO nbai_web;")
        # Sequences needed for auto-increment PKs inserted by web role.
        cur.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO nbai_web;")

        for table, col in OWNER_COL_TABLES:
            cond = f"{col} = {UID_SQL}"
            cur.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
            cur.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
            cur.execute(f"DROP POLICY IF EXISTS nbai_owner_isolation ON {table};")
            cur.execute(
                f"CREATE POLICY nbai_owner_isolation ON {table} USING ({cond}) WITH CHECK ({cond});"
            )

        # Page rows belong to a document's owner.
        pcond = f"EXISTS (SELECT 1 FROM documents_document d WHERE d.id = documents_page.document_id AND d.owner_id = {UID_SQL})"
        cur.execute("ALTER TABLE documents_page ENABLE ROW LEVEL SECURITY;")
        cur.execute("ALTER TABLE documents_page FORCE ROW LEVEL SECURITY;")
        cur.execute("DROP POLICY IF EXISTS nbai_owner_isolation ON documents_page;")
        cur.execute(
            f"CREATE POLICY nbai_owner_isolation ON documents_page USING ({pcond}) WITH CHECK ({pcond});"
        )


def remove_rls(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cur:
        for table in ALL_RLS_TABLES:
            cur.execute(f"DROP POLICY IF EXISTS nbai_owner_isolation ON {table};")
            cur.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;")
            cur.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;")


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0009_phase1_prod_hardening"),
        ("spelling", "0001_initial"),
        ("accounts", "0003_profile_terms_accepted_at"),
        ("sessions", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(apply_rls, remove_rls),
    ]
