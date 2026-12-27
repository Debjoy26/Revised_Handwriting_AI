#!/usr/bin/env bash
# One-time, re-runnable copy of pre-Phase-1 SQLite data into Postgres.
#
# Schema-drift safe & containerd-image-store safe:
# - Exports SQLite AFTER stopping old backend (cold, consistent file).
# - Uses OLD `pre-phase1-stable` Python code via `git archive` bind-mounted read-only
#   over /app inside the tagged new image (infra-backend:latest). No untagged image
#   SHA or `docker commit` needed, and old ORM never queries new `source_pdf` column.
# - Loads into Postgres with NEW code (omitted new fields take model defaults).
# - Verifies User/Document/Page counts match before declaring success.
# Run on VPS from /opt/nbai:  bash infra/migrate_sqlite_to_postgres.sh
set -euo pipefail
cd "$(dirname "$0")/.."
DC=(docker compose -f infra/compose.vps.yaml --env-file .env)

OLD_BCID="$("${DC[@]}" ps -q backend 2>/dev/null | head -n1 || true)"
DATA_SRC=""
if [ -n "$OLD_BCID" ]; then
  DATA_SRC="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$OLD_BCID")"
fi
[ -z "$DATA_SRC" ] && DATA_SRC="${NBAI_DATA_BIND:-/var/www/handwriting/data}"
if [ ! -f "$DATA_SRC/db.sqlite3" ]; then
  echo "ERROR: SQLite file not found at $DATA_SRC/db.sqlite3" >&2
  exit 1
fi

echo "0) Extract pre-Phase-1 backend code to /tmp (from git tag; does not dirty repo)"
rm -rf /tmp/nbai-old-code
mkdir -p /tmp/nbai-old-code
git archive pre-phase1-stable backend | tar -x -C /tmp/nbai-old-code
test -f /tmp/nbai-old-code/backend/manage.py

echo "1) Brief maintenance window: stop old backend so ZERO writes hit SQLite during export"
"${DC[@]}" stop backend || true

echo "2) Export old-schema SQLite using old code mount in tagged image"
docker run --rm \
  -v "/tmp/nbai-old-code/backend:/app:ro" \
  -v "$DATA_SRC:/data" \
  -e PYTHONDONTWRITEBYTECODE=1 \
  -e DATABASE_URL="sqlite:////data/db.sqlite3" \
  infra-backend:latest \
  python manage.py dumpdata \
    --exclude contenttypes --exclude auth.permission --exclude sessions.session \
    --format json -o /data/.pre_phase1_export.json

echo "3) Start Postgres + Redis and run new migrations"
"${DC[@]}" up -d db redis
"${DC[@]}" build migrate backend
"${DC[@]}" run --rm migrate

echo "4) Load into Postgres (loaddata fills new fields with defaults)"
"${DC[@]}" run --rm --no-deps backend python manage.py loaddata /data/.pre_phase1_export.json

echo "5) Verify User / Document / Page counts match between SQLite and Postgres"
COUNTS_CODE='from django.contrib.auth.models import User; from documents.models import Document, Page; print("COUNTS", User.objects.count(), Document.objects.count(), Page.objects.count())'
SQL_COUNTS="$(docker run --rm -v "/tmp/nbai-old-code/backend:/app:ro" -v "$DATA_SRC:/data" -e PYTHONDONTWRITEBYTECODE=1 -e DATABASE_URL="sqlite:////data/db.sqlite3" infra-backend:latest python manage.py shell -c "$COUNTS_CODE" | tr -d '\r' | grep '^COUNTS' || true)"
PG_COUNTS="$("${DC[@]}" run --rm --no-deps backend python manage.py shell -c "$COUNTS_CODE" | tr -d '\r' | grep '^COUNTS' || true)"
echo "SQLite:   $SQL_COUNTS"
echo "Postgres: $PG_COUNTS"
if [ -z "$SQL_COUNTS" ] || [ "$SQL_COUNTS" != "$PG_COUNTS" ]; then
  echo "MIGRATION COUNT MISMATCH — do NOT switch over yet. Re-run this script or rollback." >&2
  exit 1
fi

echo "6) Enqueue OCR jobs for any pages that were queued/mid-OCR during cutover"
"${DC[@]}" run --rm --no-deps backend python manage.py shell -c \
  'from documents import worker; print("scheduled jobs:", worker.sweep_unscheduled_pages(limit=10000))'

echo "Verified OK. Old backend remains stopped; start the full stack now:"
echo "  ${DC[*]} up -d"
