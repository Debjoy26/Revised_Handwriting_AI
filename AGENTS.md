# Agent instructions — Revised Handwriting AI

## Hard rules (user-mandated)
1. **NEVER run `git commit` or `git push` without the user's explicit approval for that change set.** Show the diff / test results and ask first.
2. **Never do Hindi/Hinglish in responses** — respond in plain English as the user prefers.
3. **Protect rollback paths.** Do not move or delete rollback tags (`pre-phase1-stable`, `phase1-v1`). Database migrations for production must be backward-compatible (additive / expand-first) so rollback stays safe. Never run `docker compose down -v` or delete Postgres/media volumes.
4. User's VPS: Hostinger Ubuntu, repo at `/opt/nbai`, compose project `infra`, frontend `dist/` served by host nginx from `/var/www/handwriting/dist` (upload separately from repo via `scp`). Compose command: `docker compose -f infra/compose.vps.yaml --env-file .env ...` (new stack uses internal `lb` nginx service on `NBAI_BACKEND_PUBLISH`, not `backend` directly).
6. **Postgres RLS & PDF export:** Postgres Row-Level Security is implemented via migration `documents/0010_postgres_rls.py` (role `nbai_web` `NOBYPASSRLS`, owner policies on user-content tables) + `config/rls.py` `RlsMiddleware` on `/api/` requests when `NBAI_RLS_ENABLED=1` (enabled on `backend` in compose; workers/admin/migrations run outside RLS). Never run `close_old_connections()` inside transactions (use `jobs.safe_close_connections`). PDF export is `GET /api/documents/<id>/export/?as=pdf` (`documents/pdf_export.py`).
7. **Deploy flow after Phase 1 cutover:** backend/workers/OCR containers deploy via `bash infra/deploy.sh` on VPS (zero-downtime + pre-deploy backup + automatic rollback on failed health gate). Frontend static changes are uploaded separately (`scp` `dist/assets/*` first, then `dist/*` including `index.html` last so new `index.html` never points to missing JS). Cutover from SQLite is one-time via `infra/migrate_sqlite_to_postgres.sh`. Runbooks: `docs/UPGRADE_PHASE1.md`, `docs/ROLLBACK.md`.

## Pre-deploy 28-point production checklist (user mandate)
Before the Phase 1 Postgres cutover on the VPS, the user requires the 28 production items listed in **`docs/PRODUCTION_CHECKLIST.md`** to be implemented and verified (Redis caching, N+1 fixes, skeleton loader, server-side API keys, rate limiting, job queue, load balancer, automated backup + automatic rollback, debounce, API speed, pagination, Brotli, responsive UI, smooth transitions, Argon2id, RBAC, SQLi protection, secure cookies + session expiry, horizontal scaling, stateless servers, circuit breaker, idempotency, structured logs, request tracing, API timeouts, p95 latency, zero-downtime deploy, timestamps). Track status in that file and keep it up to date.

## Test commands
- Backend: `cd backend && .venv/Scripts/python.exe manage.py test` (Django tests; SQLite in-memory in dev/tests).
- OCR service: `cd ocr-service && .venv/Scripts/python.exe -m unittest discover -s tests`.
- Frontend: `cd frontend && npm run build` (`tsc --noEmit && vite build`).
