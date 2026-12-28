# Production Operations Runbook — Live VPS (Postgres 16, RLS, Load Balancer, Fair Job Queue)

This is the **current, live production runbook** for `https://handwriting.maxdigitaltechnologies.com`.
It records the completed Phase 1 + 28-point hardening + Postgres RLS cutover on **2026-12-27**, and how to operate, deploy, back up, and roll back the system day-to-day.

---

## 1. Live production state (verified 2026-12-27)

| Item | Value |
|---|---|
| Public domain | `https://handwriting.maxdigitaltechnologies.com` |
| Host nginx | Serves `/var/www/handwriting/dist` at `/` and proxies `^/(api\|admin\|static\|media)/` to `http://127.0.0.1:8055` (`NBAI_BACKEND_PUBLISH`) |
| VPS repo path | `/opt/nbai` (cutover commit `e19286b6` on `main`, later releases checked out by `infra/deploy.sh`) |
| Compose command | `docker compose -f infra/compose.vps.yaml --env-file .env ...` (run from `/opt/nbai`) |
| Compose project | `infra` (containers named `infra-<service>-1`, etc.) |
| Profiles | `COMPOSE_PROFILES=llm` in `.env` — enables the `ollama` service automatically |
| Primary database | **PostgreSQL 16** (`postgres:16-alpine` in container `infra-db-1`), database `nbai`, user `nbai`, host port bound loopback-only `127.0.0.1:5433:5432`, persistent volume `infra_pgdata` |
| Row-Level Security | Enabled (`0010_postgres_rls` migration; 6 `nbai_owner_isolation` policies active; `NBAI_RLS_ENABLED=1` on `backend` only) |
| Cache / rate limits / breaker state | **Redis 7** (`redis:7-alpine` in `infra-redis-1`, `maxmemory` 256MB with `allkeys-lru`, internal to Docker network, not publicly exposed) |
| Ollama (LLM) | `infra-ollama-1` (`ollama/ollama:latest`, loopback `127.0.0.1:11434`), internal URL from `ocr-service` is `http://ollama:11434`; model `qwen2.5vl:3b` (also pulled: `qwen2.5vl:7b`, `moondream:latest`); `OLLAMA_KEEP_ALIVE=30m`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1` |
| Shared files volume | Bind mount `/var/www/handwriting/data` → `/data` inside containers (`NBAI_DATA_BIND=/var/www/handwriting/data`, `NBAI_MEDIA_ROOT=/data/media`); media stays on this bind mount |
| VPS hardware | 4 vCPU, 15 GB RAM, 0 swap (container memory caps in place), ~161 GB free disk at cutover |
| Other apps on box (**never touch**) | `lgpsm-cms-api-1`, `eventqrapp-agent` and coworker nginx server blocks — leave untouched |

### Running containers after cutover

| Container(s) | Status / role |
|---|---|
| `infra-db-1` | Postgres 16 (healthy), data volume `infra_pgdata` |
| `infra-redis-1` | Redis 7 (healthy), shared cache/throttles/breakers |
| `infra-migrate-1` | One-shot migration container — **`Exited (0)` is normal** (runs `manage.py migrate` on startup and exits cleanly) |
| `infra-backend-1`, `infra-backend-2` | Two **stateless gunicorn web replicas** (healthy). Both are deliberate (`NBAI_WEB_REPLICAS=2`) — not accidental duplicates. No direct host ports; reached via `lb`. |
| `infra-lb-1` | Docker nginx load balancer (`lb`) owning `127.0.0.1:8055` (healthy). Balances across both backend replicas, fails over via `proxy_next_upstream`, gzips JSON responses. |
| `infra-ocr-service-1` | ONNX handwriting OCR service (healthy, 1 replica, `NBAI_ORT_THREADS=2`, `OCR_MEM_LIMIT=2g`); sync `def` endpoints so event loop never blocks. |
| `infra-worker-fg-1` | Foreground worker pool (`lanes=['ocr', 'rec']`, concurrency 2): page OCR, manual area/line OCR, missed-region additions. |
| `infra-worker-llm-1` | LLM worker pool (`lanes=['llm']`, concurrency 1): manual re-reads (priority 10) before background auto jobs (priority 0). |
| `infra-ollama-1` | Ollama LLM server (shared via compose network `http://ollama:11434`) |

### `.env` sizing settings added for this 4 vCPU / 15 GB shared VPS (non-secret values)

```
NBAI_LLM_MAX_LINES=200
NBAI_OCR_REPLICAS=1
NBAI_ORT_THREADS=2
NBAI_FG_REPLICAS=1
NBAI_FG_WORKER_CONCURRENCY=2
NBAI_LLM_REPLICAS=1
NBAI_LLM_WORKER_CONCURRENCY=1
NBAI_OLLAMA_NUM_PARALLEL=1
NBAI_WEB_REPLICAS=2
NBAI_WEB_WORKERS=1
NBAI_WEB_THREADS=4
NBAI_LLM_TIMEOUT_S=120
OCR_MEM_LIMIT=2g
BACKEND_MEM_LIMIT=768m
WORKER_MEM_LIMIT=768m
```
Notes:
- `POSTGRES_PASSWORD` is set in `.env` (hex, URL-safe) and never committed.
- `NBAI_COOKIE_SECURE` is intentionally **unset** on VPS so production HTTPS sets `Secure=True` cookies (`settings.py` default when `DEBUG=0`).
- `DJANGO_ALLOWED_HOSTS` in `compose.vps.yaml` is `${API_DOMAIN},127.0.0.1,localhost` so internal container/lb healthchecks (`Host: 127.0.0.1`) return 200.

### Cutover verification record
- Pre-cutover SQLite snapshot verified: `/var/backups/nbai-pre-phase1/db.sqlite3` (`PRAGMA integrity_check` = `ok`, 5 users / 5 docs / 5 pages), plus `export.json` fixture saved in `/var/backups/nbai-pre-phase1/export.json`.
- Data load: `Installed 116 object(s)` into Postgres; row counts matched SQLite `5 / 5 / 5`.
- RLS policies active on 6 tables: `accounts_profile`, `documents_document`, `documents_idempotencyrecord`, `documents_job`, `documents_page`, `spelling_personalword`.
- Pre-cutover frontend backup: `/var/www/handwriting/dist-bak-20261227-004425`.

### Important Git tags (all pushed to GitHub)

| Tag | Commit | Meaning |
|---|---|---|
| `pre-phase1-stable` | `3587fb64` | Last SQLite single-process build before Phase 1 (rollback anchor) |
| `phase1-v1` | `c05ccd30` | First Phase 1 job-queue commit set |
| `phase2-hardening` | `0848e6d8` | 28-point production hardening |
| `phase2-rls-pdf` | `7bfaaf44` | Postgres RLS + PDF export + Docker Postgres test fixes |
| `phase2-local-verified` | `a0316d60` | Local Docker full-stack verified (fix for RLS on auth/upload flows) |
| `phase2-cutover-ready` | `00c42320` | Loopback `ALLOWED_HOSTS` + cutover script fixes |

---

## 2. Automated backups (live and verified)

- **Cron entry installed for root** (verified with `crontab -l`):
  ```
  */5 * * * * /opt/nbai/infra/backup.sh >> /var/log/nbai-backup.log 2>&1
  ```
- **`infra/backup.sh`** (bash + `set -euo pipefail`, atomic `.tmp` → `mv` writes) writes:
  - `/var/backups/nbai/mirror/pg.dump` — Postgres custom-format dump (`pg_dump -Fc`; verified readable via `pg_restore -l`, 185 TOC entries).
  - `/var/backups/nbai/mirror/postgres.sql.gz` — gzipped plain SQL dump.
  - `/var/backups/nbai/db/pg-YYYYMMDD-HHMMSS.dump` — timestamped dumps (last **48** kept).
  - `/var/backups/nbai/mirror/media/` — media mirror via `rsync -a` (**without `--delete`**, so accidental deletions are not mirrored over backups).
  - `/var/backups/nbai/mirror/env` — `.env` copy (`chmod 600`).
- **Pre-deploy backups** are also taken automatically by `infra/deploy.sh` before any deploy into `/var/backups/nbai/deploy-backups/<timestamp>/` (`pg.dump` + `compose.vps.yaml` + `.env`).

---

## 3. Day-to-day operations cheat sheet

Run compose commands on the VPS from `/opt/nbai` (alias for readability: `DC="docker compose -f infra/compose.vps.yaml --env-file .env"`).

| Task | Command |
|---|---|
| Service health overview | `$DC ps` (or `docker ps --format 'table {{.Names}}\t{{.Status}}'`) |
| View logs of a service | `$DC logs backend --tail 50` / `$DC logs worker-fg --tail 50` / `$DC logs ocr-service --tail 50` / `$DC logs lb --tail 30` |
| Trace one user request/job end-to-end | Every request gets a `trace_id` (shown in frontend error as `[ref: <id>]` and returned in `X-Request-ID` header). Find it across all logs: `$DC logs --since 60m 2>&1 \| grep <trace_id>` — trace ID follows `Job.payload._trace_id` into worker logs and `X-Request-ID` into `ocr-service` logs. |
| Live p50/p95/p99 latency, queue depth, breaker state, Redis health | Log in as a **staff/admin** user in browser → open `https://handwriting.maxdigitaltechnologies.com/api/ops/metrics/` (`cache_ok: true` = Redis healthy; regular users get 403) |
| Check Ollama model loaded / RAM | `docker exec infra-ollama-1 ollama ps` (`ollama ps` empty after Ollama restart is normal; first re-read loads `qwen2.5vl:3b` in ~20–45s, then stays warm 30m) |
| Restart one service safely | `$DC restart worker-llm` (for web replicas prefer `deploy.sh` or `$DC up -d --no-deps backend` followed by `$DC exec -T lb nginx -s reload`) |
| Scale web replicas / OCR replicas | Edit values in `.env` (`NBAI_WEB_REPLICAS`, `NBAI_OCR_REPLICAS`, `NBAI_ORT_THREADS`), then `$DC up -d --no-deps --scale backend=<N> backend` and `$DC exec -T lb nginx -s reload` (remember `NBAI_OCR_REPLICAS × NBAI_ORT_THREADS` should stay near physical vCPUs — on 4 vCPU keep `NBAI_OCR_REPLICAS=1`) |
| Check Postgres counts / RLS | `$DC exec -T db psql -U nbai -d nbai -c "SELECT (SELECT count(*) FROM auth_user) AS users, (SELECT count(*) FROM documents_document) AS docs, (SELECT count(*) FROM documents_page) AS pages;"` and `... -c "SELECT tablename, policyname FROM pg_policies WHERE policyname='nbai_owner_isolation';"` |

---

## 4. Deploying changes

### A. Backend / workers / `ocr-service` — zero-downtime deploy

Start from the checkout that matches the running release. `deploy.sh` records the current `HEAD` as its rollback target and then fetches the release to deploy. Leave the checkout at the running release until the script starts.

```bash
cd /opt/nbai
bash infra/deploy.sh        # deploys origin/main
# or: bash infra/deploy.sh phase2-local-verified
```
`infra/deploy.sh` performs:
1. Immediate pre-deploy backup (`pg.dump` custom format + `.env` + `compose.vps.yaml` + media mirror) before touching code.
2. `git checkout -B deploy-work <ref>` and **builds new images while old containers keep serving**.
3. Runs **additive migrations** (`migrate` one-shot) before replacing web containers.
4. Replaces workers gracefully (`SIGTERM` drain: in-flight jobs finish within `stop_grace_period: 120s`; crashed worker jobs reclaimed via lease heartbeats).
5. Replaces `backend` replicas and runs graceful `lb` `nginx -s reload` (no connection drops).
6. Runs a health gate (HTTP on `/api/csrf/`, DB check via `manage.py check --database default`, workers running, `lb` HTTP check).
   - **On any command failure (`trap ERR`) or health gate failure:** it **automatically rolls back** to `OLD_SHA` and restores previous `compose.vps.yaml`.
   - Use the default code rollback to preserve user writes. If the database itself needs recovery, follow the restore procedure below and verify the staged database before cutover.

> Note: `deploy.sh` is for **Ubuntu VPS** (writes `/var/backups/...`), not Windows Git Bash.

### B. Frontend — upload from Windows PowerShell (assets first, `index.html` last)
Frontend is static files served by host nginx (not a container). Old content-hashed JS files are never deleted, so already-open tabs keep working.
1. On VPS (SSH terminal) backup current `dist` first:
   ```bash
   cp -a /var/www/handwriting/dist /var/www/handwriting/dist-bak-$(date +%Y%m%d-%H%M%S)
   ```
2. On Windows PowerShell (in `D:\Projects1\handwritting_AI-1`):
   ```powershell
   git checkout main; git pull --ff-only
   cd frontend
   npm run build
   scp -r dist/assets/* root@189.31.45.199:/var/www/handwriting/dist/assets/
   scp -r dist/* root@189.31.45.199:/var/www/handwriting/dist/
   ```
3. Verify on VPS:
   ```bash
   grep -o 'index-[^"]*\.js' /var/www/handwriting/dist/index.html
   curl -s https://handwriting.maxdigitaltechnologies.com/ | grep -o 'index-[^"]*\.js'
   ```
   Both hashes must match. Hard-refresh browser with `Ctrl+Shift+R`.

### Brotli note
- `lb` gzips JSON responses (`gzip on`). For static assets on host nginx, `infra/nginx/brotli-static.conf` is ready — `gzip` works without extra modules; only uncomment `brotli` lines after verifying `nginx -V` shows `ngx_brotli` (then `nginx -t` before reload).

---

## 5. Rollback and disaster recovery

### A. One-command rollback to pre-Phase-1 stable
On VPS in `/opt/nbai`:
```bash
bash infra/rollback.sh pre-phase1-stable --yes
```
What it does (never deletes Docker volumes):
- Backs up `.env` and Postgres (`pg_dump` gz + `export_rollback_data` JSON excluding `Job`/`LaneTurn`/`IdempotencyRecord` and stripping `Document.source_pdf`) into `/var/backups/nbai-rollback-<timestamp>/` **before** changing anything.
- Checks out `pre-phase1-stable` on branch `rollback-work` (`main` left untouched).
- Starts old `backend` + `ocr-service` with `--remove-orphans` (stops `lb`, `redis`, workers, `db` containers; data volumes preserved).
- Writes a **new timestamped SQLite DB** (`/data/rollback-<ts>.sqlite3`, old `db.sqlite3` never overwritten), runs `migrate` + `loaddata` of Postgres data (so users created/edited during Phase 1 are preserved), and points `.env` `DATABASE_URL` to it.
- **Also restore the matching pre-Phase-1 frontend `dist`** (see exact PowerShell snippet in `docs/ROLLBACK.md`), because `pre-phase1-stable` frontend expects synchronous 200 responses on reread endpoints.

### B. Restore Postgres from an automated backup

1. Pick the backup for the intended recovery point. In the same shell on the VPS, restore it into a new database while the application continues to use `nbai`.

```bash
cd /opt/nbai
DC=(docker compose -f infra/compose.vps.yaml --env-file .env)
STAMP=$(date -u +%Y%m%d_%H%M%S)
RESTORE_DB="nbai_restore_$STAMP"
PREVIOUS_DB="nbai_before_restore_$STAMP"
DUMP=/var/backups/nbai/db/pg-YYYYMMDD-HHMMSS.dump  # Replace with the chosen backup path.

(
  set -e
  "${DC[@]}" exec -T db pg_restore --list < "$DUMP"
  "${DC[@]}" exec -T db createdb -U nbai --template=template0 "$RESTORE_DB"
  "${DC[@]}" exec -T db pg_restore -U nbai -d "$RESTORE_DB" \
    --no-owner --single-transaction < "$DUMP"
)
```

2. Continue after the restore exits successfully. Verify the data matches the recovery point, the expected migrations and owner policies are present, and the referenced uploads are available. Check that RLS is enabled for the six owner-scoped tables.

```bash
"${DC[@]}" exec -T db psql -X -U nbai -d "$RESTORE_DB" -v ON_ERROR_STOP=1 <<'SQL'
SELECT (SELECT count(*) FROM auth_user) AS users,
       (SELECT count(*) FROM documents_document) AS documents,
       (SELECT count(*) FROM documents_page) AS pages;
SELECT tablename, rowsecurity FROM pg_tables
WHERE schemaname = 'public' AND tablename IN (
  SELECT tablename FROM pg_policies
  WHERE schemaname = 'public' AND policyname = 'nbai_owner_isolation'
) ORDER BY tablename;
SQL
```

3. After verification, schedule the cutover. Close any sessions connected to either database and let any active backup finish. Stop application traffic and swap both names in one transaction. If a rename fails, the transaction rolls back. Resolve the reported issue before retrying.

```bash
"${DC[@]}" stop lb backend worker-fg worker-llm &&
  "${DC[@]}" exec -T db psql -X -U nbai -d postgres \
    -v ON_ERROR_STOP=1 -v restored_db="$RESTORE_DB" -v previous_db="$PREVIOUS_DB" \
    --single-transaction -f - <<'SQL'
ALTER DATABASE nbai RENAME TO :"previous_db";
ALTER DATABASE :"restored_db" RENAME TO nbai;
SQL
```

4. After the swap succeeds, start the application and verify health, login, and a known document. Keep the previous database under `$PREVIOUS_DB` for recovery.

```bash
"${DC[@]}" start backend worker-fg worker-llm lb
```

---

## 6. Architecture reference (how multi-user safety & RLS work)

- **Web requests never run OCR/LLM inline:** slow POST endpoints (`Re-read`, `Re-read ALL`, `Recognize`, `Add missed region`) return `202` + `job_id` immediately; frontend polls `GET /api/jobs/<id>/` or batched `POST /api/jobs/status/`. Uploading PDFs stores `source_pdf` and enqueues `pdf_ingest` job — PDF page rendering happens in workers, never on web threads.
- **Fair job queue (`documents/jobs.py`, `Job` + `LaneTurn` tables in Postgres):**
  - Atomic CAS claim (`UPDATE ... WHERE status='queued'`) — two workers never claim the same job.
  - Per-user round-robin (`LaneTurn`) even behind >300-job backlogs; priority tiers (manual/interactive > background auto); soft per-user caps that are work-conserving when no other user waits.
  - Fixed `ThreadPoolExecutor` size per worker process — never unbounded threads.
  - Lease heartbeats + stale-lease requeue (`NBAI_JOB_LEASE_SECONDS=180`) and periodic `sweep_unscheduled_pages` so no page is stuck forever.
- **Circuit breakers (`documents/circuit.py`, `ocr-service/ocr/circuit.py`):** open after repeated failures, fail fast, and requeue jobs with `defer_job` (`Job.not_before` future timestamp, restoring `attempts` so cooldowns never burn retries).
- **Idempotency:** frontend sends `Idempotency-Key` on POST; `IdempotencyMiddleware` (outside `RlsMiddleware` transaction) stores first 2xx response in `IdempotencyRecord` (`(owner, key)` unique) and replays it on retries (`Idempotent-Replay: 1`); mismatched payload returns 409.
- **RLS (`0010_postgres_rls` + `config/rls.py`):**
  - Applies to **authenticated** `/api/` requests **except** `ACCOUNT_PATH_PREFIXES` (`/api/login`, `/api/logout`, `/api/signup`, `/api/password`, `/api/verify-email`, `/api/csrf`, `/api/me` — account endpoints that legitimately access `auth_user`; `MeView` rejects role fields with 400).
  - Sets `SET LOCAL ROLE nbai_web` (`NOBYPASSRLS`) and `app.current_user_id` inside a transaction and explicitly `RESET ROLE`s in `finally`. Anonymous requests bypass role switch but every user-data endpoint enforces `IsAuthenticated` (401/403).
  - Workers/migrations run outside middleware as the superuser DB role (`POSTGRES_USER`) so cross-user jobs work; rolling back to `pre-phase1-stable` is unaffected (superuser bypasses RLS).
- **Database connection hygiene:** use `jobs.safe_close_connections()` (skips `in_atomic_block`) — Django's `close_old_connections()` closes live transactions' connections. Postgres `OPTIONS` uses `connect_timeout: 5` (never SQLite's `timeout`).
- **Timezone / timestamps:** all logs and metrics use ISO-8601 UTC `Z` timestamps; exports include export timestamps and timestamps on API responses (`created`).

---

## 7. Local Docker trial reference (on Windows PC)

Used for pre-cutover verification. Config lives in gitignored `infra/.env.localtest` (`NBAI_COOKIE_SECURE=0` for plain HTTP on `localhost:18080`, small replica sizing). Run:
```powershell
docker compose -p nbaillocal -f infra/compose.vps.yaml --env-file infra/.env.localtest up -d --build
```
Stop (preserves local volumes): `docker compose -p nbaillocal -f infra/compose.vps.yaml --env-file infra/.env.localtest down` (never add `-v` unless intentionally wiping local DB).
Test suites: 109/109 backend tests pass on PostgreSQL 16 + Redis 7 (`DATABASE_URL`/`REDIS_URL` env) and on SQLite (4 RLS-only tests skipped on SQLite); 27 `ocr-service` tests pass; `cd frontend && npm run build` passes.
