# Web plan — React + Django, non-monolithic (active)

> Supersedes the JavaFX desktop flow for new work. Java desktop + `engine/` + `ocr-api/` (Jetty) are frozen as the measurement oracle. New runtime is web-only. No Ollama, no Mirage.

## 1. Final structure

```
Revised_Handwriting_AI/
  frontend/               React+TS Vite (Hostinger cloud static)
    src/                  App.tsx (upload+poll), api.ts (VITE_API_BASE), main.tsx
    index.html, vite.config.ts, tsconfig.json, package.json, .env.example
  backend/                Django+DRF (Hostinger VPS)
    config/               settings.py (argon2, CORS/CSRF split, caps), urls.py
    accounts/             models.py (Profile+tenant), apps.py, migrations/
    documents/            models.py (Document/Page), views.py (PDF+images),
                          urls.py, admin.py (superuser all, raw readonly)
    manage.py, requirements.txt, Dockerfile, .env.example
  ocr-service/            Python ORT+cv2 (PP-OCRv6_small candidate)
    ocr/pipeline.py       736/4000, 0.2/0.45/1.4 SLOW, 48x320, 18710, drop 0.5
    app.py                GET /health, POST /ocr
    cli.py                M0 entry
    requirements.txt, Dockerfile
  shared/                 job_schema.json + contract ref (ocr-api/openapi.yaml)
  models/                 SAME det/rec.onnx+yml+checksums (ro mount, untouched)
  eval/                   SAME fixtures + cases.tsv (regression gate)
  infra/                  compose.vps.yaml, Caddyfile (API-only), CLOUD.md
  docs/WEB_PLAN.md        this plan
```

Boundaries: `frontend -> backend API only`. `backend -> ocr-service via HTTP/queue only`. `ocr-service` never touches DB/auth. Models read-only.

Deploy split: **backend on Hostinger VPS, frontend on Hostinger cloud.**
VPS: `docker compose -f compose.vps.yaml up -d` (backend + ocr-service, models ro). Cloud: `VITE_API_BASE=https://<vps-api> npm run build` → upload `frontend/dist/`. See `infra/CLOUD.md`.

## 2. What remains same as before

* Models: `det.onnx 9.8MB + rec.onnx 21MB`, pins `28fe5895 / b8f84f0b`, `checksums.sha256`. No retrain.
* Pipeline rules: 736/min, 4000 max, 0.2/0.45/1.4 SLOW, bicubic + rot90≥1.5, 48×320, 18710 (space 18709), drop 0.5, tilt-aware order, EXIF applied, BGR.
* Truth rules: Raw immutable, Edited separate, recognized-empty vs unrecognized distinct, no auto-correct, accepted-only export.
* Contracts: `recognized/no_text/busy/413` semantics; image 5 MiB / 8192 px side / 30 MP pre-decode header check.
* Concurrency: one global OCR slot (DB claim + 10-min lease); extra runs wait, stale claims stolen.
* Upload quotas: auth 10/min, uploads 60/hour (env-overridable `NBAI_AUTH_QUOTA`/`NBAI_UPLOAD_QUOTA`). OCR quota: 30/min per user shared across uploads + targeted re-reads (`NBAI_OCR_QUOTA`), 429 with `Retry-After` (frontend surfaces "Quota exceeded — retry in Ns"); GETs/polling/export never throttled. Occupied engine is a different state (processing on poll), not a quota error. Selected-region spelling has a separate authenticated 60/min limit (`NBAI_SPELLING_QUOTA`).
* Tests: `backend/manage.py test` (auth/spelling/upload/prep/export/throttle/recognize/identity), `ocr-service: python -m unittest discover -s tests` (pure-function).
* Load budget (measured 2026-12): frontend `dist/assets` JS ~175 kB single chunk (no split needed yet); re-check if it passes 250 kB.
* Link audit (2026-12): every `api.ts` path resolves to a backend route; every hash route (`#/`, `#/forgot`, `#/reset`, `#/privacy`, `#/terms`, unknown → not-found) handled in `App.parseHash`; cloud hosts need the SPA fallback (all paths → `index.html`), noted in `docs/DEPLOY.md`.
* Eval: `print-900x500` exact, `handwriting-test.jpg` regression, CER/WER method, `tools/xcheck/` oracle.
* In-app evaluation: type the ground truth per page (`expected_text`), open
  Evaluate accuracy for per-page CER/WER, aggregate, and worst page. Scores raw
  OCR only. Collect 100-200 consented pages this way before judging any
  pipeline or model change (GO/NO-GO); never tune on ground truth.
* Old Java tree frozen on disk as oracle — nothing deleted.

## 3. Reuse map (old work in webflow)

| Old | New use |
|---|---|
| `models/` pins | Mounted unchanged into `ocr-service`. Candidate until P1 GO. |
| `engine/` + `docs/ENGINE.md §2` | Ported 1:1 to `ocr-service/ocr/`. Parity vs `boundary-baseline-public.txt` required. Day-1 bridge: Java `OcrEngine` as sidecar until Python parity passes. |
| `.nbai` `ProjectData/PageData` | `Document/Page` tables. Same states. |
| `ocr-api/openapi.yaml` | Internal `backend <-> ocr-service` codes. Frontend uses `/api/documents/` with same semantics. |
| `eval/` + CER/WER | Regression gate incl. PDF-rendered delta. |
| English spelling | Active in `backend/spelling/`: standard SCOWL-derived Hunspell 2026.02.25 `en-US/GB/CA`, with transcript and selected-OCR-region suggestions. `ocr-service/` never depends on it. |

## 4. Auth (simple)

Users: `username + password` (argon2; validators: similarity, 8+ chars, common/numeric lists, **strength meter score ≥ Good** — length + character variety, no fixed 12-char rule), unique email at signup, session cookie. Signup requires accepting Privacy + Terms (timestamp stored); the account stays **inactive until the emailed verification link is used** — login before that is 403, and reset/verify tokens use separate signing keys so they can't be interchanged. Superuser `createsuperuser` sees all in `/admin/` (Document/Page, raw readonly, plus the append-only audit log). App scoped by `tenant_id`; admin bypass audited. No invites/OIDC/TOTP in v1.

Forgot password: email link (decision, not SMS — no phone provider needed).
`POST /api/password/reset/` always 200s (no account enumeration); valid
accounts get a single-use token link `FRONTEND_URL/#/reset?uid&token`.
`POST /api/password/reset/confirm/` checks the token + new password strength.
Dev prints mail to console; prod needs `EMAIL_*` SMTP env — **provider choice
is still OPEN** (SPF/DKIM/DMARC required when chosen).

## 5. Uploads: whole PDF + multiple pages

Frontend multi-image + one PDF picker. Bad files are skipped with a reason, never fatal to the batch. Backend magic sniff + header dims first. Caps v1: image 15 MiB (`NBAI_MAX_IMAGE_BYTES`), absurdity guard 100 MP (`NBAI_MAX_PIXELS`); JPEG/PNG/HEIC accepted (phone HEIC converted to JPEG on ingest). Pages are normalized to a working size (longest side 4096, `NBAI_MAX_WORKING_SIDE`) — the detector never sees more, so nothing readable is lost. PDF 32 MiB / 50 pages. PDF via `PyMuPDF` render (72–300 DPI, capped so a page is ≤ ~8 MP), reject encrypted/JS/embedded/launch-action. One page = one OCR job. Private storage, never public.

## 6. Jobs + API + UI

v1 DB-polled thread (no Celery). `Document(processing/ready/failed) -> Page(queued/recognized/no_text/failed, raw_text)`. Upload returns `processing`; poll `GET /api/documents/:id/`.
Endpoints: `POST /api/signup|login|logout`, `POST /api/documents/`, `GET /api/documents/`, `GET /api/documents/:id/`, `PATCH /api/pages/:id/` (edited_text only).
`ocr-service`: `GET /health`, `POST /ocr`. Single slot, `503 busy`.
UI: Login/Signup, Upload, Document (images + Raw readonly + Edited + combined copy + per-page prep tools), `/admin/`.

## 6b. Image preparation (per page, mirrors desktop WorkingImage)

Turns (90° L/R) → straighten (±10° bicubic, white fill) → crop, rebuilt from the
stored original on every read. A turn/straighten clears any crop; any prep change
clears that page's raw text and re-queues OCR (409 + explicit confirm when the
page has edits; edits themselves are preserved). Rapid prep changes are safe:
`Page.prep_rev` bumps per change, `Page.ocr_rev` records what was processed,
and stale results are discarded instead of last-writer-wins (web JobTicket).

## 6c. Spelling assistance

The backend bundles checksum-verified standard Hunspell dictionaries (`en_US`, `en_GB-ise`, `en_CA`) from the SCOWL-derived English Speller Dictionaries 2026.02.25 release. Files, release hashes and license notices live in `backend/spelling/dictionaries/`; Spylls 0.1.7 provides the pure-Python reader, so the Ubuntu/Docker backend needs no Windows or native spell-checking component. The existing personal dictionary and manual language preference apply to both transcript and region checks.

`POST /api/spelling/region/` checks one selected OCR region and returns suggestions for every flagged word (an empty list is valid for arbitrary OCR text). Region requests use the authenticated `spelling` throttle scope, default `NBAI_SPELLING_QUOTA=60/min`. Selecting a detected region displays all flagged words and their suggestions. A suggestion or custom replacement only builds a corrected preview that can be copied or inserted at the transcript caret; raw OCR and stored region text remain immutable, and nothing is auto-replaced.

## 7. Phases

* **P0 Setup — done:** scaffolds verified (frontend build pass, backend check+migrate pass, ocr health+400 pass).
* **P1 Parity:** real inference in `ocr-service`, print exact, handwriting tracked, PDF-render delta in range. GO/NO-GO.
* **P2 Backend:** auth + admin + uploads + per-page jobs wired (sidecar → Python).
* **P3 Frontend:** history, 409 stale-save, batch progress, accepted-only CSV/JSON export, deletion.
* **P4 Ship:** 10-PDF test, VPS compose + TLS + backup, cloud dist, push to `Debjoy26/Revised_Handwriting_AI`.

## 8. What dies

JavaFX UI, `install.sh/cmd`, `dist*/package*`, `.deb/.exe`, `container-proof`, `android-proof` runtime claim. History + oracle only.

## 9. Frameworks verified (P0)

Frontend `npm install` (68 pkgs) + `npm run build` (143KB JS). Backend venv Django 5.2 + `check` 0 issues + `migrate` applied. OCR venv FastAPI + `health ok` + empty→400 + `cli.py` runs.
