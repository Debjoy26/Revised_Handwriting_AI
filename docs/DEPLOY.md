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
- [x] Step 1 backend up, `migrate`, superuser, internal `{"ok":true}`
- [x] Step 2 frontend built + uploaded to `/var/www/handwriting/dist`
- [x] Step 3 nginx server block (SPA + API proxy)
- [x] Step 4 HTTPS (certbot) — padlock + 301 redirect working
- [x] Step 5 login + OCR text + selected-region spelling confirmed in browser
- [ ] **Step 6 — persist DB/uploads + serve images (PENDING — start here)**
- [ ] **Step 7 — switch email from `console` to Resend (PENDING)**

### ⚠️ Current risk until Step 6 is done
Database (`/app/db.sqlite3`) and uploads (`/app/media`) are **inside the container**, so
**`docker compose down` / `up -d --build` / `docker system prune` will erase them.** Until
home, just leave the stack running. There is **no restart policy yet**, so a VPS reboot
won't auto-restart the app — recover with:
```sh
cd /opt/nbai && docker compose -f infra/compose.vps.yaml --env-file .env up -d
```
Optional no-downtime safety now (survives reboot, no data loss, no recreate):
```sh
docker update --restart unless-stopped infra-backend-1 infra-ocr-service-1
```

### ▶ STEP 6 — do this next (6A then 6B)
**6A (persistence + rebuild; will RESET the DB — recreate superuser after):**
1. Append env-override block to `/opt/nbai/backend/config/settings.py`:
   ```python
   # --- deployment overrides: persist data on /data; serve media/static via nginx ---
   DATABASES["default"]["NAME"] = os.environ.get("NBAI_DB_PATH", DATABASES["default"]["NAME"])
   MEDIA_ROOT = Path(os.environ.get("NBAI_MEDIA_ROOT", MEDIA_ROOT))
   STATIC_ROOT = Path(os.environ.get("NBAI_STATIC_ROOT", BASE_DIR / "static"))
   ```
2. `sudo mkdir -p /var/www/handwriting/data/{media,static}`
3. In `infra/compose.vps.yaml` (backend service): change `- webdata:/data` →
   `- /var/www/handwriting/data:/data`; add env `NBAI_DB_PATH=/data/db.sqlite3`,
   `NBAI_MEDIA_ROOT=/data/media`, `NBAI_STATIC_ROOT=/data/static`; add
   `restart: unless-stopped` to BOTH backend and ocr-service.
4. `docker compose -f infra/compose.vps.yaml --env-file .env up -d --build`
   then `… exec backend python manage.py migrate` · `… collectstatic --noinput` ·
   `… createsuperuser`; `sudo chmod -R a+rX /var/www/handwriting/data`.
5. Verify `/var/www/handwriting/data/db.sqlite3` + `static/` exist.

**6B (make images + admin CSS show):** FIRST `sudo cat /etc/nginx/sites-available/handwriting`
(certbot rewrote it — add edits inside its `443` server, don't clobber SSL lines), then:
- narrow proxy regex to `location ~ ^/(api|admin)/`
- add: `location /media/ { alias /var/www/handwriting/data/media/; }`
- add: `location /static/ { alias /var/www/handwriting/data/static/; }`
- `sudo nginx -t && sudo systemctl reload nginx`, then re-upload an image and confirm it displays.

### ▶ STEP 7 — email (after Step 6)
Resend SMTP relay, no code change. In `/opt/nbai/.env` set:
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

