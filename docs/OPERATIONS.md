# Production Operations Runbook — Live VPS (Postgres 16, RLS, Load Balancer, Fair Job Queue)

This is the **current, live production runbook** for `https://handwriting.maxdigitaltechnologies.com`.
It records the completed Phase 1 + 28-point hardening + Postgres RLS cutover on **2026-12-27**, and how to operate, deploy, back up, and roll back the system day-to-day.

> **New owner taking over?** Start with **[`docs/PRODUCTION_HANDOVER.md`](PRODUCTION_HANDOVER.md)** (access, secrets, env reference, admin recovery, security housekeeping, repo map, incident playbook) and **[`docs/DEPLOY.md`](DEPLOY.md)** for deploy steps.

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
| Ollama (LLM) | `infra-ollama-1` (`ollama/ollama:latest`, loopback `127.0.0.1:11434`), internal URL from `ocr-service` is `http://ollama:11434`; model `qwen2.5vl:3b` (also pulled: `qwen2.5vl:7b`, `moondream:latest`); `OLLAMA_KEEP_ALIVE=30m`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, **`OLLAMA_CONTEXT_LENGTH=4096` (`NBAI_OLLAMA_CTX`), `OLLAMA_MEM_LIMIT=7g`** |
| Shared files volume | Bind mount `/var/www/handwriting/data` → `/data` inside containers (`NBAI_DATA_BIND=/var/www/handwriting/data`, `NBAI_MEDIA_ROOT=/data/media`); media stays on this bind mount |
| VPS hardware | 4 vCPU, 15 GB RAM, 0 swap (container memory caps in place), ~161 GB free disk at cutover |
| Other apps on box (**never touch**) | `lgpsm-cms-api-1`, `eventqrapp-agent` and coworker nginx server blocks — leave untouched |

### Running containers

> **Container index numbers change during rolling deploys** (e.g. `infra-backend-9` / `infra-backend-10` are normal after rolling). Never hardcode `infra-backend-1`/`2` in scripts — find IDs via `docker compose ... ps -q backend`.

| Container(s) | Status / role |
|---|---|
| `infra-db-1` | Postgres 16 (healthy), data volume `infra_pgdata` |
| `infra-redis-1` | Redis 7 (healthy), shared cache/throttles/breakers |
| `infra-migrate-1` | One-shot migration container — **`Exited (0)` is normal** (runs `manage.py migrate` on startup and exits cleanly) |
| Two `infra-backend-<N>` containers | Two **stateless gunicorn web replicas** (healthy). Both are deliberate (`NBAI_WEB_REPLICAS=2`) — not accidental duplicates. No direct host ports; reached via `lb`. |
| `infra-lb-1` | Docker nginx load balancer (`lb`) owning `127.0.0.1:8055` (healthy). Balances across both backend replicas, fails over via `proxy_next_upstream`, gzips JSON responses. |
| `infra-ocr-service-1` | ONNX handwriting OCR service (healthy, 1 replica, `NBAI_ORT_THREADS=2`, **`OCR_MEM_LIMIT=3g`** on `.env`, detector budget `2752` max side / `3.5M` pixels); sync `def` endpoints so event loop never blocks. |
| `infra-worker-fg-1` (1 container on `.env`) | Foreground worker pool (`lanes=['ocr', 'rec']`, concurrency 2): page OCR, manual area/line OCR, missed-region additions. `NBAI_JOB_MAX_ATTEMPTS=4` with backoff in compose. |
| `infra-worker-llm-1` (1 container) | LLM worker pool (`lane=['llm']`, concurrency 1): manual re-reads (priority 10) before background auto jobs (priority 0). |
| `infra-ollama-1` | Ollama LLM server (shared via compose network `http://ollama:11434`), `OLLAMA_MEM_LIMIT=7g`, `OLLAMA_CONTEXT_LENGTH=4096`. |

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
OCR_MEM_LIMIT=3g
OLLAMA_MEM_LIMIT=7g
NBAI_OLLAMA_CTX=4096
BACKEND_MEM_LIMIT=768m
WORKER_MEM_LIMIT=768m
```
Notes:
- `NBAI_LLM_MAX_LINES=200` is currently in VPS `.env` — auto LLM queues uncertain/low-confidence lines **first** within this cap on separate `worker-llm` lane (never blocks page OCR). Lower to `16`–`24` if you want lighter/faster background AI per page on CPU. Manual Re-read ignores this cap.
- Workers also default `NBAI_JOB_MAX_ATTEMPTS=4` and `NBAI_JOB_RETRY_BASE_S=5` (5s/10s/20s backoff) via `compose.vps.yaml`.
- `POSTGRES_PASSWORD` is set in `.env` (hex, URL-safe) and never committed. `OCR_MEM_LIMIT` / `OLLAMA_MEM_LIMIT` in `.env` override compose defaults, so they must be updated in `.env` when raising limits.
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

## 2. Automated backups (local + activity-triggered + optional off-VPS)

### Cron schedule (root crontab on VPS)
The **5-minute baseline cron is already installed and verified**. To also enable **activity-triggered** backups (adds a cron entry; never removes existing entries):
```
*/5 * * * * /opt/nbai/infra/backup.sh >> /var/log/nbai-backup.log 2>&1
* * * * * /opt/nbai/infra/backup_if_dirty.sh >> /var/log/nbai-backup.log 2>&1
```

### How activity-triggered backups close the 5-minute gap
- Whenever user content changes — `Document`, `Page`, or `PersonalWord` created/updated/deleted, and when any background job (`ocr_page`, `pdf_ingest`, `region_reread`, etc.) finishes — the backend/worker touches the dirty marker file `/data/.nbai-backup-dirty` (`NBAI_BACKUP_TRIGGER_FILE` in `compose.vps.yaml`; on the host that is `/var/www/handwriting/data/.nbai-backup-dirty` or the Docker volume mount behind `/data`).
- Once per minute, `infra/backup_if_dirty.sh` checks if that marker was modified **after `mirror/last_dump_started`** (the timestamp taken *before* `pg_dump` started). Only if there were writes does it run `backup.sh`.
- **Result:** if nobody is editing, zero extra work happens. When users are active, their uploads/edits are backed up within **≤1 minute** (and you can run `bash infra/backup.sh` manually for an immediate point-in-time snapshot). Dumps **never** run inside web HTTP requests.
- `backup.sh` uses **`flock`** (`/tmp/nbai-backup.lock`) so overlapping cron / dirty-trigger / pre-deploy runs never run two `pg_dump`s at once, and comparing marker mtime to dump *start* time guarantees an edit that committed mid-dump triggers a fresh dump next minute.

### What `infra/backup.sh` writes locally
- `/var/backups/nbai/mirror/pg.dump` — Postgres custom-format dump (`pg_dump -Fc`; verified readable via `pg_restore -l`).
- `/var/backups/nbai/mirror/postgres.sql.gz` — gzipped plain SQL dump.
- `/var/backups/nbai/db/pg-YYYYMMDD-HHMMSS.dump` — timestamped dumps (last **48** kept).
- `/var/backups/nbai/mirror/media/` — media mirror via `rsync -a` (**without `--delete`**).
- `/var/backups/nbai/mirror/env` — `.env` copy (`chmod 600`, **local only — never pushed to S3**).

### Off-VPS push (survives total loss of the VPS) — opt-in via `.env`
`infra/offsite_s3_push.py` is pure Python stdlib (no `pip` install needed on the VPS) and uploads to **any S3-compatible bucket** with AWS Signature V4. It is **disabled until `NBAI_BACKUP_S3_BUCKET` is set**. When enabled, every `backup.sh` run (manual, pre-deploy, dirty-trigger, or 5-min cron) also pushes `pg.dump` + `postgres.sql.gz` and incrementally syncs new/changed media files to the bucket (compared by size; **never deletes remote objects**).

Add these to `/opt/nbai/.env` (keep `.env` permissions private):
- **Cloudflare R2 example** (`AWS_DEFAULT_REGION=auto` is required by R2):
  ```dotenv
  NBAI_BACKUP_S3_BUCKET=nbai-private-backups
  NBAI_BACKUP_S3_PREFIX=nbai-backups
  NBAI_BACKUP_S3_ENDPOINT=https://<your-account-id>.r2.cloudflarestorage.com
  AWS_DEFAULT_REGION=auto
  AWS_ACCESS_KEY_ID=<r2-access-key-id>
  AWS_SECRET_ACCESS_KEY=<r2-secret-access-key>
  ```
- **AWS S3 example** (leave `NBAI_BACKUP_S3_ENDPOINT` blank):
  ```dotenv
  NBAI_BACKUP_S3_BUCKET=nbai-private-backups
  NBAI_BACKUP_S3_PREFIX=nbai-backups
  NBAI_BACKUP_S3_ENDPOINT=
  AWS_DEFAULT_REGION=us-east-1
  AWS_ACCESS_KEY_ID=<aws-access-key-id>
  AWS_SECRET_ACCESS_KEY=<aws-secret-access-key>
  ```
  Bucket should be private with Block Public Access on (enabling versioning + a lifecycle rule is recommended so overwritten `pg.dump` snapshots are retained historically).
- **Safety behavior:** if off-VPS push fails (network hiccup, wrong credentials), `backup.sh` logs `WARNING: off-VPS S3 push failed` into `/var/log/nbai-backup.log` but **still succeeds and keeps local backups intact**. Local backups are never deleted by remote operations.

- **Pre-deploy backups** are also taken automatically by `infra/deploy.sh` before any deploy into `/var/backups/nbai/deploy-backups/<timestamp>/` (`pg.dump` + `compose.vps.yaml` + `.env` + `images.tsv`).

### Infra script test commands (runnable locally)
- `backend/.venv/Scripts/python.exe -m unittest discover -s infra/tests` (S3 SigV4 vs `botocore` + push tests — run with `backend/.venv` python so `botocore` is installed for comparison)
- `bash infra/tests/test_backup_scripts.sh` (mock-Docker backup + dirty-check + flock tests)
- `bash infra/tests/test_deploy_script.sh` (stateful mock-Docker rolling deploy + auto-rollback tests)

---

## 3. Day-to-day operations cheat sheet

Run compose commands on the VPS from `/opt/nbai` (alias for readability: `DC="docker compose -f infra/compose.vps.yaml --env-file .env"`).

| Task | Command |
|---|---|
| Service health overview | `$DC ps` (or `docker ps --format 'table {{.Names}}\t{{.Status}}'`) |
| View logs of a service | `$DC logs backend --tail 50` / `$DC logs worker-fg --tail 50` / `$DC logs ocr-service --tail 50` / `$DC logs lb --tail 30` |
| Trace a user request/job end-to-end (server-side) | Users intentionally see **generic friendly messages** (no `[ref:]` on screen). Every response carries `X-Request-ID` header and every JSON access log line has `trace_id`. Find recent failing traces with `$DC logs backend --since 30m 2>&1 \| grep '"status": 5' \| tail -n 20`, then grep one across all services: `$DC logs --since 60m 2>&1 \| grep <trace_id>` — trace follows `Job.payload._trace_id` into worker logs and `X-Request-ID` into `ocr-service` logs. (Trace for a specific user is also in `Job.payload->>'_trace_id'`.) |
| Live p50/p95/p99 latency, queue depth, breaker state, Redis health | Log in as a **staff/admin** user in browser → open `https://handwriting.maxdigitaltechnologies.com/api/ops/metrics/` (`cache_ok: true` = Redis healthy; regular users get 403). `p95_ok`/`p95_alerts` flag routes above `NBAI_P95_TARGET_MS` (default 1000ms) with >=`NBAI_P95_MIN_SAMPLES` (default 20) samples; breaches also log `latency.p95_above_target` warnings |
| Run p95 load test (read-only GETs — safe on live site) | On VPS (or PC with Python): `cd /opt/nbai && python3 infra/load_test.py --base-url https://handwriting.maxdigitaltechnologies.com --username <user> --password '<pass>' --requests 60 --concurrency 5 --max-p95-ms 1500`. Exit `0` = pass, `1` = p95/error target missed, `2` = login/URL failed. Without `--username/--password` it tests anonymous `/api/csrf/` |
| Run backup immediately / inspect backup log | `bash /opt/nbai/infra/backup.sh` and `tail -n 40 /var/log/nbai-backup.log` |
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
1. Immediate pre-deploy backup (`pg.dump` custom format + `.env` + `compose.vps.yaml` + media mirror) **and pins old running image IDs** (`images.tsv` + `nbai-rollback/*` safety tags) before any build.
2. `git checkout -B deploy-work <ref>` and **builds new images while old containers keep serving**.
3. Runs **additive migrations** (`migrate` one-shot) before replacing web containers.
4. Replaces workers gracefully (`SIGTERM` drain: in-flight jobs finish within `stop_grace_period: 120s`; crashed worker jobs reclaimed via lease heartbeats).
5. **Rolls `backend` web replicas ONE AT A TIME** behind `lb` (when `NBAI_WEB_REPLICAS>=2`, default 2):
   - Brings `lb` up with `up -d --no-deps lb` — never `up -d lb` without `--no-deps`, because `lb`'s `depends_on: backend` would otherwise recreate both web replicas simultaneously.
   - Stops **one** old replica gracefully (`docker stop -t 20` — `lb` fails over to remaining peer(s) with `proxy_connect_timeout 2s` and `proxy_next_upstream`).
   - Creates **only the missing replica** via `up -d --no-deps --no-recreate` — healthy running peers are **never** recreated.
   - Health-checks **the new container directly** (`/api/csrf/` + `manage.py check --database default`) **before stopping the next old replica**.
   - Runs graceful `lb` `nginx -s reload` after each healthy replica so `lb` re-resolves Docker DNS container IPs without dropping connections.
6. Runs a health gate (HTTP on `/api/csrf/`, DB check via `manage.py check --database default`, workers running, running web replica count >= 1, and `lb` HTTP `wget` check).
   - **On any command failure (`trap ERR`) or health gate failure:** it **automatically rolls back** to `OLD_SHA` and previous `compose.vps.yaml`, **re-tags the saved previous image IDs** onto their original refs, and runs `up -d --no-build --remove-orphans` (**fast rollback in seconds — NO image rebuild**) plus graceful `lb` reload.
   - By default DB restore on auto-rollback is **off** (additive migrations are backwards-safe, and not touching the DB protects rows users saved during the deploy). To also restore the pre-deploy DB snapshot on auto-rollback: `NBAI_AUTO_RESTORE_DB=1 bash infra/deploy.sh`.
   - On success, rollback safety image tags are untagged.

**One-time VPS activation of the new scripts & activity trigger** (after pulling commits):
```bash
cd /opt/nbai
git pull --ff-only
bash infra/deploy.sh            # rolls new backend code (dirty marker env + rolling deploy) using new deploy.sh
# Add the 1-minute activity-triggered backup cron line (preserves existing 5-minute line):
crontab -l 2>/dev/null > /tmp/nbai_ct || true
grep -v 'backup_if_dirty.sh' /tmp/nbai_ct > /tmp/nbai_ct_new || true
cat /tmp/nbai_ct >> /tmp/nbai_ct_new
echo '* * * * * /opt/nbai/infra/backup_if_dirty.sh >> /var/log/nbai-backup.log 2>&1' >> /tmp/nbai_ct_new
crontab /tmp/nbai_ct_new
rm -f /tmp/nbai_ct /tmp/nbai_ct_new
crontab -l
```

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

### Compression note (Brotli intentionally dropped)
- **Brotli was dropped by user decision (2026-12-28).** Gzip is enabled at `lb` for API/JSON (`gzip on`) and in the host-nginx gzip config for static assets (JS/CSS/JSON). Do not enable `ngx_brotli`; `infra/nginx/brotli-static.conf` is kept only as an unused reference file.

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

### OCR OOM / restart incident safeguards (2026-12-28 fix)
- **Exact `det.run` OOM cause & fix (`det_pre.py`):** photos like `2296×4080` (`min side ≥1280` → scale `1.0`, capped at old `DET_MAX_SIDE=4000`) produced a `2240×4000` (**9 MP**) tensor fed into `det.onnx` — `det.run` allocated **>2 GiB of ORT activations** and was **cgroup OOM-killed (`exit 137`, `OOMKilled=true`, kernel `Memory cgroup out of memory: Killed process ... (uvicorn)` with zero HTTP 500 log)**. Fix: single-factor tensor budget `NBAI_DET_MAX_SIDE` default `2752` + `NBAI_DET_MAX_PIXELS` default `3,500,000` (~3.5 MP, min side stays ≥1280). Container memory limits raised on this 16 GB VPS: `OCR_MEM_LIMIT=3g`, `OLLAMA_MEM_LIMIT=7g` (its `llama-server` was also OOM-killed at 5g on `qwen2.5vl:3b` vision KV buffers), with `OLLAMA_CONTEXT_LENGTH` (`NBAI_OLLAMA_CTX`) default `4096` to bound KV-cache RAM. **Note:** `.env` explicit `OCR_MEM_LIMIT`/`OLLAMA_MEM_LIMIT` override compose defaults — update them in `.env` and recreate `ollama` with `--profile llm` as well as running `deploy.sh` for `ocr-service`.
- **`ocr-service` crop retention fix (`ocr/engine.py`):** `recognize()` previously appended every full-resolution line crop into `crops` even when HTR re-read was off (`NBAI_HTR != 1`) — on a single noisy/dense page with hundreds/thousands of contours that could blow past `OCR_MEM_LIMIT=2g` and get SIGKILLed by cgroup OOM (symptoms: `/ocr` connections drop with `RemoteDisconnected` and no HTTP 500 logged, `ocr-service` `RestartCount` climbs, other jobs hit `Connection refused`/DNS errors and fail). Now crops are only retained when `htr` is enabled, each region is isolated (`try/except` skips one bad contour without failing the page), and `rec_pre` caps extreme aspect stretch (`NBAI_REC_MAX_RATIO` default `40`).
- **Retry backoff + attempts:** `fail_job` requeues retryable failures with exponential backoff (`NBAI_JOB_RETRY_BASE_S` default `5` → 5s/10s/20s `not_before`) so retries wait for a restarting `ocr-service`. `worker-fg` and `worker-llm` set `NBAI_JOB_MAX_ATTEMPTS` default `4` in `compose.vps.yaml` (overridable in `.env`).
- **Auto AI read stays ON (`NBAI_AUTO_LLM_PASS=1` default)** but `enqueue_auto_llm_jobs` now enqueues **low-confidence / low-`recScore` lines first** within `NBAI_LLM_MAX_LINES` (unset default `24`; manual Re-read is unaffected and always priority 10). On a CPU-only VPS keep `NBAI_LLM_MAX_LINES` modest (e.g. 12–24) rather than 200 so Ollama doesn't saturate CPU for hours per page.
- **Clear failure messages:** `worker.py` keeps `ocr-service` HTTP error detail in `Job.error` and `Document.error` (`Recognition failed on X of Y page(s). <reason>`) so failed pages explain the actual reason; `deploy.sh` reads `NBAI_*_REPLICAS` from `.env` for `--scale` (never doubles `worker-fg` from a bash default).

### Public `/admin` lockdown, session expiry, and user-facing UX (2026-12-28)
- **`/admin` public lockdown (`ADMIN_LOCKDOWN` / `NBAI_ADMIN_LOCKDOWN=1` in `compose.vps.yaml`):**
  - Anonymous visitors and non-staff users visiting `/admin` or `/admin/*` get **HTTP 404** (`HttpResponseNotFound` — no Django admin login page is exposed publicly).
  - **How to open Django admin as owner/admin:** log in through the **main site login form** (`/`) using your staff/superuser account, then open `/admin` directly — `AdminLockdownMiddleware` sees your active staff session and lets you through to Django admin. Log out and `/admin` returns 404 again.
  - **Optional IP allowlist for extra protection:** set `NBAI_ADMIN_ALLOWED_IPS` in VPS `.env` to comma-separated client IPs (e.g. `NBAI_ADMIN_ALLOWED_IPS=203.0.113.10`), then `bash infra/deploy.sh`. Both conditions must pass (staff session AND allowed IP). Client IP extraction honors `NBAI_NUM_PROXIES` (`2` on VPS) so clients cannot spoof `X-Forwarded-For` by prepending fake IPs (tested).
- **How browser session expiry works (verified against `SessionStore`):**
  - Sessions are **stored in Postgres** (`django_session`, shared by both web replicas); browser holds only an opaque `sessionid` cookie (`Secure` on HTTPS, `HttpOnly`, `SameSite=Lax`).
  - **Default ("Keep me signed in" checked, `remember=True`):** idle timeout of **14 days** (`SESSION_COOKIE_AGE` / `NBAI_SESSION_COOKIE_AGE`); `SESSION_SAVE_EVERY_REQUEST=True` refreshes both cookie and DB `expire_date` on every request, so active users stay signed in and inactive sessions expire after 14 idle days.
  - **"Keep me signed in" unchecked (`remember=False` → `session.set_expiry(0)`):** cookie is a browser-session cookie (`Max-Age`/`Expires` omitted — cleared when the browser fully closes); server DB row carries a 14-day fallback `expire_date` (sliding on requests while open).
  - **Immediate invalidation:** Logout calls `logout(request)` which deletes/flushes the session row in Postgres; password change/reset invalidates existing sessions via Django's session auth-hash check; account deletion cascades sessions.
- **User-facing errors & debug cleanliness:** `frontend/src` contains zero `console.*` calls and zero `.message` references — all UI errors go through `api.friendlyErrorMessage()` / `friendlyMessage()` returning plain, generic sentences (never HTTP status codes, stack/worker strings, URLs, or `[ref: ...]` tags). Request IDs are still generated and stored on `ApiError.requestId` for logs/server debugging. Frontend accuracy/reference UI (`EvalPanel`) was removed from the frontend (backend `/eval/` API remains untouched).
- **Ignore falsely detected regions (`POST /api/pages/<id>/regions/<idx>/ignore/`):**
  - Stores `regions[idx]["ignored"] = true` in existing `regions` JSON (same pattern as `llmText`) — **no DB migration**, `raw_text` stays 100% immutable, and `0007` rollback whitelist is unaffected.
  - Removes that region's span from `edited_text` (deterministic span locator shared with region-add; handles repeated words and full-line newlines cleanly) so transcripts, Combined view, TXT/CSV/JSON exports and **Download PDF** exclude ignored regions. Even when **all** regions on a page are ignored, exports stay empty instead of falling back to `raw_text`.
  - Reversible from **Ignored regions → Restore** in the UI. Ignored regions are skipped by Re-read ALL, manual/auto AI re-reads and auto LLM fan-out. **Restore raw text** clears all ignored flags and restores full `raw_text`.

## 7. Local Docker trial reference (on Windows PC)

Used for pre-cutover verification. Config lives in gitignored `infra/.env.localtest` (`NBAI_COOKIE_SECURE=0` for plain HTTP on `localhost:18080`, small replica sizing). Run:
```powershell
docker compose -p nbaillocal -f infra/compose.vps.yaml --env-file infra/.env.localtest up -d --build
```
Stop (preserves local volumes): `docker compose -p nbaillocal -f infra/compose.vps.yaml --env-file infra/.env.localtest down` (never add `-v` unless intentionally wiping local DB).
Test suites (re-verified 2026-12-28): **127 backend tests** pass on SQLite (4 Postgres-RLS-only tests skipped on SQLite; run on PostgreSQL 16 + Redis 7 via `DATABASE_URL`/`REDIS_URL` env to execute all 127); `infra/tests` Python suites pass (**13 tests** = 10 S3/`botocore` + 3 load-test behavior); infra bash tests pass (**6 backup script scenarios** + **3 mock-Docker deploy scenarios**); **31 `ocr-service` tests** pass; `cd frontend && npm run build` passes.
