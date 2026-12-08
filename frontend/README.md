# Frontend (React+TS, Vite)

Minimal non-monolithic UI. Talks to Django `backend/` only — never to `ocr-service/` directly.

```sh
cd frontend
npm install
npm run dev      # proxies /api -> http://127.0.0.1:8000
npm run build    # -> dist/ (served by host Caddy in prod)
```
