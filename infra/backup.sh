#!/usr/bin/env bash
# Immediate / cron backup: consistent Postgres dump (both plain gz SQL and -Fc custom format
# for fast pg_restore), legacy SQLite snapshot, uploads mirror, and .env copy.
# Atomic .tmp -> mv writes and `pipefail` so a failed pg_dump never overwrites a good backup.
set -euo pipefail

DATA="${NBAI_BACKUP_DATA_DIR:-/var/www/handwriting/data}"
MIR=/var/backups/nbai/mirror
mkdir -p "$MIR/media" /var/backups/nbai/db

# 1a) Postgres backup (when Phase-1 db container is running).
PG_CID=""
for cid in $(docker ps --format '{{.ID}} {{.Names}}' | awk '{print $1}' | head -n 50); do
  nm=$(docker inspect -f '{{.Name}}' "$cid" 2>/dev/null || true)
  case "$nm" in
    *-db-1) PG_CID="$cid"; break ;;
  esac
done
if [ -z "$PG_CID" ]; then
  PG_CID="$(docker ps -q --filter "ancestor=postgres:16-alpine" | head -n1 || true)"
fi
if [ -n "$PG_CID" ]; then
  TS="$(date -u +%Y%m%d-%H%M%S)"
  # Custom-format archive (supports pg_restore) + plain gz SQL.
  docker exec "$PG_CID" sh -c 'pg_dump -U "${POSTGRES_USER:-nbai}" -d "${POSTGRES_DB:-nbai}" -Fc' > "$MIR/pg.dump.tmp"
  mv -f "$MIR/pg.dump.tmp" "$MIR/pg.dump"
  docker exec "$PG_CID" sh -c 'pg_dump -U "${POSTGRES_USER:-nbai}" -d "${POSTGRES_DB:-nbai}"' | gzip > "$MIR/postgres.sql.gz.tmp"
  mv -f "$MIR/postgres.sql.gz.tmp" "$MIR/postgres.sql.gz"
  cp -f "$MIR/pg.dump" "/var/backups/nbai/db/pg-$TS.dump"
  # Retain last 48 timestamped dumps to bound disk growth.
  ls -1t /var/backups/nbai/db/pg-*.dump 2>/dev/null | tail -n +49 | xargs -r rm -f
fi

# 1b) Legacy SQLite snapshot (if present and non-zero).
if [ -f "$DATA/db.sqlite3" ] && [ -s "$DATA/db.sqlite3" ]; then
  cp -f "$DATA/db.sqlite3" "$MIR/db.sqlite3.tmp" && mv -f "$MIR/db.sqlite3.tmp" "$MIR/db.sqlite3"
fi

# 2) Mirror uploads (no --delete so a bad delete doesn't mirror deletions over backups).
[ -d "$DATA/media" ] && rsync -a "$DATA/media/" "$MIR/media/"

# 3) Keep .env config with locked permissions.
if [ -f /opt/nbai/.env ]; then
  cp -f /opt/nbai/.env "$MIR/env"
  chmod 600 "$MIR/env"
fi

echo "backup @ $(date -u)"
