# Version rollback & upgrades (Phase 1)

## Anchors

- **`pre-phase1-stable`** — git tag on commit `3587fb64` (the single-process, SQLite build that was live before Phase 1). Pushed to GitHub.
- Phase 1 itself is split into small commits on `main` so you can roll back to `pre-phase1-stable` or to any intermediate Phase 1 checkpoint (`git tag --list`).

## Why rollback is safe

1. Phase 1+ production migrations (`0008_job_laneturn` — creates `Job`/`LaneTurn` tables; `0009_phase1_prod_hardening` — **adds nullable `source_pdf`**, `not_before`, and `IdempotencyRecord` table; `0010_postgres_rls` — Postgres RLS role & policies) are **expand-only / additive**. None drops or renames a pre-Phase-1 column. Region ignore metadata (`regions[idx]["ignored"]`) lives inside the existing `regions` JSON dict, which old code ignores safely (`makemigrations --check` clean — no migration needed). `export_rollback_data` uses a strict `0007` field whitelist (excluding `source_pdf` and Phase-1-only tables) so old SQLite `loaddata` never sees newer columns.
2. `infra/rollback.sh` **backs up before touching anything**:
   - `.env` copy
   - full Postgres `pg_dump` (`postgres.sql.gz`) + Django JSON export (`export.json`, excluding Phase-1-only tables)
   - writes to a **new** timestamped SQLite file (`/data/rollback-YYYYMMDD-HHMMSS.sqlite3`) — your old `/data/db.sqlite3` is never overwritten.
3. `--remove-orphans` stops Phase-1 worker/db containers so they can't keep consuming jobs after rollback. **Docker volumes (`pgdata`, `webdata`, `ollama`) are never deleted** (we never run `down -v`).

## One-command rollback on the VPS

From `/opt/nbai`:

```bash
bash infra/rollback.sh                         # interactive confirmation
# or non-interactive:
bash infra/rollback.sh pre-phase1-stable --yes
```

This:
1. Backs up Postgres and `.env` to `/var/backups/nbai-rollback-<timestamp>/`.
2. `git checkout -B rollback-work pre-phase1-stable` (branch `main` is untouched).
3. Rebuilds `backend` + `ocr-service` from that tag's `infra/compose.vps.yaml` and removes orphaned Phase-1 workers.
4. Exports current Postgres rows (excluding `Job` / `LaneTurn`), writes a fresh SQLite DB in `/data`, runs `migrate` + `loaddata` (preserving all users, documents, edits, and new regions added after upgrade), and points `.env` `DATABASE_URL` at it.

### Check the app after rollback
- Open the site (hard refresh `Ctrl+Shift+R`).
- Confirm login, documents list, page images, and transcripts load.
- `pre-phase1-stable` expects frontend API calls `POST /regions/<idx>/reread/` (200 synchronous) and `/regions/add/` — so also re-upload the **pre-Phase-1 frontend `dist`** if you had uploaded a Phase-1 `dist`! The pre-Phase-1 `dist` is not stored in git (`dist/` is gitignored); rebuild it locally from the tag and `scp`:

On your Windows PC (PowerShell) to restore the matching pre-Phase-1 frontend:
```powershell
git clone --branch pre-phase1-stable --depth 1 https://github.com/Debjoy26/Revised_Handwriting_AI.git $env:TEMP\nbai-pre-p1
cd $env:TEMP\nbai-pre-p1\frontend
npm ci; npm run build
scp -r dist/* root@189.31.45.199:/var/www/handwriting/dist/
```

## Rolling forward again after a rollback

On VPS:
```bash
cd /opt/nbai
git checkout main
git pull
# Restore .env backup taken before rollback (or ensure POSTGRES_PASSWORD is present and
# remove the DATABASE_URL=sqlite line that rollback appended):
cp /var/backups/nbai-rollback-<timestamp>/env .env
# Start Postgres and migrate before starting web/workers:
docker compose -f infra/compose.vps.yaml --env-file .env up -d db
docker compose -f infra/compose.vps.yaml --env-file .env run --rm migrate
docker compose -f infra/compose.vps.yaml --env-file .env up -d --build
```

## Automatic rollback via deploy script

When you deploy with `bash infra/deploy.sh`, rollback is **automatic** if a build, migration, command (`trap ERR`), or post-deploy health gate fails. Current behavior (2026-12-28): the script switches back to `OLD_SHA` and previous `compose.vps.yaml`, **re-tags the image IDs pinned before build** back onto their compose image refs, and runs **`up -d --no-build --remove-orphans`** (fast rollback in seconds — **no image rebuild** — followed by graceful `lb` reload). It **leaves Postgres untouched by default** so rows users wrote during deploy are not wiped; set `NBAI_AUTO_RESTORE_DB=1` only if you intentionally want the pre-deploy `pg.dump` restored (wipes post-backup DB changes).
For rolling back from the `lb`-based compose all the way to `pre-phase1-stable`, use `infra/rollback.sh` (`lb`-aware) and restore the matching frontend `dist` (see above) — not `deploy.sh` alone, because `pre-phase1-stable` expects a different frontend protocol and SQLite `DATABASE_URL`.

## Intermediate rollback (stay on Postgres, go back to a known-good commit)

**Do NOT run raw `docker compose up -d --build` manually** — it recreates both web replicas together and skips pre-deploy backup/auto-rollback. Use `infra/deploy.sh` with the known-good commit SHA (it takes a pre-deploy DB backup, builds while live, rolls web replicas one at a time, and auto-rolls back on health-gate failure):

```bash
cd /opt/nbai
git log --oneline -10 origin/main
bash infra/deploy.sh <good_commit_sha>
```

Or to permanently fix `main` with a revert commit (on your PC, with commit/push approval):
1. `git revert --no-edit <bad_commit_sha>`, run full tests, push to `main`.
2. On VPS run `bash infra/deploy.sh` (deploys fixed `origin/main`).
