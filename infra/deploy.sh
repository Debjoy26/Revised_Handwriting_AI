#!/usr/bin/env bash
# Zero-downtime deployment with IMMEDIATE pre-deploy backup and AUTOMATIC rollback.
#
# Order of operations:
#   1. Record current git SHA + image IDs and take an immediate backup (pg_dump -Fc + media + .env).
#   2. Fetch target ref and BUILD new images first (running app is untouched during build).
#      Old image IDs are pinned under safety tags + recorded in images.tsv BEFORE build moves tags.
#   3. Apply DB migrations BEFORE replacing web containers (migrations must be additive / expand-only).
#   4. Roll workers gracefully (SIGTERM drain) and OCR service replicas.
#   5. Roll web replicas ONE AT A TIME behind `lb`:
#      - gracefully stop ONE old replica (gunicorn drains in-flight requests; lb fails over to peers),
#      - create ONLY the missing replica (--no-recreate so healthy peers are never touched),
#      - health-check the NEW replica directly BEFORE touching the next old replica,
#      - graceful `lb` nginx -s reload so lb re-resolves Docker DNS replica IPs.
#      Never both/all replicas down at once when NBAI_WEB_REPLICAS >= 2.
#   6. Health gate (HTTP through lb + DB connectivity + workers running). On ANY command error
#      or failed health gate -> AUTOMATIC ROLLBACK that re-tags the SAVED previous image IDs and
#      runs `up -d --no-build` (fast rollback in seconds, no re-build). DB restore stays opt-in
#      via NBAI_AUTO_RESTORE_DB=1 (default off protects rows written during deploy).
#
# Usage (on VPS, in /opt/nbai):
#   bash infra/deploy.sh                 # deploy origin/main
#   bash infra/deploy.sh <sha-or-tag>    # deploy a specific version
set -euo pipefail

REF="${1:-origin/main}"
cd "$(dirname "$0")/.."
STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP_ROOT="${NBAI_DEPLOY_BACKUP_ROOT:-/var/backups/nbai/deploy-backups}"
BK="$BACKUP_ROOT/$STAMP"
mkdir -p "$BK"

OLD_SHA="$(git rev-parse HEAD)"
ROLLING_BACK=0
DEPLOY_FINISHED=0

log() { echo "[deploy $(date -u +%H:%M:%S)] $*"; }

# Read a KEY from .env safely (never executes .env) so --scale matches compose `deploy.replicas`.
dotenv_get() {
  local key="$1" v=""
  if [ -f .env ]; then
    v="$(sed -n "s/^[[:space:]]*${key}=//p" .env | tail -n1 | tr -d '\r' | sed "s/^[\"']//;s/[\"']$//")"
  fi
  printf '%s' "$v"
}

env_or_dotenv() {
  local name="$1"
  local def="$2"
  local v="${!name:-}"
  if [ -z "$v" ]; then v="$(dotenv_get "$name")"; fi
  if [ -z "$v" ]; then v="$def"; fi
  printf '%s' "$v"
}

# --- automatic rollback (pre-built images, no --build) ----------------------
auto_rollback() {
  if [ "$ROLLING_BACK" -eq 1 ] || [ "$DEPLOY_FINISHED" -eq 1 ]; then
    return 0
  fi
  ROLLING_BACK=1
  trap - ERR  # never recurse
  log "AUTOMATIC ROLLBACK triggered -> restoring previous commit $OLD_SHA and previous images"

  if [ -f "$BK/compose.vps.yaml" ]; then
    # Restore pre-deploy DB snapshot ONLY when explicitly requested (default off is safer:
    # it preserves user rows written during the deploy window).
    if [ "${NBAI_AUTO_RESTORE_DB:-0}" = "1" ] && [ -f "$BK/pg.dump" ]; then
      log "Restoring pre-deploy Postgres snapshot ($BK/pg.dump)..."
      dc_old=(docker compose -f "$BK/compose.vps.yaml" --env-file .env)
      pg_u="${POSTGRES_USER:-nbai}"
      pg_d="${POSTGRES_DB:-nbai}"
      "${dc_old[@]}" stop backend worker-fg worker-llm 2>/dev/null || true
      "${dc_old[@]}" exec -T db psql -U "$pg_u" -d postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='${pg_d}' AND pid <> pg_backend_pid();" || true
      "${dc_old[@]}" exec -T db psql -U "$pg_u" -d "$pg_d" -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;" || true
      cat "$BK/pg.dump" | "${dc_old[@]}" exec -T db pg_restore -U "$pg_u" -d "$pg_d" --no-owner || true
    fi
  fi

  git checkout -B rollback-auto "$OLD_SHA" || true
  cp -f "$BK/compose.vps.yaml" infra/compose.vps.yaml 2>/dev/null || true

  # Re-tag saved previous image IDs back onto their compose image refs so compose reuses them.
  if [ -f "$BK/images.tsv" ]; then
    while IFS=$'\t' read -r _svc ref iid; do
      if [ -n "${ref:-}" ] && [ -n "${iid:-}" ]; then
        docker tag "$iid" "$ref" 2>/dev/null || true
      fi
    done < "$BK/images.tsv"
  fi

  dc_rb=(docker compose -f infra/compose.vps.yaml --env-file .env)
  "${dc_rb[@]}" up -d --no-build --remove-orphans || true
  if grep -q '^  lb:' infra/compose.vps.yaml; then
    "${dc_rb[@]}" exec -T lb nginx -s reload 2>/dev/null || true
  fi
  log "Rollback finished (no rebuild). Check: ${dc_rb[*]} ps"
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

# Pin current running image IDs BEFORE build overwrites image tags.
: > "$BK/images.tsv"
for svc in backend worker-fg worker-llm ocr-service; do
  old_cid="$("${DC_CUR[@]}" ps -q "$svc" 2>/dev/null | head -n1 || true)"
  if [ -n "$old_cid" ]; then
    img_ref="$(docker inspect -f '{{.Config.Image}}' "$old_cid" 2>/dev/null || true)"
    img_id="$(docker inspect -f '{{.Image}}' "$old_cid" 2>/dev/null || true)"
    if [ -n "$img_ref" ] && [ -n "$img_id" ]; then
      printf '%s\t%s\t%s\n' "$svc" "$img_ref" "$img_id" >> "$BK/images.tsv"
      docker tag "$img_id" "nbai-rollback/$svc:$STAMP" 2>/dev/null || true
    fi
  fi
done

# --- 2. fetch + build new images before touching running app ----------------
log "Step 2: fetch $REF and build images (running app stays live)"
git fetch --all --tags
git checkout -B deploy-work "$REF"
DC=(docker compose -f infra/compose.vps.yaml --env-file .env)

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
FG_REP="$(env_or_dotenv NBAI_FG_REPLICAS 2)"
LLM_REP="$(env_or_dotenv NBAI_LLM_REPLICAS 1)"
log "Worker target replicas from env/.env: worker-fg=$FG_REP worker-llm=$LLM_REP"
"${DC[@]}" up -d --no-deps ocr-service
"${DC[@]}" up -d --no-deps --remove-orphans --scale worker-fg="$FG_REP" worker-fg
"${DC[@]}" up -d --no-deps --remove-orphans --scale worker-llm="$LLM_REP" worker-llm

# --- helpers for rolling web replicas ---------------------------------------
reload_lb() {
  if grep -q '^  lb:' infra/compose.vps.yaml; then
    "${DC[@]}" exec -T lb nginx -s reload >/dev/null 2>&1 || true
  fi
}

wait_container_healthy() {
  local cid="$1" label="$2" i
  for i in $(seq 1 15); do
    if docker exec "$cid" python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/csrf/',timeout=5)" >/dev/null 2>&1 \
      && docker exec "$cid" python manage.py check --database default >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  log "ERROR: container $label ($cid) failed health check"
  return 1
}

# --- 5. web replicas behind lb + graceful nginx reload (ONE AT A TIME) ------
WEB_REP="$(env_or_dotenv NBAI_WEB_REPLICAS 2)"
log "Step 5: update web replicas (target=$WEB_REP) behind load balancer, rolling one at a time"
# NOTE: always pass --no-deps to `up lb` — lb depends_on backend in compose, so `up lb`
# without --no-deps would recreate BOTH backend replicas at once (breaks zero-downtime).
if grep -q '^  lb:' infra/compose.vps.yaml; then
  "${DC[@]}" up -d --no-deps lb
fi

if [ "$WEB_REP" -lt 2 ]; then
  log "WARNING: NBAI_WEB_REPLICAS=$WEB_REP < 2 -> rolling needs >=2 replicas; replacing web directly"
  "${DC[@]}" up -d --no-deps --scale backend="$WEB_REP" backend
else
  mapfile -t INITIAL_WEB_CIDS < <("${DC[@]}" ps -q backend)
  declare -A KNOWN_WEB=()
  for c in "${INITIAL_WEB_CIDS[@]}"; do
    [ -n "$c" ] && KNOWN_WEB["$c"]=1
  done

  if [ "${#INITIAL_WEB_CIDS[@]}" -eq 0 ]; then
    "${DC[@]}" up -d --no-deps --scale backend="$WEB_REP" backend
  else
    for old_cid in "${INITIAL_WEB_CIDS[@]}"; do
      [ -z "$old_cid" ] && continue
      # Only roll if this exact old container is still running (never re-touch new ones).
      if [ "$(docker inspect -f '{{.State.Running}}' "$old_cid" 2>/dev/null || true)" != "true" ]; then
        continue
      fi

      log "Rolling old web replica $old_cid (other replicas keep serving)..."
      # Graceful stop lets gunicorn finish in-flight requests; lb fails over to remaining peers.
      docker stop -t "${NBAI_WEB_DRAIN_SECONDS:-20}" "$old_cid" >/dev/null
      docker rm "$old_cid" >/dev/null 2>&1 || docker rm -f "$old_cid" >/dev/null 2>&1 || true

      # Create ONLY the missing replica; healthy running peers are never recreated.
      "${DC[@]}" up -d --no-deps --no-recreate --scale backend="$WEB_REP" backend

      new_cid=""
      for cand in $("${DC[@]}" ps -q backend); do
        if [ -z "${KNOWN_WEB[$cand]:-}" ]; then
          new_cid="$cand"
          break
        fi
      done
      if [ -z "$new_cid" ]; then
        log "ERROR: replacement web replica not found after compose up"
        false
      fi
      KNOWN_WEB["$new_cid"]=1

      # Verify the NEW replica is healthy BEFORE stopping the next old replica.
      if ! wait_container_healthy "$new_cid" "replacement web replica"; then
        false
      fi
      reload_lb
      log "Web replica $new_cid healthy (rolled $old_cid out)."
    done
  fi

  # Converge replica count (handles scale up/down cleanly with --no-recreate).
  "${DC[@]}" up -d --no-deps --no-recreate --scale backend="$WEB_REP" backend
fi

# Ensure lb runs and resolves latest replica IPs (graceful reload drops no connections).
if grep -q '^  lb:' infra/compose.vps.yaml; then
  "${DC[@]}" up -d --no-deps lb
  reload_lb
fi

# --- 6. health gate ---------------------------------------------------------
log "Step 6: health gate"
GATE_OK=0
for i in $(seq 1 24); do
  HTTP_OK=0
  DB_OK=0
  WK_OK=0
  WEB_CNT="$("${DC[@]}" ps -q backend 2>/dev/null | wc -l || echo 0)"
  if "${DC[@]}" exec -T backend python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/csrf/',timeout=5)" >/dev/null 2>&1; then
    HTTP_OK=1
  fi
  if "${DC[@]}" exec -T backend python manage.py check --database default >/dev/null 2>&1; then
    DB_OK=1
  fi
  if "${DC[@]}" ps --status running -q worker-fg 2>/dev/null | grep -q .; then
    WK_OK=1
  fi
  if [ "$HTTP_OK" -eq 1 ] && [ "$DB_OK" -eq 1 ] && [ "$WK_OK" -eq 1 ] && [ "$WEB_CNT" -ge 1 ]; then
    GATE_OK=1
    break
  fi
  sleep 5
done

if [ "$GATE_OK" -ne 1 ]; then
  log "HEALTH GATE FAILED - initiating automatic rollback"
  false  # triggers ERR trap -> auto_rollback
fi

if grep -q '^  lb:' infra/compose.vps.yaml; then
  # Verify traffic through the load balancer itself succeeds after convergence.
  LB_OK=0
  for i in $(seq 1 12); do
    if "${DC[@]}" exec -T lb wget -q -O /dev/null http://127.0.0.1:8000/api/csrf/ >/dev/null 2>&1; then
      LB_OK=1
      break
    fi
    sleep 2
  done
  if [ "$LB_OK" -ne 1 ]; then
    log "HEALTH GATE FAILED on load balancer - initiating automatic rollback"
    false
  fi
fi

DEPLOY_FINISHED=1
trap - ERR
# Untag rollback safety tags on success (only untags; live new image refs untouched).
for svc in backend worker-fg worker-llm ocr-service; do
  docker rmi "nbai-rollback/$svc:$STAMP" >/dev/null 2>&1 || true
done
log "Deploy SUCCESS at $(git rev-parse --short HEAD) (previous was $OLD_SHA)."
