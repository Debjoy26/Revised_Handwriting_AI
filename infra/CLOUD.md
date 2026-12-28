# Legacy split-deploy note (NOT current production)

> **⚠ Historical draft:** The notes below describe an early split-domain plan (`api.example.com` VPS + separate cloud frontend + Caddy proxying `backend:8000` directly).
>
> **Live production today** is **single-origin** on one Hostinger VPS at `https://handwriting.maxdigitaltechnologies.com`:
> - Host **nginx** (`/etc/nginx/sites-available/handwriting`) serves `dist/` from `/var/www/handwriting/dist` and proxies `/api/` to Docker **`lb`** (`127.0.0.1:8055`) in front of stateless `backend` replicas.
> - Stack file is **`infra/compose.vps.yaml`** (with `--env-file .env`), deployed via **`bash infra/deploy.sh`** and `scp` frontend uploads.
> - See [`../docs/DEPLOY.md`](../docs/DEPLOY.md) and [`../docs/PRODUCTION_HANDOVER.md`](../docs/PRODUCTION_HANDOVER.md). Do **not** use `infra/Caddyfile` or `VITE_API_BASE=https://api.example.com`.
