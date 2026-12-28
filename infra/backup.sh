#!/usr/bin/env bash
# Immediate / cron backup: consistent Postgres dump (both plain gz SQL and -Fc custom format
# for fast pg_restore), legacy SQLite snapshot, uploads mirror, .env copy, and optional
# off-VPS S3 push (NBAI_BACKUP_S3_BUCKET in .env).
# Atomic .tmp -> mv writes, `flock` (no overlapping runs), `pipefail` so a failed pg_dump
# never overwrites a good backup.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NBAI_BACKUP_DIR="${NBAI_BACKUP_DIR:-/var/backups/nbai}"
NBAI_ENV_FILE="${NBAI_ENV_FILE:-/opt/nbai/.env}"

# Never run two backups concurrently (overlapping cron + dirty-trigger + pre-deploy).
if command -v flock >/dev/null 2>&1; then
  exec 9>"${NBAI_BACKUP_LOCK_FILE:-/tmp/nbai-backup.lock}"
  flock -n 9 || { echo "backup already running -> skipping $(date -u +%Y-%m-%dT%H:%M:%SZ)"; exit 0; }
fi

DATA="${NBAI_BACKUP_DATA_DIR:-}"
if [ -z "$DATA" ] && [ -f "$NBAI_ENV_FILE" ]; then
  _bind=$(sed -n 's/^[[:space:]]*NBAI_DATA_BIND=//p' "$NBAI_ENV_FILE" | tail -n1 | tr -d '\r' | sed "s/^[\"']//;s/[\"']$//")
  case "$_bind" in /*) DATA="$_bind" ;; esac
fi
DATA="${DATA:-/var/www/handwriting/data}"

MIR="$NBAI_BACKUP_DIR/mirror"
mkdir -p "$MIR/media" "$NBAI_BACKUP_DIR/db"

# 1a) Postgres backup (when Phase-1 db container is running).
PG_CID=""
for cid in $(docker ps --format '{{.ID}} {{.Names}}' | awk '{print $1}' | head -n 50); do
  nm=$(docker inspect -f '{{.Name}}' "$cid" 2>/dev/null || true)
  case "$nm" in
    *-db-1) PG_CID="$cid"; break ;;
  esac
done
if [ -z "$PG_CID" ]; then
  PG_CID="$(docker ps -q --filter "ancestor=postgres:16-alpine" 2>/dev/null | head -n1 || true)"
fi
if [ -n "$PG_CID" ]; then
  TS="$(date -u +%Y%m%d-%H%M%S)"
  # Stamp dump START time: if an edit commits mid-dump, dirty marker mtime > stamp
  # so the next dirty-check immediately runs a fresh backup.
  touch "$MIR/last_dump_started"
  # Custom-format archive (supports pg_restore) + plain gz SQL.
  docker exec "$PG_CID" sh -c 'pg_dump -U "${POSTGRES_USER:-nbai}" -d "${POSTGRES_DB:-nbai}" -Fc' > "$MIR/pg.dump.tmp"
  mv -f "$MIR/pg.dump.tmp" "$MIR/pg.dump"
  docker exec "$PG_CID" sh -c 'pg_dump -U "${POSTGRES_USER:-nbai}" -d "${POSTGRES_DB:-nbai}"' | gzip > "$MIR/postgres.sql.gz.tmp"
  mv -f "$MIR/postgres.sql.gz.tmp" "$MIR/postgres.sql.gz"
  cp -f "$MIR/pg.dump" "$NBAI_BACKUP_DIR/db/pg-$TS.dump"
  # Retain last 48 timestamped dumps to bound disk growth.
  ls -1t "$NBAI_BACKUP_DIR"/db/pg-*.dump 2>/dev/null | tail -n +49 | xargs -r rm -f
fi

# 1b) Legacy SQLite snapshot (if present and non-zero).
if [ -f "$DATA/db.sqlite3" ] && [ -s "$DATA/db.sqlite3" ]; then
  cp -f "$DATA/db.sqlite3" "$MIR/db.sqlite3.tmp" && mv -f "$MIR/db.sqlite3.tmp" "$MIR/db.sqlite3"
fi

# 2) Mirror uploads (no --delete so a bad delete doesn't mirror deletions over backups).
[ -d "$DATA/media" ] && rsync -a "$DATA/media/" "$MIR/media/"

# 3) Keep .env config with locked permissions (local-only, NEVER pushed off-VPS).
if [ -f "$NBAI_ENV_FILE" ]; then
  cp -f "$NBAI_ENV_FILE" "$MIR/env"
  chmod 600 "$MIR/env"
fi

# 4) Optional off-VPS push to S3-compatible bucket (no-op unless NBAI_BACKUP_S3_BUCKET set).
# Local backups are never marked failed by a transient off-VPS network error, but log loudly.
if command -v python3 >/dev/null 2>&1 && [ -f "$REPO_DIR/infra/offsite_s3_push.py" ]; then
  PUSH_ARGS=()
  [ -f "$MIR/pg.dump" ] && PUSH_ARGS+=(--upload "$MIR/pg.dump" "db/pg.dump")
  [ -f "$MIR/postgres.sql.gz" ] && PUSH_ARGS+=(--upload "$MIR/postgres.sql.gz" "db/postgres.sql.gz")
  [ -d "$DATA/media" ] && PUSH_ARGS+=(--media-dir "$DATA/media")
  if [ "${#PUSH_ARGS[@]}" -gt 0 ]; then
    python3 "$REPO_DIR/infra/offsite_s3_push.py" --env-file "$NBAI_ENV_FILE" "${PUSH_ARGS[@]}" \
      || echo "WARNING: off-VPS S3 push failed (local backups in $MIR are safe)" >&2
  fi
fi

echo "backup @ $(date -u)"
