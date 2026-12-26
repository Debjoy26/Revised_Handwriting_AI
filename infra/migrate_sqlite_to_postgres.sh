#!/usr/bin/env bash
# One-time, re-runnable copy of pre-Phase-1 SQLite data into Postgres.
# Safe: loaddata updates rows by primary key and resets Postgres sequences.
# Never deletes or modifies the source SQLite file.
# Run on VPS from /opt/nbai:  bash infra/migrate_sqlite_to_postgres.sh
set -euo pipefail
cd "$(dirname "$0")/.."
DC=(docker compose -f infra/compose.vps.yaml --env-file .env)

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

echo "Done. Media files live in the same /data/media directory and are untouched."
echo "Now start the full stack: ${DC[*]} up -d --build"
