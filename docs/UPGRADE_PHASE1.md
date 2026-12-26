# Phase 1 upgrade runbook — Hostinger VPS (self-hosted CPU, Postgres)

Phase 1 decouples your web app from heavy OCR/LLM compute so users never freeze each other:
- **Web requests never run OCR or LLM inline** — they return `202` + `job_id` in milliseconds and poll a lightweight endpoint.
- **Postgres 16** replaces SQLite on the server (no single-writer lock errors, multiple gunicorn workers).
- **Separate worker pools**: `worker-fg` (`ocr,rec` lanes: page OCR + manual area/line/add-missed) and `worker-llm` (`llm` lane: manual priority 10 beats background auto priority 0). Background LLM auto jobs are individual per-region jobs, so a big page never monopolizes an LLM worker for 20 minutes.
- **Fair multi-user scheduling**: per-user round-robin (`LaneTurn`), work-conserving soft per-user caps, priority tiers. One user's 50-page PDF cannot block another user's 1-page upload.
- **Crash resilience**: `restart: unless-stopped` on all services, memory limits, lease heartbeats (crashed workers' jobs are reclaimed after 180s), bounded retries, automatic sweep for any stranded `queued`/`processing` pages.
- **Non-blocking UI**: user keeps editing/saving while re-reads, area OCR, and add-missed-line jobs run; no 5-minute polling give-up; batch re-read uses 1 enqueue + 1 batched poll per tick.

## Reality check on CPU-only throughput

- **Interactive app usage** (upload, view, edit, save, spelling, clicking buttons) scales to **100+ concurrent users** on a modest VPS because web requests are milliseconds.
- **OCR compute** runs in parallel up to your worker capacity (defaults: 2 OCR service replicas, 2 foreground worker replicas × concurrency 2). More parallel OCR than your CPU cores can compute means jobs queue **fairly** while everyone keeps working freely.
- **CPU LLM re-reads** take ~15–40s per line. Manual LLM re-reads run in dedicated workers and beat background auto jobs, but >2–4 simultaneous CPU LLM calls per Ollama instance still take proportional time on CPU.

## Pick `.env` sizing for YOUR VPS first

Run on VPS: `nproc; free -h` to see vCPUs and RAM.

| VPS size | `.env` settings to append (in addition to `POSTGRES_PASSWORD`) |
|---|---|
| **4 vCPU / 8 GB** (LLM tight on CPU) | `NBAI_OCR_REPLICAS=1`, `NBAI_ORT_THREADS=2`, `NBAI_FG_REPLICAS=1`, `NBAI_FG_WORKER_CONCURRENCY=1`, `NBAI_LLM_WORKER_CONCURRENCY=1`, `NBAI_OLLAMA_NUM_PARALLEL=1`, `NBAI_WEB_WORKERS=2` |
| **8 vCPU / 16 GB** | Defaults work (`NBAI_OCR_REPLICAS=2`, `NBAI_ORT_THREADS=4`, `NBAI_FG_REPLICAS=2`, `NBAI_FG_WORKER_CONCURRENCY=2`, `NBAI_LLM_WORKER_CONCURRENCY=1` or `2`, `NBAI_OLLAMA_NUM_PARALLEL=1` or `2`). Set `NBAI_LLM_WORKER_CONCURRENCY=1`, `NBAI_OLLAMA_NUM_PARALLEL=1` if LLM runs on CPU and RAM is tight. |
| **8–16 vCPU / 32 GB** | Defaults are good; optionally `NBAI_FG_REPLICAS=4`, `NBAI_OCR_REPLICAS=3`, `NBAI_ORT_THREADS=3` for more parallel page OCR. |

> Note the env var name for OCR container memory limit is **`OCR_MEM_LIMIT`** (default `2g`). Keep total ORT threads (`NBAI_OCR_REPLICAS × NBAI_ORT_THREADS`) close to physical vCPUs so CPU inference does not oversubscribe itself.

---

## Cutover steps (ordered — do not skip step 3 or 4)

### Step 1 — Pre-upgrade safety snapshot on VPS
```bash
cd /opt/nbai
mkdir -p /var/backups/nbai-pre-phase1
cp -a .env /var/backups/nbai-pre-phase1/.env
# Consistent SQLite backup BEFORE touching anything (old backend container name is infra-backend-1):
docker exec infra-backend-1 python -c "import sqlite3; s=sqlite3.connect('/data/db.sqlite3'); d=sqlite3.connect('/tmp/pre_p1.db'); s.backup(d); d.close(); s.close()" || true
docker cp infra-backend-1:/tmp/pre_p1.db /var/backups/nbai-pre-phase1/db.sqlite3 2>/dev/null || true
ls -lh /var/backups/nbai-pre-phase1/
```
Confirm `db.sqlite3` exists and is non-empty in `/var/backups/nbai-pre-phase1/` before continuing.

### Step 2 — Pull Phase 1 code on VPS
```bash
cd /opt/nbai
git fetch --all --tags
git checkout main
git pull
git log --oneline -3    # should show Phase 1 commits on top of 3587fb64
```
Rollback tag `pre-phase1-stable` (`3587fb64`) is already on GitHub (`git fetch --tags` pulls it to VPS).

### Step 3 — Add Postgres password and sizing to `.env`
`POSTGRES_PASSWORD` is REQUIRED (compose refuses to start without it). Use hex so it is URL-safe:
```bash
cd /opt/nbai
grep -q '^POSTGRES_PASSWORD=' .env || echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" >> .env
```
Now append your sizing values from the table above (if `.env` already defines `NBAI_ORT_THREADS` or `DATABASE_URL`, leave them or update intentionally — Postgres URL is set explicitly by `compose.vps.yaml` for all new services, so all workers and web share Postgres automatically). Verify:
```bash
grep -E 'POSTGRES_|NBAI_OCR_REPLICAS|NBAI_ORT_THREADS|NBAI_DATA_BIND' .env
```
Important: keep `NBAI_DATA_BIND=/var/www/handwriting/data` (or whatever `/data` bind you already use) unchanged so all media files stay where they are.

### Step 4 — Run automatic SQLite → Postgres migration with count verification
```bash
cd /opt/nbai
bash infra/migrate_sqlite_to_postgres.sh
```
What it does:
1. Stops old `backend` briefly (prevents any SQLite writes mid-export).
2. Starts Postgres, runs `migrate` (creates `Job` + `LaneTurn` tables + all base tables).
3. Exports SQLite rows and loads them into Postgres (idempotent `loaddata`).
4. **Prints and compares User / Document / Page counts in SQLite vs Postgres.** If they differ, it **exits non-zero and prints `MIGRATION COUNT MISMATCH`** — do not proceed to step 5 until fixed (re-running the script is safe/idempotent; or rollback).
5. Enqueues jobs for any pages that were queued/mid-OCR at cutover.

### Step 5 — Start full Phase 1 stack (right after step 4)
If your `.env` has `COMPOSE_PROFILES=llm` (or you run compose's `ollama` service with profile):
```bash
cd /opt/nbai
docker compose -f infra/compose.vps.yaml --env-file .env --profile llm up -d --build
```
If you don't use compose's `ollama` (LLM external to this compose):
```bash
docker compose -f infra/compose.vps.yaml --env-file .env up -d --build
```
Verify:
```bash
docker compose -f infra/compose.vps.yaml --env-file .env ps
docker compose -f infra/compose.vps.yaml --env-file .env logs worker-fg --tail 20
```
You should see `infra-db-1` healthy, `infra-backend-1` running (gunicorn 3 workers × 4 threads), `infra-worker-fg-*` running and logging `runworker started lanes=['ocr', 'rec']`, and `infra-worker-llm-*` running. Old orphaned containers should be gone (`up -d` replaces services in the same compose project `infra`).

### Step 6 — Nginx timeout (only inside `handwriting` server block — do NOT touch coworker blocks)
Because web requests are now fast, default `60s` is enough for most calls, but raise to `120s` for big PDF uploads:
```bash
grep -n 'proxy_read_timeout\|client_max_body_size' /etc/nginx/sites-available/handwriting || true
```
If `proxy_read_timeout` is absent or `< 120s`, add `proxy_read_timeout 120s;` inside the `location` block that proxies `/api` in `/etc/nginx/sites-available/handwriting`, then:
```bash
nginx -t && systemctl reload nginx
```

### Step 7 — Upload the new frontend from Windows PowerShell
```powershell
cd D:\Projects1\handwritting_AI-1
git pull origin main
cd frontend
npm ci
npm run build
scp -r dist/* root@189.31.45.199:/var/www/handwriting/dist/
```
Then `Ctrl+Shift+R` in browser.

### Step 8 — Smoke test multi-user behavior
1. Open a page and click **Re-read with AI** on a region — notice the button immediately switches to background mode and **you can keep typing in the transcript immediately**.
2. Click Re-read on two other regions — they run in parallel jobs and attach to their own regions when done.
3. Upload a file as a second user (second browser / incognito) while user 1 has jobs running — user 2's page loads, edits, and saves instantly; their jobs are scheduled fairly alongside user 1's.

---

## Rollback

Rollback tag: **`pre-phase1-stable`** (also `phase1-v1` tag for first Phase 1 release).
Full details and commands: **`docs/ROLLBACK.md`**.

Fastest rollback to pre-Phase-1 stable on VPS:
```bash
cd /opt/nbai
bash infra/rollback.sh pre-phase1-stable --yes
```
Then upload the matching `pre-phase1-stable` frontend `dist/` (exact PowerShell snippet in `docs/ROLLBACK.md`).
