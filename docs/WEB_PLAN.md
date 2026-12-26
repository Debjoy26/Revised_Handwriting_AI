# Web plan — React + Django, non-monolithic (active)

> Supersedes the JavaFX desktop flow for new work. Java desktop + `engine/` + `ocr-api/` (Jetty) are frozen as the measurement oracle. New runtime is web-only. No Mirage. An LLM/VLM is allowed only as the last-resort suggestion layer (§2b), never inside Raw OCR.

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
  ocr-service/            Python ORT+cv2 (PP-OCRv6_medium det+rec)
    ocr/pipeline.py       1280/4000, 0.2/0.45/1.4 SLOW, 48x320, 18710, drop 0.5
    app.py                GET /health, POST /ocr
    cli.py                M0 entry
    requirements.txt, Dockerfile
  shared/                 job_schema.json + contract ref (ocr-api/openapi.yaml)
  models/                 small tier (Java oracle, ro mount, untouched)
    medium/               web runtime: det/rec.onnx+yml+checksums (pins 61323801/50c7eaca)
  eval/                   SAME fixtures + cases.tsv (regression gate)
  infra/                  compose.vps.yaml, Caddyfile (API-only), CLOUD.md
  docs/WEB_PLAN.md        this plan
```

Boundaries: `frontend -> backend API only`. `backend -> ocr-service via HTTP/queue only`. `ocr-service` never touches DB/auth. Models read-only.

Deploy split: **backend on Hostinger VPS, frontend on Hostinger cloud.**
VPS: `docker compose -f compose.vps.yaml up -d` (backend + ocr-service, models ro). Cloud: `VITE_API_BASE=https://<vps-api> npm run build` → upload `frontend/dist/`. See `infra/CLOUD.md`.

## 2. What remains same as before

* Models (Java oracle): small `det.onnx 9.8MB + rec.onnx 21MB`, pins `28fe5895 / b8f84f0b`, `checksums.sha256` in `models/` — untouched. Web runtime: medium tier in `models/medium/` (det ≈62MB + rec ≈77MB, pins `61323801 / 50c7eaca`, same 3×48×320 input + 18,710-class CTC contract, DB params identical; `ocr-service` reads `MODELS_DIR=/models/medium`). See `MODEL_MANIFEST.md`.
* Pipeline rules (web runtime): 1280/min, 4000 max, 0.2/0.45/1.4 SLOW, bicubic + rot90≥1.5, 48×320, 18710 (space 18709), drop 0.5, tilt-aware order, EXIF applied, BGR. The Java oracle stays 736/min.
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

## 2b. Engine accuracy plan (staged, eval-gated — web runtime only)

Fixed order; each stage passes the CER/WER gate (`eval/cases.tsv` + the in-app
100–200 consented pages) before the next starts. Never tune on ground truth.
Raw OCR is exactly L1's output — later layers never mutate it, they only feed
suggestion/review lanes.

* **L1 Model + resize** (documented 2026-12-24): PP-OCRv6_medium det+rec in
  `models/medium/` (pins `61323801 / 50c7eaca`), `DET_LIMIT_SIDE` 1280
  (Java oracle stays 736). Download with
  `tools/download-models.sh --tier medium --record` (bare runs keep the small
  tier for the frozen installer flow). Boundary fingerprints + `tools/xcheck`
  re-run at this step; medium `checksums.sha256` recorded via `--record`.
* **L2 Flag, don't drop** (done 2026-12-24): low-`drop 0.5` lines stay in the
  response marked `lowConfidence: true` instead of being discarded. Verified on
  `handwriting-test.jpg`: the dropped `Debjoy.` region reappears (rec 0.184,
  flagged) for the spelling/review lane.
* **L2b Line-split pass** (done 2026-12-24, supersedes "crop upscale" priority):
  DB merges tight adjacent lines into one contour → the line-level recognizer
  gets a paragraph and fails. `db_post.boxes_from_bitmap` now splits tall
  paragraph-shaped boxes by the prob-map row profile (params in `pipeline.py`,
  regression-tested on synthetic bands). Verified: `prose.png` 1 merged box →
  6/12 line bands. NOTE: `samples/images/*.png` are synthetic scribble
  fixtures — meaningless text on them is documented expected behavior, not an
  accuracy result. Real accuracy cases: `handwriting-test.jpg` (medium CER
  0.149 vs small 0.224, same protocol) + the 100–200 consented pages.
* **L4 Beam search** (done 2026-12-24): CTC prefix beam search in `ocr/ctc.py`
  (`REC_BEAM_WIDTH=8`, `REC_BEAM_TOP_K=20`; 0 falls back to greedy). Handles
  both raw-logit and PP-OCRv6's already-softmaxed per-frame probability output;
  the blank class is always forced into the top-k candidate set (18k classes
  can push it out on dense frames). Score = per-frame geometric mean of the
  path probability, DROP_SCORE-compatible. Verified on `handwriting-test.jpg`:
  text identical to greedy, CER 0.149 — beam's gains show on mid-word flips,
  not on this sample; case errors like `ITseLf` are model-side and stay for
  the spelling lane. No dictionary here — spelling/dict rescoring lives in
  `backend/spelling/`.
* **Ops note (2026-12-24):** ORT intra-op threads are set via
  `NBAI_ORT_THREADS` (default `os.cpu_count()`); useful inside CPU-limited
  containers. Medium-tier latency on one dev machine varied 31s→102s for the
  same 8 MP page — re-measure before judging; the single global slot needs a
  realistic worst-case budget.
* **L5 Targeted re-read** (implemented + locally verified 2026-12-25):
  `ocr/htr.py` — TrOCR-base-handwritten (ONNX via `tools/export_trocr_onnx.py`,
  MIT) re-reads `lowConfidence` regions only, bounded by `NBAI_HTR_MAX_LINES`
  (default 8). Enable with `NBAI_HTR=1` after `models/htr/` holds the two
  `.onnx` files (export run; tokenizer files + checksums already committed).
  Results land in `htrText`/`htrScore` region fields — raw text is never
  mutated. **Calibration fix (2026-12-25):** beam/greedy *disagreement* is now
  also a `lowConfidence` trigger — beam's frame-mean score alone reads ~1.0
  even for confidently-wrong lines, which silenced all flagging.
* **L6 LLM/VLM last resort** (implemented 2026-12-24, **off by default** —
  safety/fallback lane): `ocr/llm.py` re-reads flagged regions that got no HTR
  re-read, via Ollama `/api/generate` (temperature 0, strict
  transcribe-exactly prompt, neighbor-line context, bounded
  `NBAI_LLM_MAX_LINES=4`). Enabled by `NBAI_LLM_URL` (+ `NBAI_LLM_MODEL`
  pinned by digest for production); unreachable Ollama never breaks OCR.
  Results land in `llmText` — suggestion lane only, raw text never mutated.
  Needs a bigger VPS tier (8GB+ RAM); optional stack in
  `infra/compose.ollama.yaml`. Third-party hosted LLM APIs are excluded
  (images never leave the infrastructure).
* License gate: `RELEASE_READINESS.md` §2.1 was drafted for the small
  commits; the medium commits need the same confirmation before external
  hosted GO (deploy/RUNBOOK.md step 5).

## 3. Reuse map (old work in webflow)

| Old | New use |
|---|---|
| `models/` pins | `models/` (small) stays the Java oracle; `ocr-service` mounts `models/medium/`. GO gate per §2b. |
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

The backend bundles checksum-verified standard Hunspell dictionaries (`en_US`, `en_GB-ise`, `en_CA`) from the SCOWL-derived English Speller Dictionaries 2026.02.25 release. Files, release hashes and license notices live in `backend/spelling/dictionaries/`; Spylls 0.1.7 provides the pure-Python reader, so the Ubuntu/Docker backend needs no Windows or native spell-checking component. The existing personal dictionary and manual language preference apply to both transcript and region checks. **OCR-confusion layer (2026-12-25):** suggestions now lead with dictionary-valid single-substitution fixes for typical handwriting/OCR confusions (I/l, rn/m, vv/w, u/v, h/b, cl/d) plus case-fold variants (`ITseLf`→`itself`) — garbled tokens stop producing meaningless nearest-neighbour words; only real dictionary words are ever offered.

`POST /api/spelling/region/` checks one selected OCR region and returns suggestions for every flagged word (an empty list is valid for arbitrary OCR text). Region requests use the authenticated `spelling` throttle scope, default `NBAI_SPELLING_QUOTA=60/min`. Selecting a detected region displays all flagged words and their suggestions, with LLM/TrOCR changed words badged first on every matching segment (flagged or not, via exact UTF-16 token-start alignment). A suggestion or custom replacement only builds a corrected preview; raw OCR and stored region text remain immutable, and nothing is auto-replaced.

LLM context suggestions (`llmText`) also appear as per-region segments in the transcript spelling panel. Every "Replace this region in transcript" action replaces that exact region's tracked `[start, end)` span (computed from region order and separator layout, shifted on edits), never a string search or stale caret. The automatic background LLM pass after OCR is ON by default (`NBAI_AUTO_LLM_PASS=0` disables) and covers all meaningful regions regardless of flag status.

**Phase 1 multi-user architecture (implemented after `pre-phase1-stable`):** Postgres 16 is the production database (`DATABASE_URL`); SQLite remains dev/test only. Slow actions (manual Re-read, Re-read ALL, Recognize rect, Add missed region) are **async jobs**: web views validate and enqueue a `Job` row (`jobs.py`), returning `202` + `job_id` in milliseconds; results are read via owner-scoped `GET /api/jobs/<id>/` or batched `POST /api/jobs/status/`. Separate `runworker` pools consume lanes: `worker-fg` (`ocr,rec`) and `worker-llm` (`llm`, manual `priority=10` over background auto `priority=0` individual region jobs with `only_if_missing=True`). Fairness is enforced by per-user round-robin (`LaneTurn`), work-conserving soft per-user caps, priority tiers, and thread-free deduplicated enqueueing. Workers use fixed `ThreadPoolExecutor` concurrency (never unbounded threads), lease heartbeats with stale-lease recovery (`NBAI_JOB_LEASE_SECONDS=180`, max `NBAI_JOB_MAX_ATTEMPTS=2`), and a periodic sweep that re-enqueues any stranded pages. `ocr-service` POST endpoints are sync `def` so inference never blocks uvicorn's event loop. Production services run with `restart: unless-stopped` and memory limits. See `docs/UPGRADE_PHASE1.md` and `docs/ROLLBACK.md`.

## 7. Phases

* **P0 Setup — done:** scaffolds verified (frontend build pass, backend check+migrate pass, ocr health+400 pass).
* **P1 Parity:** real inference in `ocr-service`, print exact, handwriting tracked, PDF-render delta in range. GO/NO-GO.
* **P1b Engine tier (§2b L1):** medium det+rec in `models/medium/`, 1280 limit, fingerprints re-recorded, eval gate re-passed. GO/NO-GO.
* **P2 Backend:** auth + admin + uploads + per-page jobs wired (sidecar → Python).
* **P3 Frontend:** history, 409 stale-save, batch progress, accepted-only CSV/JSON export, deletion.
* **P4 Ship:** 10-PDF test, VPS compose + TLS + backup, cloud dist, push to `Debjoy26/Revised_Handwriting_AI`.

## 8. What dies

JavaFX UI, `install.sh/cmd`, `dist*/package*`, `.deb/.exe`, `container-proof`, `android-proof` runtime claim. History + oracle only.

## 9. Frameworks verified (P0)

Frontend `npm install` (68 pkgs) + `npm run build` (143KB JS). Backend venv Django 5.2 + `check` 0 issues + `migrate` applied. OCR venv FastAPI + `health ok` + empty→400 + `cli.py` runs.
