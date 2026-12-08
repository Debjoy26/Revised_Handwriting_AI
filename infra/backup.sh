#!/usr/bin/env sh
# Backup: backend SQLite DB + uploaded media into a timestamped tarball.
# Run on the VPS (or locally for dev). Usage: sh infra/backup.sh [outdir]
set -eu
OUTDIR="${1:-./backups}"
mkdir -p "$OUTDIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="$OUTDIR/nbai-backup-$STAMP.tar.gz"
tar -czf "$DEST" backend/db.sqlite3 backend/media 2>/dev/null || \
  tar -czf "$DEST" -C backend db.sqlite3 media
echo "wrote $DEST"
ls -la "$DEST"
