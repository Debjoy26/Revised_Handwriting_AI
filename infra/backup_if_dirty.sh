#!/usr/bin/env bash
# Runs backup.sh ONLY when user content changed after the last dump started.
# Intended for root cron every minute:
#   * * * * * /opt/nbai/infra/backup_if_dirty.sh >> /var/log/nbai-backup.log 2>&1
# Keep the existing */5 baseline cron and pre-deploy backups alongside it.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NBAI_BACKUP_DIR="${NBAI_BACKUP_DIR:-/var/backups/nbai}"
NBAI_ENV_FILE="${NBAI_ENV_FILE:-$REPO_DIR/.env}"
MIR="$NBAI_BACKUP_DIR/mirror"

DATA="${NBAI_BACKUP_DATA_DIR:-}"
if [ -z "$DATA" ]; then
  BCID="$( { docker ps --filter name=-backend- --format '{{.ID}}' 2>/dev/null || true; } | head -n1 )"
  if [ -n "$BCID" ]; then
    DATA="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$BCID" 2>/dev/null || true)"
  fi
fi
if [ -z "$DATA" ] && [ -f "$NBAI_ENV_FILE" ]; then
  _bind=$(sed -n 's/^[[:space:]]*NBAI_DATA_BIND=//p' "$NBAI_ENV_FILE" | tail -n1 | tr -d '\r' | sed "s/^[\"']//;s/[\"']$//")
  case "$_bind" in /*) DATA="$_bind" ;; esac
fi
DATA="${DATA:-/var/www/handwriting/data}"

MARKER="$DATA/.nbai-backup-dirty"
STAMP="$MIR/last_dump_started"

if [ -f "$MARKER" ] && { [ ! -f "$STAMP" ] || [ "$MARKER" -nt "$STAMP" ]; }; then
  echo "content changed -> running backup @ $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  exec bash "$REPO_DIR/infra/backup.sh"
fi
