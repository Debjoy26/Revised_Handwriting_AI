#!/usr/bin/env bash
# One-time, re-runnable copy of pre-Phase-1 SQLite data into Postgres.
# Safe: loaddata updates rows by primary key and resets Postgres sequences.
# Never deletes or modifies the source SQLite file.
# Verifies User/Document/Page counts match before declaring success (aborts cutover if not).
# Run on VPS from /opt/nbai:  bash infra/migrate_sqlite_to_postgres.sh
set -euo pipefail
cd "$(dirname "$0")/.."
DC=(docker compose -f infra/compose.vps.yaml --env-file .env)

echo "0) Brief maintenance window: stop old backend so ZERO writes hit SQLite during export"
# Old workers ran inside the backend container, so stopping backend freezes SQLite writes.
"${DC[@]}" stop backend || true

echo "1) Start Postgres + run migrations"
"${DC[@]}" up -d db
"${DC[@]}" build migrate backend
"${DC[@]}" run --rm migrate

echo "2) Export rows from SQLite (/data/db.sqlite3 inside /data volume)"
"${DC[@]}" run --rm --no-deps \
  -e DATABASE_URL="sqlite:////data/db.sqlite3" \
  backend python manage.py dumpdata \
    --exclude contenttypes --exclude auth.permission --exclude sessions.session \
    --exclude documents.job --exclude documents.laneturnturn \
    --format json -o /data/.pre_phase1_export.json

echo "3) Load into Postgres"
"${DC[@]}" run --rm --no-deps \
  backend python manage.py loaddata /data/.pre_phase1_export.json

echo "4) Verify User / Document / Page counts match between SQLite and Postgres"
COUNTS_CODE='from django.contrib.auth.models import User; from documents.models import Document, Page; print("COUNTS", User.objects.count(), Document.objects.count(), Page.objects.count())'
SQL_COUNTS="$("${DC[@]}" run --rm --no-deps -e DATABASE_URL="sqlite:////data/db.sqlite3" backend python manage.py shell -c "$COUNTS_CODE" | tr -d '\r' | grep '^COUNTS' || true)"
PG_COUNTS="$("${DC[@]}" run --rm --no-deps backend python manage.py shell -c "$COUNTS_CODE" | tr -d '\r' | grep '^COUNTS' || true)"
echo "SQLite:   $SQL_COUNTS"
echo "Postgres: $PG_COUNTS"
if [ -z "$SQL_COUNTS" ] || [ "$SQL_COUNTS" != "$PG_COUNTS" ]; then
  echo "MIGRATION COUNT MISMATCH — do NOT switch over yet. Re-run this script or inspect before proceeding." >&2
  exit 1
fi

echo "5) Enqueue OCR jobs for any pages that were queued/mid-OCR during cutover"
"${DC[@]}" run --rm --no-deps backend python manage.py shell -c \
  'from documents import worker; print("scheduled jobs:", worker.sweep_unscheduled_pages(limit=10000))'

echo "Verified OK. Old backend remains stopped; start the full Phase 1 stack now:"
echo "  ${DC[*]} up -d --build"
