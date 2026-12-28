# Production Handover — Start Here If You Are Taking Over

> **Who this is for:** the next owner, developer, or DevOps/AI agent taking over the **live Handwriting AI web app** after the current maintainer steps away.
> Read this file first, then keep [`docs/OPERATIONS.md`](OPERATIONS.md) (command runbook) and [`AGENTS.md`](../AGENTS.md) (rules for AI agents) bookmarked.

---

## 1. What is live right now (verified 2026-12-28)

| Item | Value |
|---|---|
| Live public site | `https://handwriting.maxdigitaltechnologies.com` (single-origin app: React UI + `/api/...` on same domain) |
| VPS public IP | `189.31.45.199` (Hostinger Ubuntu 24.04, **4 vCPU, 16 GB RAM**, **0 swap**, ~160 GB free disk at setup) |
| GitHub repository | `https://github.com/Debjoy26/Revised_Handwriting_AI` (`main` branch) |
| VPS checkout | `/opt/nbai` (`deploy.sh` leaves it on branch `deploy-work` tracking `origin/main` — normal; `main` also tracks `origin/main`) |
| VPS `.env` (secrets + config) | `/opt/nbai/.env` (`chmod 600`, **gitignored — never commit**) |
| Compose stack | `docker compose -f infra/compose.vps.yaml --env-file .env ...` (Compose project `infra`, project directory `/opt/nbai/infra`) |
| Primary database | **PostgreSQL 16** (`infra-db-1`, persistent volume `infra_pgdata`, loopback-only host port `127.0.0.1:5433`, database `nbai`, user `nbai`) with **Row-Level Security (RLS)** enabled on user tables |
| Web servers | **2 stateless gunicorn `backend` replicas** behind Docker nginx **`lb`** (`infra-lb-1`) listening on `127.0.0.1:8055` (`NBAI_BACKEND_PUBLISH`) |
| Public edge on host | Host **`nginx`** (`/etc/nginx/sites-available/handwriting`, symlinked in `sites-enabled/`) serves React `dist` from `/var/www/handwriting/dist` and proxies `~ ^/(api\|admin\|static\|media)/` to `http://127.0.0.1:8055` |
| Workers | **1 `worker-fg` container** (`lanes=ocr,rec`, concurrency `2`) and **1 `worker-llm` container** (`lane=llm`, concurrency `1`). Web requests never run OCR or LLM inline. |
| OCR inference | **1 `ocr-service` container** (`infra-ocr-service-1`, FastAPI + ONNX Runtime CPU, model `PP-OCRv6_medium` in `/opt/nbai/models/medium`, `NBAI_ORT_THREADS=2`, `OCR_MEM_LIMIT=3g`, detector tensor budget `~3.5 MP`) |
| Background AI read (LLM) | **Ollama** (`infra-ollama-1`, loopback `127.0.0.1:11434`, `NBAI_LLM_URL=http://ollama:11434`, model `qwen2.5vl:3b`, `OLLAMA_MEM_LIMIT=7g`, `OLLAMA_CONTEXT_LENGTH=4096`, `OLLAMA_KEEP_ALIVE=30m`). **Automatic AI read is ON** (`NBAI_AUTO_LLM_PASS=1` default) and fills region `llmText` suggestions in the background. |
| Redis | `infra-redis-1` (`redis:7-alpine`, `maxmemory` 256MB `allkeys-lru`) — shared cache, rate limits, circuit breakers, p95 samples. |
| Cache/files on disk | Shared data bind mount `/var/www/handwriting/data` → `/data` (`media/` = uploaded files; uploads are read via authenticated API views, not public unauthenticated file links). Legacy pre-cutover SQLite snapshot still on disk at `/var/www/handwriting/data/db.sqlite3` (untouched, not used). |
| Scheduled backups | Root cron runs **both** `*/5` `backup.sh` and every-minute `backup_if_dirty.sh` (activity-triggered) → `/var/backups/nbai/`; pre-deploy backups in `/var/backups/nbai/deploy-backups/`. **Stored on the VPS itself** unless off-VPS S3 push is configured (see §8). |

### Do not touch on this VPS
- **`lgpsm-cms-api-1`** and **`eventqrapp-agent`** containers and **any coworker nginx server blocks** (`agent.…` subdomain). They belong to someone else on the same box.
- Parent domain DNS (`maxdigitaltechnologies.com`) is shared with a coworker — **do not move nameservers to Cloudflare** without coordinating.

### Important Git tags (rollback anchors — never move or delete)
| Tag | Commit | Meaning |
|---|---|---|
| `pre-phase1-stable` | `3587fb64` | Last SQLite single-process build before Phase 1 (full rollback anchor) |
| `phase1-v1` | `c05ccd30` | Early Phase 1 job queue |
| `phase2-hardening` | `0848e6d8` | 28-point production hardening |
| `phase2-rls-pdf` | `7bfaaf44` | Postgres RLS + PDF export |
| `phase2-local-verified` | `a0316d60` | Local full-Docker verified |
| `phase2-cutover-ready` | `00c42320` | Loopback `ALLOWED_HOSTS` + cutover script fix |

---

## 2. Repository map — which folders are live vs legacy (avoid confusion!)

This repository grew from an older desktop project. Only specific folders belong to the **live web app**:

| Folder / file | Used by live web app? | Notes |
|---|---|---|
| `backend/` | **YES — live** | Django 5 + DRF web API, job queue (`documents/jobs.py`, `worker.py`), Postgres RLS (`config/rls.py`), RBAC (`accounts/permissions.py`), PDF export (`pdf_export.py`). |
| `frontend/` | **YES — live** | React 19/18 + TypeScript + Vite SPA (uses **hash routes** like `#/account`, `#/reset` — no SPA rewrite needed). Built to `frontend/dist/` and uploaded to VPS. |
| `ocr-service/` | **YES — live** | Python FastAPI + ONNX Runtime (`PP-OCRv6_medium` det/rec, beam decode, Ollama `llm` client for re-read). Built from `/opt/nbai/ocr-service`. |
| `infra/` | **YES — live (`infra/` root only)** | `compose.vps.yaml`, `deploy.sh`, `backup.sh`, `backup_if_dirty.sh`, `rollback.sh`, `offsite_s3_push.py`, `load_test.py`, `nginx/lb.conf`. |
| `models/` | **YES — runtime files** | ONNX weights on VPS at `/opt/nbai/models` (mounted read-only to `/models` — never baked into images). Checksums in `checksums.sha256`. |
| `src/`, `build.gradle*`, `gradlew*` | **NO — legacy desktop** | Original **Java 21 / JavaFX desktop app** (`README.md` below its banner describes it). Do not run `gradlew` or touch Java code for web work. |
| `ocr-api/`, `deploy/` | **NO — legacy mobile prototype** | Earlier **JWT + Caddy** mobile API stack (`deploy/RUNBOOK.md`, `deploy/caddy/`). **Never deploy from `deploy/` or its compose files** — production uses `infra/compose.vps.yaml`. |
| `infra/Caddyfile` | **NO — unused legacy** | Production edge is **host nginx**, not Caddy. |
| `docs/UPGRADE_PHASE1.md`, `infra/migrate_sqlite_to_postgres.sh` | **Historical one-time only** | Cutover **already ran on 2026-12-27**. **Never run `migrate_sqlite_to_postgres.sh` again** on production. |

---

## 3. Accounts and ownership access the new owner must obtain

When taking over, make sure the new owner personally controls every one of these accounts (do not rely on the previous person's personal login):

1. **GitHub** — admin rights on `Debjoy26/Revised_Handwriting_AI` (transfer repo ownership or add owner org/collaborator, and confirm CI/tokens are not tied to ex-maintainer's machine).
2. **Hostinger hPanel** — access to the VPS product (`srv2252789` / `189.31.45.199`):
   - Root SSH password / SSH key (or reset root password in hPanel if needed). SSH is `ssh root@189.31.45.199` (port 22 default).
   - Ability to open VPS web console in hPanel if SSH ever breaks.
   - **Snapshots & Backups** page — confirm Hostinger's **free weekly automatic off-server backup** is enabled.
3. **Domain DNS (`maxdigitaltechnologies.com` zone)** — whoever manages DNS for `handwriting.maxdigitaltechnologies.com` (`A` record → `189.31.45.199`). DNS is shared with coworker — coordinate.
4. **Resend account** (transactional email provider used for verification & password reset emails) — access to the Resend dashboard so API keys can be rotated and domain sending status checked. `maxdigitaltechnologies.com` was verified for sending (SPF/DKIM in domain DNS); if DNS or Resend domain changes, re-verify or change `DEFAULT_FROM_EMAIL`.
5. **Server `.env` values** — `/opt/nbai/.env` on VPS. **Back up `/opt/nbai/.env` into a secure password manager** (it is not in Git; `/var/backups/nbai/mirror/env` also keeps a `chmod 600` local copy).

### Secret environment variables (never print in tickets or commit)
- `DJANGO_SECRET_KEY` — Django signing key. Changing it logs out every user and invalidates password-reset links.
- `POSTGRES_PASSWORD` — Postgres superuser password. **Do not change in `.env` alone** (Postgres volume already initialized with it). To rotate, run `ALTER USER nbai WITH PASSWORD '...'` in `psql` first, then update `.env` and redeploy.
- `EMAIL_HOST_PASSWORD` — Resend API key for SMTP. **Security note:** an earlier Resend API key was pasted into a chat during setup (noted 2026-12-16). **Rotate that key in Resend and update `EMAIL_HOST_PASSWORD` in `/opt/nbai/.env` before final sign-off.**

---

## 4. Non-negotiable architecture & coding rules

1. **Additive-only DB migrations.** Never drop/rename columns in a deploy migration (migrations `0008` `Job`/`LaneTurn`, `0009` `source_pdf`/`not_before`/`IdempotencyRecord`, `0010_postgres_rls` are all expand-only). `makemigrations --check` must report `No changes detected` when no model fields changed.
2. **Protect volumes and rollback tags.** Never `docker compose down -v`, never delete `infra_pgdata` or `/var/www/handwriting/data`, never force-move `pre-phase1-stable` or `phase1-v1` tags. Take `bash infra/backup.sh` before manual DB surgery.
3. **Raw OCR is immutable.** `Page.raw_text` and detected `regions` text/polygons are the model's raw output — never overwrite them with user edits or LLM text.
   - User transcript lives in **`Page.edited_text`**.
   - AI suggestions go in `regions[idx]["llmText"]` (never `text`).
   - Ignored false regions go in **`regions[idx]["ignored"] = true`** (metadata in existing JSON — deliberately avoids a schema column so rollback whitelist `0007` stays valid).
4. **Postgres RLS discipline (`config/rls.py`):**
   - Authenticated non-account `/api/` requests run as DB role `nbai_web` (`NOBYPASSRLS`) with `app.current_user_id` set in a transaction. Tables enforced: `documents_document`, `documents_page`, `documents_job`, `documents_idempotencyrecord`, `spelling_personalword`, `accounts_profile`.
   - `ACCOUNT_PATH_PREFIXES` (`/api/login`, `/api/logout`, `/api/signup`, `/api/password`, `/api/verify-email`, `/api/csrf`, `/api/me`) run outside role switch because they touch `auth_user`.
   - Any **new `/api/` endpoint touching `auth_user`** must be added to `ACCOUNT_PATH_PREFIXES` (and tested on **Postgres**, not just SQLite — `force_login` tests on SQLite won't catch `auth_user` permission errors!). Workers and `/admin` run outside RLS.
   - Never call Django's `close_old_connections()` inside a transaction — use `jobs.safe_close_connections()` (guards `in_atomic_block`). Postgres options use `connect_timeout` (never SQLite's `timeout`).
   - Do not access lazy `doc.owner` relation inside workers under user context — use `owner_id` / `document_id` FK columns.
5. **`deploy.sh` invariants:**
   - Never remove `--no-deps` from `up` on `lb` (`lb` has `depends_on: backend` — without `--no-deps` it recreates both web replicas at once and causes a 502 blip).
   - Keep `env_or_dotenv` reading `NBAI_*_REPLICAS` from `.env` for `--scale` (bash doesn't auto-read `.env` — bare `${VAR:-default}` previously doubled `worker-fg` to 2 containers!).
   - Automatic rollback must stay `--no-build` (image retag from `images.tsv`) so rollback takes seconds; leave `NBAI_AUTO_RESTORE_DB` default `0` so code rollback never wipes rows users saved during deploy.
6. **Frontend user-facing error & debug policy (user-mandated):**
   - Users see **generic, friendly messages** — never HTTP status codes, `RuntimeError`/`Exception` strings, raw URLs, stack traces, or `[ref: ...]` tags.
   - Always show UI errors via **`api.friendlyErrorMessage(err, 'Friendly fallback sentence.')`** (never render `e.message` directly). Trace IDs still exist in server logs and on `ApiError.requestId`.
   - Keep **zero `console.*` calls** in `frontend/src` (enforced by convention).
   - Accuracy/reference scoring (`EvalPanel`) was intentionally removed from frontend — keep it off user UI.
7. **Detector tensor budget (OOM protection — learned from production incident):**
   - Do **not** raise `NBAI_DET_MAX_PIXELS` (`3_500_000`) or `NBAI_DET_MAX_SIDE` (`2752`) casually: an uncapped `2240×4000` (**9 MP**) input caused `det.run` to allocate >2 GB and OOM-kill `ocr-service` (`exit 137`), breaking uploads on one tall photo while smaller/cropped photos passed. Cap is sized so min side stays ~1280+ for stroke detail while total pixels stay bounded.

---

## 5. Environment variable reference (VPS `/opt/nbai/.env`)

| Group | Keys (non-secret examples) | What it does / recommended values on this 4-vCPU / 16 GB box |
|---|---|---|
| Django / URLs | `DJANGO_SECRET_KEY` (secret), `API_DOMAIN=handwriting.maxdigitaltechnologies.com`, `FRONTEND_URL=https://handwriting.maxdigitaltechnologies.com`, `NBAI_BACKEND_PUBLISH=127.0.0.1:8055` | `compose.vps.yaml` builds `ALLOWED_HOSTS` from `${API_DOMAIN},127.0.0.1,localhost` (loopback needed for container/lb healthchecks) and CSRF/CORS origins from `FRONTEND_URL`. Do not change `NBAI_BACKEND_PUBLISH` — host nginx proxies to `127.0.0.1:8055` (`lb`). |
| Security / cookies / sessions | `NBAI_COOKIE_SECURE` (**leave unset** on VPS → `Secure=True` in prod), `NBAI_COOKIE_SAMESITE=Lax` (default), `NBAI_SESSION_COOKIE_AGE` (default `1209600` = 14 days), `NBAI_NUM_PROXIES=2` (set in compose) | Secure/HttpOnly cookies. Never set `NBAI_COOKIE_SECURE=0` on production HTTPS. |
| `/admin` lockdown | `NBAI_ADMIN_LOCKDOWN=1` (set in compose default), `NBAI_ADMIN_ALLOWED_IPS` (optional, blank default) | Non-staff/anonymous get **404** on `/admin`. Staff logs in via main site `/` then opens `/admin`. Optional IP list further restricts `/admin` to specific client IPs. |
| Database / RLS / Redis | `POSTGRES_USER=nbai` (default), `POSTGRES_PASSWORD` (secret), `POSTGRES_DB=nbai` (default), `NBAI_DATA_BIND=/var/www/handwriting/data`, `NBAI_MEDIA_ROOT=/data/media`, `NBAI_RLS_ENABLED=1` (compose default), `REDIS_URL=redis://redis:6379/0` (compose default) | `DATABASE_URL` is built by `compose.vps.yaml` `x-app-env` from `POSTGRES_*` pointing to `db:5432` (do not set a conflicting `sqlite` `DATABASE_URL` in `.env`). |
| Replicas / worker sizing | `NBAI_WEB_REPLICAS=2`, `NBAI_WEB_WORKERS=1`, `NBAI_WEB_THREADS=4`, `NBAI_FG_REPLICAS=1`, `NBAI_FG_WORKER_CONCURRENCY=2`, `NBAI_LLM_REPLICAS=1`, `NBAI_LLM_WORKER_CONCURRENCY=1`, `NBAI_OCR_REPLICAS=1`, `NBAI_ORT_THREADS=2` | Keep `worker-fg=1` and `NBAI_ORT_THREADS=2` on this 4-core box (`worker-fg` × `concurrency` × `ORT_THREADS` should not oversubscribe CPU with Ollama). Scaling beyond single-VPS machines needs S3/shared media. |
| Job retries & leases | `NBAI_JOB_MAX_ATTEMPTS` (compose default `4` on workers), `NBAI_JOB_RETRY_BASE_S` (compose default `5` → backoff 5s/10s/20s) | Retries requeue with exponential `not_before` backoff so `ocr-service` restarts don't permanently fail pages. `NBAI_JOB_LEASE_SECONDS` default 180 (heartbeats keep long jobs leased). |
| OCR RAM limits & det budget | `OCR_MEM_LIMIT=3g` (**in `.env`**), `NBAI_DET_MAX_SIDE=2752` (default), `NBAI_DET_MAX_PIXELS=3500000` (default), `NBAI_REC_MAX_RATIO=40` (default) | `OCR_MEM_LIMIT` in `.env` overrides compose default — keep `.env` in sync with compose. `NBAI_HTR` stays empty (TrOCR off). |
| Ollama & AI read | `NBAI_LLM_URL=http://ollama:11434` (in `.env`), `NBAI_LLM_MODEL=qwen2.5vl:3b` (in `.env`), `OLLAMA_MEM_LIMIT=7g` (**in `.env`**), `NBAI_OLLAMA_CTX=4096` (maps to `OLLAMA_CONTEXT_LENGTH`), `NBAI_OLLAMA_NUM_PARALLEL=1`, `NBAI_LLM_TIMEOUT_S=120`, `NBAI_AUTO_LLM_PASS` (`1` default = auto read ON), `NBAI_LLM_MAX_LINES` (currently `200` in `.env` — auto queues up to this many regions per page, **low-confidence first**) | Only `worker-llm` calls Ollama; `region_reread` failures **never** mark page OCR failed. Lowering `NBAI_LLM_MAX_LINES` to `16`–`24` limits background AI per page to uncertain lines and reduces CPU load while manual Re-read stays uncapped. `NBAI_OLLAMA_CTX` keeps KV cache bounded (prevents 5g-era `llama-server` OOM). |
| Email (Resend SMTP) | `DJANGO_EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`, `EMAIL_HOST=smtp.resend.com`, `EMAIL_PORT=587` (**port 587 STARTTLS — port 2525 is blocked on this VPS**), `EMAIL_USE_TLS=1`, `EMAIL_HOST_USER=resend`, `EMAIL_HOST_PASSWORD` (Resend API key, secret), `DEFAULT_FROM_EMAIL=Handwriting AI <noreply@maxdigitaltechnologies.com>` | **Signup creates `is_active=False` and emails a verification link.** Password reset also emails a link. If `DJANGO_EMAIL_BACKEND` is unset/console, emails print to container logs instead of inboxes! Verify live config with the command below. `NBAI_EMAIL_TIMEOUT` default 10s prevents infinite SMTP hangs. |

**Check live email backend on VPS (no secrets printed):**
```bash
cd /opt/nbai
docker compose -f infra/compose.vps.yaml --env-file .env exec -T backend python -c \
  "from django.conf import settings; print('backend=', settings.EMAIL_BACKEND, 'host=', settings.EMAIL_HOST, 'port=', settings.EMAIL_PORT, 'from=', settings.DEFAULT_FROM_EMAIL)"
```
If `EMAIL_BACKEND` is `console`, retrieve a user's verification/reset link from logs temporarily with `docker compose -f infra/compose.vps.yaml --env-file .env logs backend --since 15m | grep -E 'http|verify|reset'` (links only work when `FRONTEND_URL` is the public HTTPS domain — hash routes `#/verify`, `#/reset`).

---

## 6. Everyday operations — exact procedures

All compose commands on VPS run from `/opt/nbai` using `docker compose -f infra/compose.vps.yaml --env-file .env` (alias `$DC` in `docs/OPERATIONS.md`).

### 6.1 Deploy backend / workers / OCR (`infra/deploy.sh`)
```bash
cd /opt/nbai
bash infra/deploy.sh                 # deploys latest origin/main
# or deploy a specific tag/commit:
bash infra/deploy.sh <git-sha-or-tag>
```
What it does automatically: **pre-deploy Postgres backup + pins old image IDs** → builds new images **while old web serves** → runs additive migrations → rolls workers with `SIGTERM` drain (`stop_grace_period: 120s`) → **rolls `backend` replicas one at a time** (each health-checked before next old replica stops; `lb` `up` uses `--no-deps`) → full health gate (`/api/csrf/`, DB check, workers, `lb` HTTP). On failure it **auto-rolls back in seconds** by re-tagging pinned old image IDs and `up -d --no-build` (**DB left intact** so user saves aren't wiped).
- Repo ends on branch `deploy-work` — normal. To switch back to `main` later: `git checkout main` (both track `origin/main`).

### 6.2 Deploy frontend (`dist/`)
Frontend is static files served directly by **host nginx** from `/var/www/handwriting/dist` — not rebuilt by `deploy.sh`.
On **Windows PowerShell** in `frontend/`:
1. Keep `VITE_API_BASE` **unset** (empty → same-origin `/api/...`; `frontend/vite.config.ts` proxies `/api` to `127.0.0.1:8000` in local dev only).
2. Optional: on VPS first run `cp -a /var/www/handwriting/dist /var/www/handwriting/dist-bak-$(date +%Y%m%d-%H%M%S)` for instant static rollback.
3. Build & upload (assets first, then `dist/*` so `index.html` last points to uploaded files):
```powershell
cd D:\path\to\Revised_Handwriting_AI\frontend   # (current maintainer PC path: D:\Projects1\handwritting_AI-1\frontend)
npm ci
npm run build        # runs tsc --noEmit && vite build — must pass
scp -r dist/assets/* root@189.31.45.199:/var/www/handwriting/dist/assets/
scp -r dist/* root@189.31.45.199:/var/www/handwriting/dist/
```
4. Hard-refresh browser with `Ctrl+Shift+R` (old hashed JS files remain on server so open tabs don't break).

### 6.3 Apply `.env`-only changes
- Changing **backend/worker env** (e.g. `NBAI_LLM_MAX_LINES`, `NBAI_SESSION_COOKIE_AGE`, `NBAI_ADMIN_ALLOWED_IPS`): run `bash infra/deploy.sh` (rolls replicas safely), or for pure env-only quick apply `docker compose -f infra/compose.vps.yaml --env-file .env up -d --no-deps backend` **only if `NBAI_WEB_REPLICAS` matches running count** (prefer `deploy.sh`).
- Changing **Ollama container settings** (`OLLAMA_MEM_LIMIT`, `NBAI_OLLAMA_CTX`, `NBAI_OLLAMA_NUM_PARALLEL`) — `deploy.sh` does **not** recreate `ollama`, so also run:
  ```bash
  docker compose -f infra/compose.vps.yaml --env-file .env --profile llm up -d --no-deps ollama
  ```

### 6.4 Host nginx & HTTPS (on VPS, requires `sudo`/`root`)
- App server block: `/etc/nginx/sites-available/handwriting` (symlinked in `/etc/nginx/sites-enabled/`). Certbot rewrote SSL lines — edit carefully, then run **`nginx -t` before `systemctl reload nginx`**.
- Extra app security/rate-limit includes: `/etc/nginx/nbai-security.conf` (included inside the 443 server) and `/etc/nginx/conf.d/nbai-ratelimit.conf` (`limit_req_zone`). HSTS intentionally has no `includeSubDomains` (shared parent domain with coworker).
- TLS certificate is **Let's Encrypt via `certbot --nginx`** (auto-renewal timer installed). Check anytime:
  ```bash
  certbot certificates
  systemctl list-timers | grep certbot
  ```
- If you ever re-clone `/opt/nbai` from scratch, these are **outside the repo** and must not be deleted or overwritten: `/opt/nbai/.env`, `/var/www/handwriting/data`, `/var/www/handwriting/dist`, `/opt/nbai/models`, and host nginx/certbot configs. Never lose `POSTGRES_PASSWORD` — Postgres `infra_pgdata` volume already uses it.

---

## 7. Account, admin, and RBAC operations

### Roles & RBAC
- Roles derive **only** from server `User.is_staff` / `User.is_superuser` (`accounts/permissions.py`): `user` → `"user"`, `is_staff` → `"admin"`, `is_superuser` → `"superadmin"`.
- Normal users can **never** escalate via API: `PATCH /api/me/` returns **400** for any privilege key; signup ignores privilege keys. `/api/ops/metrics/` and `/admin` require staff/superuser.
- Users only see their own documents/pages/jobs (ORM `owner=request.user` filters **plus** Postgres RLS owner policies). Cross-user GET returns **404** (not 403, doesn't leak existence).

### `/admin` access (locked down on VPS)
- Visiting `/admin` while **logged out or non-staff** returns **HTTP 404**.
- **To use Django admin:** log in on `https://handwriting.maxdigitaltechnologies.com/` with your staff/superuser credentials → then visit `/admin` in the same browser. It opens directly with your session.
- Optional IP lock: set `NBAI_ADMIN_ALLOWED_IPS=your.ip.here` in `.env` and run `bash infra/deploy.sh`.

### Forgotten password / locked-out admin recovery (run on VPS — hidden prompt, never in bash history)
1. List usernames/roles to find exact username (login requires **username**, not email unless username is email):
   ```bash
   cd /opt/nbai
   docker compose -f infra/compose.vps.yaml --env-file .env exec -T backend python manage.py shell -c "
from django.contrib.auth.models import User
for u in User.objects.order_by('id'):
    print(u.id, u.username, u.email, 'staff=' + str(u.is_staff), 'super=' + str(u.is_superuser), 'active=' + str(u.is_active))
"
   ```
2. Reset password interactively (hashed with **Argon2id**, password strength validators apply — use a passphrase like 4 words + numbers):
   ```bash
   docker compose -f infra/compose.vps.yaml --env-file .env exec backend python manage.py changepassword EXACT_USERNAME
   ```
3. If `active=False` (unverified email blocks login with 403), activate:
   ```bash
   docker compose -f infra/compose.vps.yaml --env-file .env exec -T backend python manage.py shell -c "
from django.contrib.auth.models import User
u = User.objects.get(username='EXACT_USERNAME'); u.is_active = True; u.save(); print('activated', u.username)
"
   ```
4. Normal user self-service password reset in UI: **Forgot password?** on login screen → email link → `#/reset` form. Login rate limit is **10/min** — if login returns 429, wait 60s.

### Session expiry & cookies (exact)
- Postgres-backed sessions (`django_session`); cookie `sessionid` `HttpOnly`, `Secure` (prod HTTPS), `SameSite=Lax`.
- Default `remember=True`: **14-day idle timeout** (`SESSION_COOKIE_AGE`), rolling on every request (`SESSION_SAVE_EVERY_REQUEST=True`).
- `remember=False` (`Keep me signed in` unchecked): browser session cookie (cleared when browser fully closes) + 14-day DB fallback expiry.
- Logout deletes DB session; password reset/change invalidates old sessions via auth hash. Set `NBAI_SESSION_COOKIE_AGE` (seconds) in `.env` to shorten idle timeout.

---

## 8. Backups, disaster recovery, and honest gaps

### Currently active backups
- **Root cron (2 lines)** (verify with `crontab -l`):
  - `*/5 * * * * /opt/nbai/infra/backup.sh >> /var/log/nbai-backup.log 2>&1` (5-min baseline)
  - `* * * * * /opt/nbai/infra/backup_if_dirty.sh >> /var/log/nbai-backup.log 2>&1` (runs `backup.sh` within ~1 min after user content changes via `/data/.nbai-backup-dirty` marker; skips when nothing changed)
- `backup.sh` writes (atomic `.tmp`→`mv`, `flock` overlap lock):
  - `/var/backups/nbai/mirror/pg.dump` (`pg_dump -Fc` binary custom format), `postgres.sql.gz` (plain gz), `media/` (`rsync` mirror **without `--delete`**), `env` (`chmod 600` — local only), `last_dump_started` stamp.
  - `/var/backups/nbai/db/pg-*.dump` (last **48** timestamped dumps kept).
- **Pre-deploy backups:** `/var/backups/nbai/deploy-backups/<timestamp>/` on every `deploy.sh` run.
- **Hostinger off-server backups:** weekly VPS backups stored by Hostinger separately from the VPS (free) — check/confirm in **hPanel → VPS → Snapshots & Backups**. Restoring one is a **whole-VPS overwrite (~30 min)** from hPanel and **cannot be downloaded**.

### HONEST REMAINING GAP — off-VPS database backups
- `backup.sh` backups sit **on the VPS's own disk**. If the **entire VPS / Hostinger account** is lost, those local dumps are lost with it (only Hostinger's weekly off-server full-VM backup remains).
- Off-VPS S3 push is **already coded and tested** (`infra/offsite_s3_push.py` — pure Python stdlib, SigV4 verified against AWS `botocore`, supports AWS S3 / Cloudflare R2 / Backblaze B2). It is **disabled until you set a bucket + keys in `.env`** (`NBAI_BACKUP_S3_BUCKET`, `AWS_DEFAULT_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, optional `NBAI_BACKUP_S3_ENDPOINT` for R2/B2, `NBAI_BACKUP_S3_PREFIX`). Full `.env` examples for R2 and S3 are in `docs/OPERATIONS.md` §2.
- Once configured in `.env`, **every** `backup.sh` run pushes `pg.dump` + `postgres.sql.gz` and incremental media to S3 automatically (never deletes remote objects, never uploads `.env`). A local PC copy was declined by the owner because the PC had no free disk space.

### Full rollback to pre-Phase-1 (`pre-phase1-stable` SQLite)
See `docs/ROLLBACK.md`. Short version:
- `bash infra/rollback.sh pre-phase1-stable --yes` backs up Postgres first, writes a **new timestamped SQLite DB** (`/data/rollback-*.sqlite3` — never overwrites old `db.sqlite3`), exports rows with `export_rollback_data` (excludes Phase-1-only tables and `source_pdf`), and starts old `backend` + `ocr-service` outside `lb` on `127.0.0.1` port per `NBAI_BACKEND_PUBLISH`.
- **You must also restore a matching pre-Phase-1 frontend `dist`** (old frontend expects synchronous 200 on reread — exact PowerShell rebuild/`scp` commands in `docs/ROLLBACK.md`).
- Rolling forward again: restore the backed-up `.env` (`cp /var/backups/nbai-rollback-<ts>/env .env` — rollback script edits `.env` `DATABASE_URL`), then `bash infra/deploy.sh`.

### Restore Postgres from `pg.dump` (stay on Postgres)
Exact safe steps (pre-restore snapshot first, stop web/workers, recreate schema, `pg_restore`, start) are in `docs/OPERATIONS.md` §5B. Always verify a dump first with `pg_restore -l`.

---

## 9. User-facing features & behavior notes (so you don't "fix" intentional behavior)

- **Upload flow:** `POST /api/documents/` returns `201` immediately for images / enqueues `pdf_ingest` for PDFs (pages rendered in **worker**, never web HTTP threads — max 32 MB / 50 pages per PDF, images max 15 MB / 100 MP, normalized to ≤4096px working size; HEIC converted to JPEG). Pages are polled by frontend while `status='processing'`; page becomes **`ready` when ONNX OCR finishes** — **automatic AI read suggestions (`llmText`) continue filling in the background afterwards**.
- **Priorities in job queue:** interactive jobs highest (`region_add`/`recognize_rect` priority 20, manual `region_reread` priority 10), background auto LLM lowest (priority 0), per-user round-robin via `LaneTurn` with work-conserving soft caps (`jobs.py`).
- **Manual re-read vs auto read:** **Re-read with AI** runs immediately ahead of background queue. Background auto-read (`enqueue_auto_llm_jobs`) picks **low-confidence / `recScore < 0.5` lines first** within `NBAI_LLM_MAX_LINES`. Ignore flags are respected everywhere (ignored regions never get AI jobs).
- **Spelling:** runs in-process on web containers using bundled Hunspell/SCOWL dictionaries (`spylls`) for `en-US` / `en-GB` / `en-CA` — quota `60/min` on region check endpoint. Personal words per user in `spelling_personalword` (RLS-protected, cached 300s in Redis).
- **Account details page:** Account menu → **Account details** (`#/account`) shows username (with Copy button), email, account role, and member-since date. Username/email read-only (`PATCH /api/me/` ignores them and rejects role fields).
- **User-facing error policy:** users see friendly generic messages; trace IDs are **not** shown on screen. Keep server-side structured logs, `X-Request-ID` propagation, `/api/ops/metrics/` (p50/p95/p99 + `p95_alerts` + queue depths + breaker states), and circuit breakers (`ocr_http`, `ocr_reread` + `ocr-service` Ollama breaker) intact.

---

## 10. Incident playbook — common symptoms and exact commands

### A. User reports upload stuck `processing` or `failed`
Run on VPS (prints page statuses, failed job errors, and recent failed jobs):
```bash
cd /opt/nbai
docker compose -f infra/compose.vps.yaml --env-file .env exec -T backend python manage.py shell -c "
from documents.models import Document, Job
for d in Document.objects.order_by('-created')[:5]:
    print(d.created.strftime('%H:%M'), d.filename, 'status=' + d.status, 'err=' + (d.error or '')[:180])
    print('   pages:', list(d.pages.order_by('page_no').values_list('page_no', 'status')))
print('Recent non-done jobs:')
for j in Job.objects.exclude(status='done').order_by('-created_at')[:12]:
    print('  ', j.kind, j.status, 'att=' + str(j.attempts), (j.error or '')[:180])
"
```
- **`RemoteDisconnected` / `Connection refused` / `Failed to resolve 'ocr-service'` in `Job.error`** → `ocr-service` is crashing or restarting. Check immediately:
  ```bash
  docker inspect -f '{{.Name}} Status={{.State.Status}} OOMKilled={{.State.OOMKilled}} Restarts={{.RestartCount}}' infra-ocr-service-1
  (dmesg -T 2>/dev/null || journalctl -k --no-pager --since '2 hours ago') | grep -iE 'out of memory|killed process|oom' | tail -n 15
  ```
  If `OOMKilled` or kernel `Memory cgroup out of memory`: check which container's cgroup (`docker-<id>`), check `docker stats --no-stream`. **Do not raise `NBAI_DET_MAX_PIXELS`** — verify detector budget env values are present (`docker exec infra-ocr-service-1 python -c "import os; print(os.getenv('NBAI_DET_MAX_SIDE'), os.getenv('NBAI_DET_MAX_PIXELS'))"`).
- **Page is `ready` (`recognized`) but AI suggestions missing or slow** → page OCR succeeded; background LLM lane is just busy/slow on CPU. Check `worker-llm` and Ollama:
  ```bash
  docker compose -f infra/compose.vps.yaml --env-file .env ps worker-llm ollama
  docker exec infra-ollama-1 ollama ps
  ```
  `llama-server` OOM kills in `dmesg` → check `OLLAMA_MEM_LIMIT` and `OLLAMA_CONTEXT_LENGTH` on `infra-ollama-1` (`OLLAMA_MEM_LIMIT=7g`, `NBAI_OLLAMA_CTX=4096`). Optional lighter model (`moondream:latest` is already pulled) can be set via `NBAI_LLM_MODEL=moondream:latest` in `.env` if CPU/accuracy tradeoff acceptable to owner.

### B. Trace a failing API request in logs (UI shows generic message by design)
`X-Request-ID` is on every API response and `trace_id` is in every JSON log line (`nbai.access` access logs contain `method`, `path`, `status`, `ms`, `user_id`, `trace_id`). Trace ID also propagates via `Job.payload._trace_id` to worker logs and `X-Request-ID` to `ocr-service` logs.
```bash
DC=(docker compose -f /opt/nbai/infra/compose.vps.yaml --env-file /opt/nbai/.env)
# Find recent 5xx trace IDs (staff can also open /api/ops/metrics/ in browser for p95_alerts & queues):
"${DC[@]}" logs backend --since 30m 2>&1 | grep '"status": 5' | tail -n 20
# Follow one trace_id across all services and containers:
"${DC[@]}" logs --since 60m 2>&1 | grep '<paste_trace_id_here>'
```
Or find trace IDs for a specific user's recent failed jobs in DB: `Job.payload->>'_trace_id'` via `manage.py shell`.

### C. Backend rollback in seconds
- Automatic per-deploy rollback is built into `deploy.sh`.
- To roll back live backend to a known good commit on `main` without touching Postgres: `cd /opt/nbai && bash infra/deploy.sh <good_commit_sha>` (backs up DB first, rolls back code with health gate + auto-rollback on failure).
- Full roll back to pre-Phase-1 SQLite build: see §8 above and `docs/ROLLBACK.md`.

### D. Check container status after server reboot
All services have `restart: unless-stopped` (except one-shot `migrate` which exits `0` normally). If stack didn't start after reboot: `cd /opt/nbai && docker compose -f infra/compose.vps.yaml --env-file .env up -d` (compose project `infra` only — never use project `deploy/`).

---

## 11. Verification test suite (exact commands & current counts)

Run before committing any code change (use local `.venv` virtual environments — never install global packages):

| Suite | Command | Current verified result |
|---|---|---|
| Backend (SQLite in-memory) | `cd backend && .venv/Scripts/python.exe manage.py test` | **127 tests OK** (4 Postgres-RLS-only tests skipped on SQLite; run on Postgres 16 + Redis 7 to execute all 127) |
| Backend schema check | `cd backend && .venv/Scripts/python.exe manage.py makemigrations --check --dry-run` | `No changes detected` |
| OCR service | `cd ocr-service && .venv/Scripts/python.exe -m unittest discover -s tests` | **31 tests OK** |
| Infra Python tests (S3 SigV4 vs `botocore`, load test behavior) | `backend/.venv/Scripts/python.exe -m unittest discover -s infra/tests` | **13 tests OK** (needs `botocore` from `backend/.venv` for S3 test comparison) |
| Backup scripts (mock Docker) | `bash infra/tests/test_backup_scripts.sh` (in WSL/Git bash) | 6 scenarios pass |
| Deploy script rolling/rollback (stateful mock Docker) | `bash infra/tests/test_deploy_script.sh` (in WSL/Git bash) | 3 scenarios pass |
| Frontend build / typecheck | `cd frontend && npm run build` (`tsc --noEmit && vite build`) | passes cleanly |

To run backend tests against **PostgreSQL 16 + Redis 7** (needed for `tests_rls.py` RLS tests) using local Docker on Windows:
```powershell
# Example (docker compose dev db/redis or temporary containers on localhost):
# Set DATABASE_URL=postgresql://nbai:<pass>@127.0.0.1:5432/nbai and REDIS_URL=redis://127.0.0.1:6379/0
# then run: cd backend; .venv/Scripts/python.exe manage.py test
```

---

## 12. Deferred / optional features (intentionally not active — don't assume they are on)

| Item | State today | How to enable later if needed |
|---|---|---|
| Off-VPS S3 backup push (`infra/offsite_s3_push.py`) | **Built & tested, OFF** until bucket keys added to `.env` | Add `NBAI_BACKUP_S3_BUCKET` + AWS creds (see `OPERATIONS.md` §2). |
| App media stored in S3 (`config/storage.py` `DurableMediaStorage`) | **Built, OFF** unless `NBAI_MEDIA_S3_BUCKET` set. Uploads currently write to local `/data/media` only (plus `backup.sh` mirror). | Set `NBAI_MEDIA_S3_BUCKET`, region & AWS creds in `.env`, copy existing media to bucket root first per `docs/OFFSITE_RECOVERY.md` §"Copy and enable off-VPS media", then deploy. Note: `DurableMediaStorage` writes S3 **and** keeps local disk copy for rollback. |
| Second physical VPS / offsite Postgres standby / Barman PITR | **Not provisioned** (`infra/offsite/` configs + `docs/OFFSITE_RECOVERY.md` are setup guides only) | Only needed for near-zero RPO and multi-host failover. Costs a second server. |
| Multi-server horizontal scaling | **Deferred** — 2 web replicas + worker containers all on this single VPS (stateless across this VPS's containers). | Requires S3/shared media storage because local `/data` bind is per-VPS host. |
| Brotli compression | **Explicitly dropped by owner** (gzip is active and sufficient — ~68 KB gzipped JS) | Do not enable unless owner requests and host `nginx -V` has `ngx_brotli`. |
| OpenTelemetry / Grafana | **Intentionally not added** (saves RAM on CPU VPS) — lightweight trace IDs + JSON logs + `/api/ops/metrics/` used | Only add behind optional observability profile if requested. |

---

## 13. First 15 minutes checklist for the new owner

1. Log in to GitHub repo, Hostinger hPanel, and VPS SSH yourself — verify you can open hPanel web console without previous owner's machine.
2. On VPS run:
   ```bash
   cd /opt/nbai
   git fetch origin && git log --oneline -1 origin/main
   crontab -l
   docker compose -f infra/compose.vps.yaml --env-file .env ps
   tail -n 10 /var/log/nbai-backup.log
   ```
   Confirm two cron lines, `ocr-service` healthy, `worker-fg` count 1, `backend` replicas running, and recent backups logged.
3. Confirm Hostinger **weekly off-server backup** enabled in hPanel → Snapshots & Backups, and **take a manual `bash infra/backup.sh`** right now.
4. Verify `/opt/nbai/.env` is backed up in your password manager (and note Postgres volume password rule).
5. Rotate the Resend API key if not already rotated since setup (§3), update `EMAIL_HOST_PASSWORD` in `.env`, and run `bash infra/deploy.sh` (plus Ollama not affected by email env). Send a password-reset test email to your own inbox to verify delivery.
6. Test `/admin` lockdown: anonymous incognito window `/admin/` returns 404; after logging in on main site as your staff user `/admin/` opens; test resetting your admin password via CLI (§7) without using it in history.
7. Decide on off-VPS S3 backups (§8) so backups survive loss of the VPS itself.
8. Bookmark `docs/OPERATIONS.md` and keep `AGENTS.md` in the repo for AI coding sessions (it enforces commit/push approval and safety rules).
