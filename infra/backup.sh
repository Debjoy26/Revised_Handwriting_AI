#!/bin/sh
# Near-continuous backup (Postgres pg_dump and/or SQLite snapshot) + uploads mirror.
# Cron-compatible (e.g. */5 * * * * root /opt/nbai/infra/backup.sh).
set -eu
DATA=${NBAI_BACKUP_DATA_DIR:-/var/www/handwriting/data}
MIR=/var/backups/nbai/mirror
PGSQL_OUT="$MIR/postgres.sql.gz"

mkdir -p "$MIR/media"

# 1a) Postgres logical backup (when a Phase-1 db container is running).
PG_CID="$(docker ps -q --filter "name=db" --filter "ancestor=postgres:16-alpine" | head -n1 || true)"
if [ -z "$PG_CID" ]; then
  PG_CID="$(docker ps --format '{{.ID}} {{.Names}}' | awk '/-db-1$/{print $1; exit}')"
fi
if [ -n "$PG_CID" ]; then
  docker exec "$PG_CID" sh -c 'pg_dump -U "${POSTGRES_USER:-nbai}" -d "${POSTGRES_DB:-nbai}" --clean --if-exists' | gzip > "$PGSQL_OUT.tmp" \
    && mv -f "$PGSQL_OUT.tmp" "$PGSQL_OUT"
fi

# 1b) Legacy SQLite snapshot (kept for pre-Phase-1 DBs / rollback archives).
if [ -f "$DATA/db.sqlite3" ]; then
  BCID="$(docker ps --format '{{.ID}} {{.Names}}' | awk '/-backend-1$/{print $1; exit}')"
  if [ -n "$BCID" ]; then
    if docker exec -i "$BCID" python - <<'PY' 2>/dev/null
import sqlite3
s = sqlite3.connect('/data/db.sqlite3')
d = sqlite3.connect('/data/.snap.sqlite3')
with d:
    s.backup(d)
d.close(); s.close()
PY
    then
      docker cp "$BCID:/data/.snap.sqlite3" "$MIR/db.sqlite3.tmp" >/dev/null 2>&1 \
        && mv -f "$MIR/db.sqlite3.tmp" "$MIR/db.sqlite3" || true
      docker exec "$BCID" rm -f /data/.snap.sqlite3 >/dev/null 2>&1 || true
    fi
  else
    cp -f "$DATA/db.sqlite3" "$MIR/db.sqlite3"
  fi
fi

# 2) mirror uploads incrementally
[ -d "$DATA/media" ] && rsync -a "$DATA/media/" "$MIR/media/"

# 3) keep config (secrets -> lock perms)
[ -f /opt/nbai/.env ] && { cp -f /opt/nbai/.env "$MIR/env"; chmod 600 "$MIR/env"; }

echo "backup @ $(date -u)"
