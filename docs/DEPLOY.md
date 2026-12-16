# Deploy runbook — VPS (backend) + cloud (frontend)

Target split: Django + ocr-service on Hostinger VPS (Ubuntu 24.04, Docker),
React static on Hostinger cloud. Nothing builds on the VPS except images.

## 1. Provision VPS

Ubuntu 24.04, Docker Engine + Compose plugin. Firewall: 80/443 open to the
world **only until Cloudflare fronts the host**; afterwards restrict 80/443 to
Cloudflare IP ranges (https://www.cloudflare.com/ips/) + SSH from admin IPs
only. Optionally skip public ports entirely with a cloudflared tunnel.
Copy to VPS: `backend/ ocr-service/ models/ infra/compose.vps.yaml infra/Caddyfile`
(models are read-only mounts, never baked into images).

## 2. Configure

On the VPS, create a private `.env` next to the Compose file. Use
[`backend/.env.example`](../backend/.env.example) as a template for a new file.
For an existing deployment, add the mail settings to its current `.env`.

```sh
DJANGO_SECRET_KEY=<long random>
DJANGO_DEBUG=0
API_DOMAIN=api.example.com
FRONTEND_URL=https://app.example.com
OCR_SERVICE_URL=http://ocr-service:8001
NBAI_SPELLING_QUOTA=60/min
```

The web spelling backend (US/UK/Canadian English) bundles its SCOWL-derived Hunspell
dictionaries and the `spylls` reader inside the image (`backend/spelling/dictionaries/`),
so there is nothing extra to mount or install in the container. `NBAI_SPELLING_QUOTA`
bounds the authenticated `POST /api/spelling/region/` calls (suggestions for every
flagged word in a selected OCR region); it defaults to `60/min`. Transcript and region
checks share the same personal dictionary and per-user `spelling_lang` preference;
neither is enabled by sending raw OCR anywhere — spelling runs in-process.

For signup verification and password reset emails, replace the example
`EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` and `DEFAULT_FROM_EMAIL` with your
sending mailbox details. The template uses Hostinger Email on port 587 with
STARTTLS. Set `FRONTEND_URL` to the public app URL used in both links. If you
leave `DJANGO_EMAIL_BACKEND` unset, Django prints email to the container log.

For an existing deployment, confirm the database and uploads are on persistent
mounts before recreating the backend. The checked-in Compose file mounts
`/data`, while Django defaults to `/app/db.sqlite3` and `/app/media`. If your
data is still inside the container, back it up and move it to persistent
storage before applying the configuration.

## 3. Bring up

```sh
docker compose -f compose.vps.yaml up -d --build
docker compose -f compose.vps.yaml exec backend python manage.py migrate
docker compose -f compose.vps.yaml exec backend python manage.py createsuperuser
```

Caddy (host or VPS edge) terminates TLS for `$API_DOMAIN` and reverse-proxies
to `127.0.0.1:8000` (see `infra/Caddyfile`: HSTS + secure headers included).
Cookies are `Secure=None` only when `FRONTEND_URL=https://…`.
Cloudflare (recommended): proxy the domain (orange cloud), TLS mode
**Full (strict)**, WAF managed rules on, cache rule to bypass `/api/*`,
rate-limit rule on `/api/documents/` per IP. Never use Flexible TLS.

## 4. Smoke test (from any machine)

```sh
curl -s https://api.example.com/api/csrf/ -c jar
# sign up, upload print fixture, poll until ready, expect exact text
```

To verify email delivery, sign up with an inbox you control, open the
verification link, and log in. Then request a password reset, open the link,
and check that you can sign in with the new password.

To verify spelling (needs a logged-in session cookie in `jar` from signup/login):

```sh
curl -s -b jar -X POST https://api.example.com/api/spelling/region/ \
  -H 'Content-Type: application/json' \
  -d '{"text":"teh recieve","language":"en-US"}'
# expect a 200 JSON with an issue per word, each carrying a "suggestions" array
# (the dictionaries load lazily inside the container on this first call)
```

## 5. Backup / restore

```sh
sh infra/backup.sh /var/backups/nbai   # tarball: db.sqlite3 + media/
# restore: stop backend, unpack tarball over backend/, restart, migrate
```

Suggested schedule: daily tarball, keep 7, copy one off-host weekly.
RPO ≈ 24h, RTO ≈ 1h (re-provision + unpack + up).

## 6. Rollback

Images are built locally and pushed by digest; keep the previous digest.
`docker compose` with the previous image tag + same `/models` + unpacked
backup = rollback. Frontend: re-upload previous `dist/` to cloud.

## 7. Frontend (cloud)

```sh
cd frontend
VITE_API_BASE=https://api.example.com npm run build
# upload frontend/dist/ to the Hostinger cloud site (static, no server code)
# SPA fallback REQUIRED on the cloud host: all unknown paths must serve
# index.html (hash routes #/forgot, #/reset, #/privacy, #/terms break otherwise).
# robots.txt ships in dist/ (private beta: crawlers disallowed).
```

Verified locally (P4): `compose.vps.yaml config` renders; 10-doc batch
(images + PDFs + rejections) all green — see `docs/WEB_PLAN.md`.

---

## 8. LIVE DEPLOYMENT SNAPSHOT — RESUME POINT (2026-12-15)

This section records the **actual running deployment** so the next session continues
exactly here. Keep it current as steps complete.

### Where it runs (reality — differs from the generic runbook above)
- **Single box, single origin.** Everything (React + Django + OCR) is served from the
  VPS at `https://handwriting.maxdigitaltechnologies.com` (public IP `189.31.45.199`).
  No separate cloud frontend, **no Caddy**.
- **Web front door = the box's existing `nginx`** (it already hosts a coworker's app on
  another subdomain, `agent.…`). We only ADDED a file: `/etc/nginx/sites-available/handwriting`
  (symlinked in `sites-enabled/`). **Never edit the coworker's server blocks.**
- **HTTPS:** issued with `certbot --nginx`; HTTP→HTTPS `--redirect`; auto-renew timer
  installed (cert valid to 2027-03-15).
- **App containers:** built from `/opt/nbai` (repo clone of `Debjoy26/Revised_Handwriting_AI`,
  branch `main`). Compose `infra/compose.vps.yaml`, env `/opt/nbai/.env` (chmod 600).
  Images `infra-backend` / `infra-ocr-service`; containers `infra-backend-1` /
  `infra-ocr-service-1`.
- **Local VPS-only edits NOT in git** (re-clone would lose them — reapply if you re-clone):
  - backend published port remapped: `127.0.0.1:8055:8000` (repo default is `8000`; changed
    to avoid clashing with the coworker).
  - nginx serves `/` (the `dist/`) + proxies `~ ^/(api|admin|static|media)/` → `127.0.0.1:8055`.
  - frontend built with `VITE_API_BASE=https://handwriting.maxdigitaltechnologies.com`,
    uploaded to `/var/www/handwriting/dist`.
  - models bind: `/opt/nbai/models` (`sha256sum -c` all OK).

### Status checklist
**Goal now: a convincing CLIENT DEMO where the prospect signs up for real.** That needs
uploaded images to render AND working email, so the pre-demo order is **6A → 6B → 7**.
Postgres / gunicorn / OCR-queue are **post-sale** (see “Deferred” at the bottom).
- [x] Step 1 backend up, `migrate`, superuser, internal `{"ok":true}`
- [x] Step 2 frontend built + uploaded to `/var/www/handwriting/dist`
- [x] Step 3 nginx server block (SPA + API proxy)
- [x] Step 4 HTTPS (certbot) — padlock + 301 redirect working
- [x] Step 5 login + OCR text + region spelling confirmed (currently **console** email)
- [ ] **6A — persist DB/uploads on `/data` + `DATABASE_URL` hook + gunicorn (1 proc/8 threads) (start here)**
- [ ] **6B — nginx serves `/media` + `/static` so uploaded images render (polish for demo)**
- [ ] **7 — Resend email so the client can sign up for real (REQUIRED before demo)**
- [ ] _Post-sale: more gunicorn processes (after Postgres), Postgres via the `DATABASE_URL` hook, dedicated OCR worker/queue, `pg_dump` backups_

### Code shipped in repo (needs VPS `git pull` + rebuild) — 2026-12-16
- **Option B region spelling:** `POST /api/spelling/region/` now also returns `words`
  (every token: `status` = known/unknown/skipped + `suggestions`). Region panel shows all
  words. Applies: VPS `git pull`, `docker compose … up -d --build`; PC rebuild frontend
  (`npm run build`) + re-upload `dist/`.
- **Social link previews:** added Open Graph + Twitter card tags in `index.html` and allowed
  preview bots in `frontend/public/robots.txt`. Needs the **frontend rebuild + re-upload**
  (no backend change). Re-scrape with the Facebook Sharing Debugger to clear its cache.

### ⚠️ Current risk until 6A is done
Database (`/app/db.sqlite3`) and uploads (`/app/media`) are **inside the container**, so
**`docker compose down` / `up -d --build` / `docker system prune` will erase them.** 6A moves
them onto the persistent `/var/www/handwriting/data` mount. (A `docker update --restart
unless-stopped …` is set, so a reboot now recovers on its own.) If a reboot ever leaves it down:
```sh
cd /opt/nbai && docker compose -f infra/compose.vps.yaml --env-file .env up -d
```

### ▶ STEP 6A — persistence + `DATABASE_URL` hook + gunicorn (SQLite-safe: 1 proc, 8 threads)
1. Add deps: append `dj-database-url` and `gunicorn` to `/opt/nbai/backend/requirements.txt`.
2. Append this override block to `/opt/nbai/backend/config/settings.py`
   (dev behaviour is unchanged when the env vars are absent):
   ```python
   # --- deployment overrides: DB via DATABASE_URL; media/static roots via env ---
   import dj_database_url
   _db = dj_database_url.config()
   if _db:
       DATABASES["default"].update(_db)
       if DATABASES["default"].get("ENGINE", "").endswith("sqlite3"):
           DATABASES["default"].setdefault("OPTIONS", {})["timeout"] = 30  # keep busy_timeout
   MEDIA_ROOT = Path(os.environ.get("NBAI_MEDIA_ROOT", MEDIA_ROOT))
   STATIC_ROOT = Path(os.environ.get("NBAI_STATIC_ROOT", BASE_DIR / "static"))
   ```
3. Create the WSGI entrypoint `/opt/nbai/backend/config/wsgi.py` (none exists yet):
   ```python
   import os
   from django.core.wsgi import get_wsgi_application
   os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
   application = get_wsgi_application()
   ```
4. Change `backend/Dockerfile` CMD to gunicorn — keep **1 process + 8 threads** while on SQLite
   (multi-*process* gunicorn hits SQLite write locks; raise `-w` only after Postgres):
   ```
   CMD ["gunicorn", "config.wsgi:application", "-w", "1", "--threads", "8", "-b", "0.0.0.0:8000", "-t", "120"]
   ```
5. `sudo mkdir -p /var/www/handwriting/data/media /var/www/handwriting/data/static`
6. In `infra/compose.vps.yaml` (backend service): change `- webdata:/data` →
   `- /var/www/handwriting/data:/data`; add env:
   `DATABASE_URL=sqlite:////data/db.sqlite3`, `NBAI_MEDIA_ROOT=/data/media`,
   `NBAI_STATIC_ROOT=/data/static`; add `restart: unless-stopped` to BOTH backend and ocr-service.
7. `docker compose -f infra/compose.vps.yaml --env-file .env up -d --build`
   then `… exec backend python manage.py migrate` · `… collectstatic --noinput` ·
   `… createsuperuser`; `sudo chmod -R a+rX /var/www/handwriting/data`.
   (DB reset happens here: data moves onto the persistent mount — recreate the demo admin.)
8. Verify: `/var/www/handwriting/data/db.sqlite3` + `static/` exist, and
   `docker compose -f infra/compose.vps.yaml --env-file .env ps` shows backend **Up** — check the
   command is `gunicorn …` (not `manage.py runserver`).

> Why `DATABASE_URL`: after the sale, Postgres is just `DATABASE_URL=postgres://user:pass@db:5432/nbai`
> + a `db:` service + `psycopg[binary]` — **no settings rewrite** — and then you can raise gunicorn
> to `-w 3+` (multiple processes) for real concurrency.


**6B (make images + admin CSS show):** FIRST `sudo cat /etc/nginx/sites-available/handwriting`
(certbot rewrote it — add edits inside its `443` server, don't clobber SSL lines), then:
- narrow proxy regex to `location ~ ^/(api|admin)/`
- add: `location /media/ { alias /var/www/handwriting/data/media/; }`
- add: `location /static/ { alias /var/www/handwriting/data/static/; }`
- `sudo nginx -t && sudo systemctl reload nginx`, then re-upload an image and confirm it displays.

### ▶ STEP 7 — Resend email (**REQUIRED before the client demo** — do AFTER 6A)
The demo has the prospect sign up, so real verification/reset mail must work. Do this **after
6A** so applying the env change (`up -d`, no `--build`) recreates the container **without
wiping data** (6A is what makes the DB persistent). In `/opt/nbai/.env` set:
```
DJANGO_EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.resend.com
EMAIL_PORT=2525
EMAIL_HOST_USER=resend
EMAIL_HOST_PASSWORD=<re_API_KEY>        # keep private; do NOT commit
EMAIL_USE_TLS=1
DEFAULT_FROM_EMAIL=Handwriting AI <noreply@maxdigitaltechnologies.com>
```
Prereq: verify `maxdigitaltechnologies.com` in Resend (add its SPF/DKIM DNS records), else
`onboarding@resend.dev` only reaches the Resend sign-up inbox. Then `docker compose … up -d`
(env-only, no `--build`) and test via `manage.py shell` `send_mail(...)`.
Note: `465` would need an `EMAIL_USE_SSL` line in settings.py (not present); `2525` works as-is.
To reach the CLIENT's inbox (not just the Resend sign-up inbox), `maxdigitaltechnologies.com`
must be **verified in Resend** (add its SPF/DKIM records to that domain’s Hostinger DNS).

### Deferred — post-sale hardening (do only once a client commits)
- **More gunicorn processes** (gunicorn 1-proc + 8-threads already ships in 6A): once on
  Postgres, raise `-w` to 3+ for real concurrency. Only bump after the DB moves off SQLite
  (multi-process gunicorn on SQLite risks “database is locked”). Optionally enable WAL meanwhile.
- **Postgres:** already painless via the 6A `DATABASE_URL` hook — add a `db:` service +
  persistent volume in compose, set `DATABASE_URL=postgres://user:pass@db:5432/nbai`,
  add `psycopg[binary]`, then `migrate` (+ copy data if any exists). No settings rewrite.
- **Dedicated OCR worker:** the DB-polled worker + single global OCR slot is the real scale
  ceiling — move it out of the web process (own container / queue) when concurrency grows.
- **Backups:** once on Postgres, `backup.sh` switches from tar’ing `db.sqlite3` to `pg_dump`;
  with the 6A bind mount, also include `/var/www/handwriting/data` (media) in backups.


