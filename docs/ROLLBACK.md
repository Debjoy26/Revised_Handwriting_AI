# Version rollback & upgrades (Phase 1)

## Anchors

- **`pre-phase1-stable`** — git tag on commit `3587fb64` (the single-process, SQLite build that was live before Phase 1). Pushed to GitHub.
- Phase 1 itself is split into small commits on `main` so you can roll back to `pre-phase1-stable` or to any intermediate Phase 1 checkpoint (`git tag --list`).

## Why rollback is safe

1. Phase 1's only schema migration (`0008_job_laneturn`) is **purely additive**: it creates `documents_job` and `documents_laneturnturn` tables and **never alters or drops** `Document`, `Page`, `User`, or `PersonalWord` tables/columns.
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

When you deploy with `bash infra/deploy.sh`, rollback is **automatic** if a build, migration, command (`trap ERR`), or post-deploy health gate fails: the script switches back to the previous commit (`OLD_SHA`) and restores its `compose.vps.yaml` (`docker compose up -d --build --remove-orphans`, which removes `lb`/`redis`/workers cleanly when rolling back to `pre-phase1-stable` without deleting volumes). For rolling back from the `lb`-based compose back to `pre-phase1-stable`, `infra/rollback.sh` is `lb`-aware and uses `manage.py export_rollback_data` (excludes `Job`/`LaneTurn`/`IdempotencyRecord` and strips `Document.source_pdf` so old-code `loaddata` succeeds).

## Intermediate rollback (stay on Postgres, revert a single Phase 1 commit)

Because Phase 1 commits are incremental, you can revert one bad commit without touching the DB engine:

```bash
cd /opt/nbai
git log --oneline -8
git revert --no-edit <bad_commit_sha>
docker compose -f infra/compose.vps.yaml --env-file .env up -d --build
```
