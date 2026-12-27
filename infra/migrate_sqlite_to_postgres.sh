#!/usr/bin/env bash
# One-time, re-runnable copy of pre-Phase-1 SQLite data into Postgres.
# Safe: loaddata updates rows by primary key and resets Postgres sequences.
# Never deletes or modifies the source SQLite file.
#
# Schema-drift safe: SQLite is exported by the OLD backend image's own ORM (which
# knows only pre-0008 columns — never SELECTs new `source_pdf` column), then loaded
# into Postgres with the NEW code (omitted new fields take model defaults).
# Verifies User/Document/Page counts match before declaring success.
set -euo pipefail
cd "$(dirname "$0")/.."

OLD_DC=(docker compose -f infra/compose.vps.yaml --env-file .env)

# Capture OLD backend container image & /data volume source BEFORE building new images.
OLD_BCID="$("${OLD_DC[@]}" ps -q backend 2>/dev/null | head -n1 || true)"
OLD_IMAGE=""
DATA_SRC=""
if [ -n "$OLD_BCID" ]; then
  OLD_IMAGE="$(docker inspect -f '{{.Image}}' "$OLD_BCID")"
  DATA_SRC="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$OLD_BCID")"
fi
if [ -z "$OLD_IMAGE" ] || [ -z "$DATA_SRC" ]; then
  echo "ERROR: could not determine old backend image and /data volume source (is old backend present?)" >&2
  exit 1
fi

echo "0) Brief maintenance window: stop old backend so ZERO writes hit SQLite during export"
# Tag a snapshot image of the exact old container code: `docker run` by bare untagged
# sha256 fails on Docker with the containerd image store; a named tag always works.
"${OLD_DC[@]}" stop backend || true
docker commit "$OLD_BCID" nbai-old-code:cutover >/dev/null

echo "1) Export old-schema SQLite using OLD backend ORM (no source_pdf column queried)"
docker run --rm \
  -v "$DATA_SRC:/data" \
  -e DATABASE_URL="sqlite:////data/db.sqlite3" \
  nbai-old-code:cutover \
  python manage.py dumpdata \
    --exclude contenttypes --exclude auth.permission --exclude sessions.session \
    --format json -o /data/.pre_phase1_export.json

# Build new compose files after code is already checked out to Phase-1 commit.
DC=(docker compose -f infra/compose.vps.yaml --env-file .env)

echo "2) Start Postgres + run new migrations (creates Phase-1 tables + columns)"
"${DC[@]}" up -d db redis
"${DC[@]}" build migrate backend
"${DC[@]}" run --rm migrate

echo "3) Load export into Postgres (loaddata fills new fields like source_pdf with defaults)"
"${DC[@]}" run --rm --no-deps backend python manage.py loaddata /data/.pre_phase1_export.json

echo "4) Verify User / Document / Page counts match between SQLite and Postgres"
COUNTS_CODE='from django.contrib.auth.models import User; from documents.models import Document, Page; print("COUNTS", User.objects.count(), Document.objects.count(), Page.objects.count())'
SQL_COUNTS="$(docker run --rm -v "$DATA_SRC:/data" -e DATABASE_URL="sqlite:////data/db.sqlite3" nbai-old-code:cutover python manage.py shell -c "$COUNTS_CODE" | tr -d '\r' | grep '^COUNTS' || true)"
PG_COUNTS="$("${DC[@]}" run --rm --no-deps backend python manage.py shell -c "$COUNTS_CODE" | tr -d '\r' | grep '^COUNTS' || true)"
echo "SQLite:   $SQL_COUNTS"
echo "Postgres: $PG_COUNTS"
if [ -z "$SQL_COUNTS" ] || [ "$SQL_COUNTS" != "$PG_COUNTS" ]; then
  echo "MIGRATION COUNT MISMATCH — do NOT switch over yet. Old backend is stopped; re-run this script or rollback." >&2
  exit 1
fi

echo "5) Enqueue OCR jobs for any pages that were queued/mid-OCR during cutover"
"${DC[@]}" run --rm --no-deps backend python manage.py shell -c \
  'from documents import worker; print("scheduled jobs:", worker.sweep_unscheduled_pages(limit=10000))'

echo "Verified OK. Old backend remains stopped; start the full stack (includes redis + lb + workers):"
echo "  ${DC[*]} up -d --build"
