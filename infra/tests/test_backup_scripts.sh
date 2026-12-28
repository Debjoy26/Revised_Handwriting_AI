#!/usr/bin/env bash
# End-to-end tests of infra/backup.sh and infra/backup_if_dirty.sh with mock docker/rsync.
# Run in bash (Linux / WSL): bash infra/tests/test_backup_scripts.sh
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

export MOCK_DATA_HOST="$WORK/data"
export MOCK_LOG="$WORK/docker.log"
mkdir -p "$MOCK_DATA_HOST/media/pages" "$WORK/bin"
echo "page-bytes" > "$MOCK_DATA_HOST/media/pages/p1.png"
cat > "$WORK/.env" <<'EOF'
POSTGRES_PASSWORD=testpw
NBAI_DATA_BIND=/some/nonexistent/env/bind
EOF

# Mock docker
cat > "$WORK/bin/docker" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
echo "docker $*" >> "$MOCK_LOG"
args="$*"
if [ "${1:-}" = "ps" ]; then
  if [[ "$args" == *name=-backend-* ]]; then
    echo "cidWEB"
  elif [[ "$args" == *ancestor=postgres* ]]; then
    echo "cidDB"
  else
    printf 'cidDB infra-db-1\ncidWEB infra-backend-1\n'
  fi
  exit 0
fi
if [ "${1:-}" = "inspect" ]; then
  fmt="${3:-}"
  last="${@: -1}"
  if [[ "$fmt" == *'.Name'* ]]; then
    if [ "$last" = "cidDB" ]; then echo "/infra-db-1"; else echo "/infra-backend-1"; fi
  elif [[ "$fmt" == *'.Mounts'* ]]; then
    printf '%s' "$MOCK_DATA_HOST"
  fi
  exit 0
fi
if [ "${1:-}" = "exec" ]; then
  cmd="${5:-}"
  if [[ "$cmd" == *Fc* ]]; then
    printf 'CUSTOM_DUMP_BYTES_V1\n'
  else
    printf 'SELECT 1;\n'
  fi
  exit 0
fi
exit 0
EOF
chmod +x "$WORK/bin/docker"

# Mock rsync (portable without rsync installed on host)
cat > "$WORK/bin/rsync" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
args=("$@")
n=${#args[@]}
src="${args[$((n-2))]}"
dst="${args[$((n-1))]}"
mkdir -p "$dst"
cp -a "$src"/. "$dst"/
EOF
chmod +x "$WORK/bin/rsync"

export PATH="$WORK/bin:$PATH"
export NBAI_BACKUP_DIR="$WORK/backups"
export NBAI_ENV_FILE="$WORK/.env"
export NBAI_BACKUP_DATA_DIR="$MOCK_DATA_HOST"
export NBAI_BACKUP_LOCK_FILE="$WORK/backup.lock"

MIR="$NBAI_BACKUP_DIR/mirror"

# 1. Immediate backup writes all artifacts + stamp.
out=$(bash "$REPO_DIR/infra/backup.sh" 2>&1)
[[ "$out" == *"backup @"* ]] || { echo "FAIL step1 out: $out"; exit 1; }
[[ "$(cat "$MIR/pg.dump")" == "CUSTOM_DUMP_BYTES_V1" ]] || { echo "FAIL pg.dump content"; exit 1; }
[[ "$(gzip -dc "$MIR/postgres.sql.gz")" == "SELECT 1;" ]] || { echo "FAIL sql.gz content"; exit 1; }
[[ -f "$MIR/last_dump_started" ]] || { echo "FAIL missing stamp"; exit 1; }
[[ -f "$MIR/media/pages/p1.png" ]] || { echo "FAIL media mirror"; exit 1; }
[[ "$(stat -c '%a' "$MIR/env")" == "600" ]] || { echo "FAIL env perms"; exit 1; }
echo "PASS 1: backup.sh writes verified dump, gz SQL, stamp, media mirror, chmod-600 env"

# 2. Dirty marker absent -> backup_if_dirty.sh skips.
out=$(bash "$REPO_DIR/infra/backup_if_dirty.sh" 2>&1)
[[ "$out" != *"content changed"* ]] || { echo "FAIL step2 should skip: $out"; exit 1; }
echo "PASS 2: backup_if_dirty skips when no activity"

# 3. Marker older than last dump start -> skips.
MARKER="$MOCK_DATA_HOST/.nbai-backup-dirty"
touch -d '2000-01-01 00:00:00 UTC' "$MARKER"
touch -d '2026-01-01 00:00:00 UTC' "$MIR/last_dump_started"
out=$(bash "$REPO_DIR/infra/backup_if_dirty.sh" 2>&1)
[[ "$out" != *"content changed"* ]] || { echo "FAIL step3 old marker should skip: $out"; exit 1; }
echo "PASS 3: backup_if_dirty skips when marker predates last dump"

# 4. Marker newer than last dump start (edit during/after backup) -> triggers backup.sh.
touch -d '2026-02-01 00:00:00 UTC' "$MARKER"
out=$(bash "$REPO_DIR/infra/backup_if_dirty.sh" 2>&1)
[[ "$out" == *"content changed"* && "$out" == *"backup @"* ]] || { echo "FAIL step4 should run: $out"; exit 1; }
echo "PASS 4: backup_if_dirty triggers backup immediately after content change"

# 5. Overlap protection via flock: concurrent backup skips cleanly.
before_dump=$(cat "$MIR/pg.dump")
(
  exec 9>"$NBAI_BACKUP_LOCK_FILE"
  flock 9
  sleep 3
) &
LOCK_PID=$!
sleep 0.4
out=$(bash "$REPO_DIR/infra/backup.sh" 2>&1)
kill "$LOCK_PID" 2>/dev/null || true
wait "$LOCK_PID" 2>/dev/null || true
[[ "$out" == *"backup already running"* ]] || { echo "FAIL step5 lock not respected: $out"; exit 1; }
[[ "$(cat "$MIR/pg.dump")" == "$before_dump" ]] || { echo "FAIL step5 dump modified while locked"; exit 1; }
echo "PASS 5: flock prevents overlapping concurrent backups"

# 6. Off-VPS push failure never destroys or fails local backups (warns loudly, exit 0).
printf 'NBAI_BACKUP_S3_BUCKET=bucket-without-creds\n' >> "$WORK/.env"
out=$(bash "$REPO_DIR/infra/backup.sh" 2>&1)
[[ "$out" == *"backup @"* && "$out" == *"off-VPS S3 push failed"* ]] || { echo "FAIL step6 resilience: $out"; exit 1; }
[[ -s "$MIR/pg.dump" ]] || { echo "FAIL step6 pg.dump missing"; exit 1; }
echo "PASS 6: off-VPS push failure warns but never breaks local backups"

echo "ALL BACKUP SCRIPT TESTS PASSED"
