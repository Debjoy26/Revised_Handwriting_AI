#!/usr/bin/env bash
# Roll back to a known-good git ref (default: pre-phase1-stable).
#
# Safety properties:
#  - Backs up Postgres (pg_dump + JSON export) and .env BEFORE changing anything.
#  - Never deletes Docker volumes (no -v, down -v never called).
#  - Rolling back to a SQLite tag writes a NEW timestamped SQLite file (never
#    overwrites existing db.sqlite3), migrates it, and loads Postgres rows
#    excluding Phase-1-only tables (Job, LaneTurn).
#  - --remove-orphans stops Phase-1 worker/db containers so they cannot keep
#    consuming jobs after rollback, while preserving all volumes.
#  - Uses branch `rollback-work` (main is left untouched so you can roll forward).
#
# Usage (on VPS, in /opt/nbai):
#   bash infra/rollback.sh                         # to pre-phase1-stable (asks confirm)
#   bash infra/rollback.sh pre-phase1-stable --yes # non-interactive
set -euo pipefail
REF="${1:-pre-phase1-stable}"
ASSUME_YES="${2:-}"
STAMP="$(date +%Y%m%d-%H%M%S)"
cd "$(dirname "$0")/.."
CF="infra/compose.vps.yaml"
DC=(docker compose -f "$CF" --env-file .env)

echo "Rollback target: $REF"
if [ "$ASSUME_YES" != "--yes" ]; then
  read -r -p "Type yes to continue (backups are taken first): " ans
  [ "$ans" = "yes" ] || { echo "aborted"; exit 1; }
fi

BK="/var/backups/nbai-rollback-$STAMP"
mkdir -p "$BK"
cp -a .env "$BK/env" 2>/dev/null || true
echo "Backups -> $BK"

# 1) Export current Postgres data BEFORE switching images (current backend has psycopg).
if "${DC[@]}" ps --status running -q db 2>/dev/null | grep -q .; then
  echo "Backing up Postgres (pg_dump + JSON export)..."
  "${DC[@]}" exec -T db sh -c 'pg_dump -U "${POSTGRES_USER:-nbai}" "${POSTGRES_DB:-nbai}"' | gzip > "$BK/postgres.sql.gz" || true
  BCID="$("${DC[@]}" ps -q backend | head -n1 || true)"
  if [ -n "$BCID" ]; then
    if docker exec "$BCID" python manage.py dumpdata \
      --exclude contenttypes --exclude auth.permission --exclude sessions.session \
      --exclude documents.job --exclude documents.laneturnturn \
      --format json -o /tmp/rollback_export.json; then
      docker cp "$BCID:/tmp/rollback_export.json" "$BK/export.json"
    fi
  fi
fi

# 2) Check out target ref on a side branch.
git fetch --all --tags
git checkout -B rollback-work "$REF"

# 3) Rebuild and start target's web + OCR services; stop Phase-1 orphans safely.
"${DC[@]}" up -d --build --remove-orphans backend ocr-service

# 4) If target compose is SQLite-based, restore Postgres export into a NEW SQLite file.
if ! grep -q 'postgres:' "$CF"; then
  SQL_FILE="rollback-$STAMP.sqlite3"
  sed -i.rollback-bak '/^DATABASE_URL=/d' .env
  echo "DATABASE_URL=sqlite:////data/$SQL_FILE" >> .env
  "${DC[@]}" up -d --build --force-recreate --remove-orphans backend ocr-service

  if [ -f "$BK/export.json" ]; then
    echo "Loading Postgres export into fresh SQLite /data/$SQL_FILE ..."
    "${DC[@]}" run --rm --no-deps -v "$BK":/rb:ro backend python manage.py migrate --noinput
    "${DC[@]}" run --rm --no-deps -v "$BK":/rb:ro backend python manage.py loaddata /rb/export.json
    "${DC[@]}" up -d --force-recreate backend
  else
    "${DC[@]}" run --rm --no-deps backend python manage.py migrate --noinput
    "${DC[@]}" up -d --force-recreate backend
  fi
fi

echo "Rollback complete at ref: $(git rev-parse --short HEAD)"
echo "To go back forward to Phase 1 later: git checkout main && cp $BK/env .env (re-check DB settings) && ${DC[*]} up -d --build"
