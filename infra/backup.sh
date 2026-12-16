#!/bin/sh
# Near-continuous backup: safe SQLite snapshot + incremental uploads mirror + config.
# Run on demand or via cron (every ~5 min). Mirrors to /var/backups/nbai/mirror.
# (Deployed on the VPS as /opt/nbai/infra/backup.sh; cron: */5 * * * * root ...)
set -eu
DATA=/var/www/handwriting/data
MIR=/var/backups/nbai/mirror
C=infra-backend-1

mkdir -p "$MIR/media"

# 1) consistent DB snapshot via the running container (no torn copy). NOTE: -i feeds stdin.
if docker ps -qf "name=^$C$" | grep -q . && [ -f "$DATA/db.sqlite3" ]; then
  docker exec -i "$C" python - <<'PY'
import sqlite3
s = sqlite3.connect('/data/db.sqlite3')
d = sqlite3.connect('/data/.snap.sqlite3')
with d:
    s.backup(d)
d.close(); s.close()
PY
  mv -f "$DATA/.snap.sqlite3" "$MIR/db.sqlite3"
elif [ -f "$DATA/db.sqlite3" ]; then
  cp -f "$DATA/db.sqlite3" "$MIR/db.sqlite3"   # fallback if container is down
fi

# 2) mirror uploads incrementally (only new/changed files)
[ -d "$DATA/media" ] && rsync -a --delete "$DATA/media/" "$MIR/media/"

# 3) keep config (contains the Resend key -> lock perms)
[ -f /opt/nbai/.env ] && { cp -f /opt/nbai/.env "$MIR/env"; chmod 600 "$MIR/env"; }

echo "backup @ $(date -u)"
