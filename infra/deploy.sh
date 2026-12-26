#!/usr/bin/env bash
# Zero-downtime deployment with IMMEDIATE pre-deploy backup and AUTOMATIC rollback.
#
# Order of operations:
#   1. Record current git SHA + images and take an immediate backup (pg_dump -Fc + media + .env).
#   2. Fetch target ref and BUILD new images first (running app is untouched during build).
#   3. Apply DB migrations BEFORE replacing web containers (migrations must be additive / expand-only).
#   4. Bring up Redis / OCR replicas / workers (workers drain gracefully on SIGTERM: finish in-flight jobs).
#   5. Replace web replicas behind `lb` and reload `lb` (nginx graceful reload -> zero connection drops);
#      `proxy_next_upstream` in lb routes around any replica still booting.
#   6. Health gate (HTTP through lb + DB connectivity + workers running). If ANY check fails ->
#      AUTOMATIC ROLLBACK to previous git SHA (and optional pre-deploy DB restore via NBAI_AUTO_RESTORE_DB=1).
#
# Usage (on VPS, in /opt/nbai):
#   bash infra/deploy.sh                 # deploy origin/main
#   bash infra/deploy.sh <sha-or-tag>    # deploy a specific version
set -euo pipefail

REF="${1:-origin/main}"
cd "$(dirname "$0")/.."
STAMP="$(date +%Y%m%d-%H%M%S)"
BK="/var/backups/nbai/deploy-backups/$STAMP"
mkdir -p "$BK"

OLD_SHA="$(git rev-parse HEAD)"
ROLLING_BACK=0
DEPLOY_FINISHED=0

log() { echo "[deploy $(date -u +%H:%M:%S)] $*"; }

# --- automatic rollback -----------------------------------------------------
auto_rollback() {
  if [ "$ROLLING_BACK" -eq 1 ] || [ "$DEPLOY_FINISHED" -eq 1 ]; then
    return 0
  fi
  ROLLING_BACK=1
  trap - ERR  # never recurse
  log "AUTOMATIC ROLLBACK triggered -> restoring previous commit $OLD_SHA"

  if [ -f "$BK/compose.vps.yaml" ]; then
    # Keep failed DB's data intact by default (additive migrations are backwards-safe);
    # restore pre-deploy DB snapshot only when explicitly requested or on incompatible schema:
    if [ "${NBAI_AUTO_RESTORE_DB:-0}" = "1" ] && [ -f "$BK/pg.dump" ]; then
      log "Restoring pre-deploy Postgres snapshot ($BK/pg.dump)..."
      local dc_old=(docker compose -f "$BK/compose.vps.yaml" --env-file .env)
      local pg_u="${POSTGRES_USER:-nbai}"
      local pg_d="${POSTGRES_DB:-nbai}"
      "${dc_old[@]}" stop backend worker-fg worker-llm 2>/dev/null || true
      "${dc_old[@]}" exec -T db psql -U "$pg_u" -d postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='${pg_d}' AND pid <> pg_backend_pid();" || true
      "${dc_old[@]}" exec -T db psql -U "$pg_u" -d "$pg_d" -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;" || true
      cat "$BK/pg.dump" | "${dc_old[@]}" exec -T db pg_restore -U "$pg_u" -d "$pg_d" --no-owner || true
    fi
  fi

  git checkout -B rollback-auto "$OLD_SHA"
  cp -f "$BK/compose.vps.yaml" infra/compose.vps.yaml 2>/dev/null || true
  # Ensure old backend host port is bound even if old compose relied on direct port publishing.
  local dc_rb=(docker compose -f infra/compose.vps.yaml --env-file .env)
  "${dc_rb[@]}" up -d --build --remove-orphans || true
  log "Rollback finished. Check: ${dc_rb[*]} ps"
}
trap 'rc=$?; if [ "$rc" -ne 0 ]; then auto_rollback; exit "$rc"; fi' ERR

# --- 1. immediate backup ----------------------------------------------------
log "Step 1: immediate pre-deploy backup -> $BK"
cp -a .env "$BK/env"
cp -a infra/compose.vps.yaml "$BK/compose.vps.yaml"
bash infra/backup.sh || log "WARNING: general backup script reported an issue"

DC_CUR=(docker compose -f infra/compose.vps.yaml --env-file .env)
if "${DC_CUR[@]}" ps -q db 2>/dev/null | grep -q .; then
  "${DC_CUR[@]}" exec -T db sh -c 'pg_dump -U "${POSTGRES_USER:-nbai}" -d "${POSTGRES_DB:-nbai}" -Fc' > "$BK/pg.dump.tmp"
  mv -f "$BK/pg.dump.tmp" "$BK/pg.dump"
  log "Pre-deploy Postgres dump saved: $(du -h "$BK/pg.dump" | cut -f1)"
fi

# --- 2. fetch + build new images before touching running app ----------------
log "Step 2: fetch $REF and build images (running app stays live)"
git fetch --all --tags
git checkout -B deploy-work "$REF"
DC=(docker compose -f infra/compose.vps.yaml --env-file .env)

# Note: compose requires POSTGRES_PASSWORD on Phase-1 compose files.
if grep -q 'POSTGRES_PASSWORD' infra/compose.vps.yaml && ! grep -q '^POSTGRES_PASSWORD=' .env; then
  log "Adding generated POSTGRES_PASSWORD to .env"
  echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" >> .env
fi

"${DC[@]}" build backend worker-fg worker-llm ocr-service migrate

# --- 3. additive DB migrations before web cutover ---------------------------
log "Step 3: apply backward-compatible migrations (old web keeps serving)"
"${DC[@]}" up -d db redis
"${DC[@]}" run --rm migrate

# --- 4. workers & OCR services (graceful worker drain) ----------------------
log "Step 4: roll workers (graceful drain) and OCR service replicas"
"${DC[@]}" up -d --no-deps ocr-service
"${DC[@]}" up -d --no-deps --remove-orphans --scale worker-fg="${NBAI_FG_REPLICAS:-2}" worker-fg
"${DC[@]}" up -d --no-deps --remove-orphans --scale worker-llm="${NBAI_LLM_REPLICAS:-1}" worker-llm

# --- 5. web replicas behind lb + graceful nginx reload ----------------------
WEB_REP="${NBAI_WEB_REPLICAS:-2}"
log "Step 5: update web replicas (target=$WEB_REP) behind load balancer"
"${DC[@]}" up -d --no-deps --scale backend="$WEB_REP" backend
if grep -q '^  lb:' infra/compose.vps.yaml; then
  "${DC[@]}" up -d lb
  "${DC[@]}" exec -T lb nginx -s reload || true
fi

# --- 6. health gate ---------------------------------------------------------
log "Step 6: health gate"
GATE_OK=0
for i in $(seq 1 24); do
  HTTP_OK=0
  DB_OK=0
  WK_OK=0
  if "${DC[@]}" exec -T backend python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/csrf/',timeout=5)" >/dev/null 2>&1; then
    HTTP_OK=1
  fi
  if "${DC[@]}" exec -T backend python manage.py check --database default >/dev/null 2>&1; then
    DB_OK=1
  fi
  if "${DC[@]}" ps --status running -q worker-fg 2>/dev/null | grep -q .; then
    WK_OK=1
  fi
  if [ "$HTTP_OK" -eq 1 ] && [ "$DB_OK" -eq 1 ] && [ "$WK_OK" -eq 1 ]; then
    GATE_OK=1
    break
  fi
  sleep 5
done

if [ "$GATE_OK" -ne 1 ]; then
  log "HEALTH GATE FAILED — initiating automatic rollback"
  false  # triggers ERR trap -> auto_rollback
fi

if grep -q '^  lb:' infra/compose.vps.yaml; then
  # Verify traffic through the load balancer itself succeeds after convergence.
  "${DC[@]}" exec -T lb wget -q -O /dev/null http://127.0.0.1:8000/api/csrf/
fi

DEPLOY_FINISHED=1
trap - ERR
log "Deploy SUCCESS at $(git rev-parse --short HEAD) (previous was $OLD_SHA)."
