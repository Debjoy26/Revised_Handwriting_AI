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
