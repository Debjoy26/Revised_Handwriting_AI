# Production Deploy Guide — Live Hostinger VPS

> **Current production architecture (updated 2026-12-28):** single-origin deployment at
> **`https://handwriting.maxdigitaltechnologies.com`** (`189.31.45.199`) running
> **PostgreSQL 16 + RLS**, Redis, Docker nginx **`lb`** + **2 stateless backend replicas**, `worker-fg` / `worker-llm` job pools, `ocr-service`, and Ollama via **`infra/compose.vps.yaml`**.
>
> **Companion docs:**
> - Full takeover guide for a new owner: **[`docs/PRODUCTION_HANDOVER.md`](PRODUCTION_HANDOVER.md)**
> - Day-to-day runbook (commands, backups, metrics, troubleshooting): **[`docs/OPERATIONS.md`](OPERATIONS.md)**
> - Rollback procedures: **[`docs/ROLLBACK.md`](ROLLBACK.md)**
>
> **Ignore historical notes:** older notes about Caddy (`infra/Caddyfile`, `deploy/`), split `api.*` / cloud domains, direct `backend` host ports, SQLite production, or "Postgres deferred to post-sale" describe **pre-cutover / legacy setups** and are **not used** today. The one-time SQLite→Postgres cutover (`docs/UPGRADE_PHASE1.md`, `infra/migrate_sqlite_to_postgres.sh`) completed on **2026-12-27** — never run it again.

---

## 1. Production layout on the VPS

- **Repo:** `/opt/nbai` (clone of `Debjoy26/Revised_Handwriting_AI`, tracks `origin/main`).
- **Env file (secrets):** `/opt/nbai/.env` (`chmod 600`, gitignored). Must contain at minimum `POSTGRES_PASSWORD`, `DJANGO_SECRET_KEY`, `API_DOMAIN=handwriting.maxdigitaltechnologies.com`, `FRONTEND_URL=https://handwriting.maxdigitaltechnologies.com`, `NBAI_BACKEND_PUBLISH=127.0.0.1:8055`, `NBAI_DATA_BIND=/var/www/handwriting/data`.
- **Public edge = host `nginx` (NOT Caddy):**
  - Site config: `/etc/nginx/sites-available/handwriting` (symlinked in `/etc/nginx/sites-enabled/`) — **certbot rewrote SSL lines**, edit carefully and always run `nginx -t` before `systemctl reload nginx`.
  - Serves static SPA from `/var/www/handwriting/dist` at `/` and proxies `~ ^/(api|admin|static|media)/` to **`http://127.0.0.1:8055`** (Docker `lb` container `infra-lb-1`).
  - Security & rate-limit snippets on host: `/etc/nginx/nbai-security.conf` (included in the 443 server; HSTS without `includeSubDomains` because coworker shares parent domain) and `/etc/nginx/conf.d/nbai-ratelimit.conf` (`limit_req_zone`).
  - **Never touch coworker apps or nginx blocks** (`lgpsm-cms-api-1`, `eventqrapp-agent`, `agent.…` server blocks).
- **HTTPS:** Let's Encrypt via `certbot --nginx` with systemd auto-renew timer. Check: `certbot certificates` and `systemctl list-timers | grep certbot`.
- **Docker network services (`infra` project):** `db` (Postgres 16, loopback `127.0.0.1:5433`), `redis`, one-shot `migrate` (exits `0`), `backend` (2 stateless replicas, **no host ports**), `lb` (`127.0.0.1:8055`), `worker-fg` (`1` replica on `.env`), `worker-llm` (`1`), `ocr-service` (`1`, `OCR_MEM_LIMIT=3g`), `ollama` (profile `llm`, loopback `127.0.0.1:11434`, `OLLAMA_MEM_LIMIT=7g`, `OLLAMA_CONTEXT_LENGTH=4096`).
- **Models:** `/opt/nbai/models` bind-mounted read-only to `/models` in `ocr-service` (`MODELS_DIR=/models/medium`). Never baked into images. Verify after model sync with `cd /opt/nbai/models && sha256sum -c checksums.sha256`.
- **Shared data:** `/var/www/handwriting/data` bind-mounted to `/data` (`media/` uploads + legacy pre-cutover `db.sqlite3` left untouched). Postgres data lives in Docker volume `infra_pgdata` — never run `down -v`.

### Compose prefix (use from `/opt/nbai`)
Every compose command needs `-f infra/compose.vps.yaml --env-file .env`:
```bash
cd /opt/nbai
docker compose -f infra/compose.vps.yaml --env-file .env ps
```

---

## 2. Deploy backend / workers / OCR — `bash infra/deploy.sh` (recommended & zero-downtime)

On VPS (`/opt/nbai`):
```bash
cd /opt/nbai
bash infra/deploy.sh                 # deploys origin/main (fetches it itself)
# or deploy a specific commit/tag:
bash infra/deploy.sh <sha-or-tag>
```
`infra/deploy.sh` runs as **Ubuntu bash on VPS** (uses `/var/backups/...` — do not run on Windows):
1. Takes an **immediate pre-deploy backup** (`pg.dump` custom format + `backup.sh` + `.env` + compose file into `/var/backups/nbai/deploy-backups/<ts>/`) **and pins current image IDs** (`images.tsv` + `nbai-rollback/*` tags).
2. Checks out target ref on `deploy-work` and **builds images while old containers keep serving**.
3. Runs **additive migrations** (`migrate` one-shot). Never edit models without additive migrations.
4. Rolls workers (`worker-fg` scale from `.env` via `env_or_dotenv`, `stop_grace_period: 120s` graceful drain) and `ocr-service` (`--no-deps`).
5. **Rolls `backend` web replicas one at a time** behind `lb` — each new container health-checked before stopping the next old one; `lb` brought up with `--no-deps` (never recreates web via `depends_on`) and graceful `nginx -s reload` after each replica.
6. Runs health gate (`/api/csrf/`, `manage.py check --database default`, workers running, replica count, `lb` HTTP `wget`). On **any command error or health gate failure**: **auto-rollback** re-tags saved image IDs and runs `up -d --no-build` (seconds, no rebuild; **Postgres untouched by default** to keep user writes — optional DB restore `NBAI_AUTO_RESTORE_DB=1`).
- Note: `deploy.sh` does **not** recreate `ollama` — after changing Ollama env in `.env` also run `docker compose -f infra/compose.vps.yaml --env-file .env --profile llm up -d --no-deps ollama`.
- Note: `deploy.sh` leaves `/opt/nbai` on branch `deploy-work` (tracking `origin/main`) — normal.

### Post-deploy verification (VPS)
```bash
cd /opt/nbai
docker compose -f infra/compose.vps.yaml --env-file .env ps
curl -s -o /dev/null -w "home=%{http_code} " https://handwriting.maxdigitaltechnologies.com/
curl -s -o /dev/null -w "csrf=%{http_code} admin_anon=%{http_code}\n" https://handwriting.maxdigitaltechnologies.com/api/csrf/ https://handwriting.maxdigitaltechnologies.com/admin/
```
Expect `home=200`, `csrf=200`, `admin_anon=404` (`/admin` lockdown: staff must log in via main site `/` first).

---

## 3. Deploy frontend (static `dist/`)

Frontend is **not** a container — host nginx serves `/var/www/handwriting/dist`.
Build on Windows in `frontend/` with **`VITE_API_BASE` unset** (`''` → same-origin `/api`):
```powershell
cd D:\Projects1\handwritting_AI-1\frontend   # on a new machine: clone repo, cd frontend, npm ci
npm ci
npm run build        # tsc --noEmit && vite build
```
1. Backup current `dist` on VPS first (SSH terminal):
   ```bash
   cp -a /var/www/handwriting/dist /var/www/handwriting/dist-bak-$(date +%Y%m%d-%H%M%S)
   ```
2. Upload from Windows PowerShell (**`assets/` first**, then `dist/*`):
   ```powershell
   scp -r dist/assets/* root@189.31.45.199:/var/www/handwriting/dist/assets/
   scp -r dist/* root@189.31.45.199:/var/www/handwriting/dist/
   ```
3. Verify `index.html` references exist on server and hard-refresh (`Ctrl+Shift+R`) in browser:
   ```bash
   curl -s https://handwriting.maxdigitaltechnologies.com/ | grep -o 'index-[^"]*\.js'
   ls /var/www/handwriting/dist/assets/ | grep 'index-.*\.js'
   ```
   `frontend` uses **hash routing** (`#/account`, `#/reset`, `#/verify`, `#/forgot`, `#/privacy`, `#/terms`) — no SPA rewrite rules needed in nginx. `robots.txt` ships in `dist/`.

---

## 4. Environment-only configuration changes

Edit `/opt/nbai/.env` on VPS (backup first: `cp -a .env .env.bak-$(date +%s)`; keep `chmod 600`):
- Backend / workers / OCR limits → run `bash infra/deploy.sh` (clean rolling apply) or for OCR-only memory env changes `docker compose -f infra/compose.vps.yaml --env-file .env up -d --no-deps ocr-service` then `$DC exec -T lb nginx -s reload`.
- Ollama settings (`OLLAMA_MEM_LIMIT`, `NBAI_OLLAMA_CTX`) → `docker compose -f infra/compose.vps.yaml --env-file .env --profile llm up -d --no-deps ollama`.

### Email (Resend SMTP)
VPS uses Django SMTP backend pointed at Resend:
```
DJANGO_EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.resend.com
EMAIL_PORT=587
EMAIL_USE_TLS=1
EMAIL_HOST_USER=resend
EMAIL_HOST_PASSWORD=<resend-api-key>
DEFAULT_FROM_EMAIL=Handwriting AI <noreply@maxdigitaltechnologies.com>
```
- **Use port `587` STARTTLS** — port `2525` was observed blocked on this VPS, and `465` needs `EMAIL_USE_SSL` (not enabled).
- Sending domain `maxdigitaltechnologies.com` must stay verified in Resend (SPF/DKIM records in domain DNS).
- Verify delivery via `manage.py shell` `from django.core.mail import send_mail; send_mail('Test', 'Body', None, ['your@inbox.com'])`.
- If `DJANGO_EMAIL_BACKEND` is unset, Django's `console` backend prints emails to backend logs instead — **new signups require the email verification link** to activate (`is_active=False` until verified).
- **Security housekeeping:** rotate the Resend API key if it was ever shared in chat and update `EMAIL_HOST_PASSWORD` in `/opt/nbai/.env`.

---

## 5. Smoke test after a full deploy

1. **Public checks:** `curl` home, `/api/csrf/`, anonymous `/admin/` (404) as above.
2. **Browser login as user:** upload 1 image → status becomes `recognized` (`ready`) in seconds without page freeze; **auto AI suggestions** appear in background over time (priority below manual Re-read).
3. **Error / rollback check:** logs are single-line JSON with `trace_id`, timestamps `ts` UTC, and `X-Request-ID` headers on responses (`docker compose ... logs backend --tail 50`).
4. **Ops metrics:** log in as staff → open `https://handwriting.maxdigitaltechnologies.com/api/ops/metrics/` (`cache_ok: true`, `p95_ok: true`, `p95_alerts: []`).

---

## 6. Backups and rollback quick links

- **Backups (active on VPS):** cron `*/5` `infra/backup.sh` + every-minute `infra/backup_if_dirty.sh` (activity-triggered, `flock`-guarded) → `/var/backups/nbai/`, plus pre-deploy dumps in `/var/backups/nbai/deploy-backups/` and Hostinger's weekly off-server backup in hPanel. Off-VPS S3 push (`infra/offsite_s3_push.py`) is built and tested, off until `NBAI_BACKUP_S3_BUCKET` keys are added to `.env` — see `docs/OPERATIONS.md` §2.
- **Automatic deploy rollback:** built into `deploy.sh` (`--no-build` image retag to pinned previous image IDs).
- **Manual full rollback to pre-Phase-1 SQLite:** `bash infra/rollback.sh pre-phase1-stable --yes` **plus** restoring matching pre-Phase-1 frontend `dist` — full instructions in `docs/ROLLBACK.md`.
- **Restore Postgres from a dump:** step-by-step safe procedure in `docs/OPERATIONS.md` §5B.
