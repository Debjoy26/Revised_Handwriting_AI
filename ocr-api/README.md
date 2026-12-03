# Notebook-AI OCR API (private; not deployed)

A headless, versioned HTTP service around the existing OCR engine. One page image in, the engine's **exact raw text** out. The mobile app owns the editable
transcript, spelling suggestions and storage; this service stores nothing (no uploads, transcripts or user data are written to disk).

**Status: local/private verification only.** Nothing is deployed, no image is published, and no real identity provider or user credential exists. Plain HTTP on loopback is
not suitable for remote traffic. The contract is `openapi.yaml` (validated against the implementation: every documented error code is emitted by the code and vice versa).

* `src/main/java/notebookai/api/`: Jetty 12 (ee10 servlet), Jackson-core, Nimbus JOSE+JWT (token validation) and the engine. **The API runtime does not use the desktop image adapter, metadata-extractor or xmpcore**: `ApiImageDecoder` + `ExifOrientation` replace them and are proven bit-for-bit identical to the unmodified desktop adapter by tests (see `deploy/RELEASE_READINESS.md` 2.2). No JavaFX, no recognition logic.
* Separate Gradle build (like `container-proof/` and `android-proof/`); `container-proof/` and its Dockerfile are unchanged and still work.

**Documents:** [`api.md`](api.md) (readable reference) · [`openapi.yaml`](openapi.yaml) (contract) · [`AUTH.md`](AUTH.md) (authentication, key snapshot contract, quotas) · [`THIRD-PARTY-NOTICES.txt`](THIRD-PARTY-NOTICES.txt) · deployment stack and runbook: [`../deploy/RUNBOOK.md`](../deploy/RUNBOOK.md), release record: [`../deploy/RELEASE_READINESS.md`](../deploy/RELEASE_READINESS.md).

## Behavior in one page

| Topic | Behavior |
|---|---|
| Endpoints | `POST /v1/ocr` (bearer), `GET /health/live`, `GET /health/ready` (unauthenticated, minimal) |
| Success | `{"requestId","outcome":"recognized"\|"no_text","rawText"}`; `no_text` exactly when `rawText` is `""` (no trim/normalize); no geometry, scores or timings are public |
| Errors | one shape `{"requestId","error":{"code","message"}}`, including errors raised by the HTTP layer itself (431, bad request line); messages never contain client data |
| Order | bearer (401 / 403 / 503 `auth_keys_stale`) -> readiness (503) -> **per-caller quota (429)** -> media type (415) -> declared Content-Length (413) -> **inference slot** (503 `busy`) -> bounded body read + multipart (400/408/413) -> part rules (400) -> encoded-image inspection (415/413/400) -> decode + recognize |
| Admission | one slot, no waiting queue, taken **before** the body is read; at most one upload body (≤ 6 MiB) is ever held in memory |
| Limits (defaults) | file 5 MiB, body 6 MiB, 2,000,000 px, 4096 px per side; all overridable (below) |
| Format check | magic bytes **and** the ImageIO reader must agree on JPEG/PNG; filename and declared type are ignored. Width/height come from the header; limits are checked before any raster exists (verified: the decoder is never called for rejected images) |
| Body limit | enforced while reading (chunked/no Content-Length and lying Content-Length are both rejected); no disk spooling (`scratch` stays empty; threshold = file limit) |
| Slow upload | a watchdog drops the connection after `NBAI_READ_DEADLINE_MS` (default 20 s); the slot is released; the client sees a reset (408 is only logged); the network idle timeout (10 s) also applies |
| Inference deadline | after `NBAI_INFERENCE_DEADLINE_MS` (30 s) the caller gets 503 `inference_timeout`. **Native inference cannot be cancelled**: the call keeps running and **the slot stays occupied until it returns** (new requests: `busy`). Same for a client that disconnects mid-inference |
| Readiness | 200 only after the models verify and the engine opens. A failed load (missing/altered models) is terminal: readiness 503 `models_unavailable`, OCR 503, **no retry, no fallback**; fix the mount and restart. Liveness never depends on models |
| Shutdown | SIGTERM: stop admitting (`shutting_down`), wait up to `NBAI_SHUTDOWN_GRACE_MS` (60 s) for the running call, then close the engine **only if idle**, then stop HTTP. An in-use engine is never closed; if the grace expires it is deliberately left open and the process exits. In-flight requests finish. Docker's default stop timeout is 10 s: use `docker stop -t 70` if you want the full grace |
| Per-caller quota | `NBAI_QUOTA_REQUESTS` per `NBAI_QUOTA_WINDOW_SECONDS` per authenticated caller (sliding window; one unit = every authenticated attempt on POST /v1/ocr while ready, whatever its outcome); exhaustion -> **`429 quota_exceeded` + `Retry-After`** before the body is read; never reaches the engine. **In memory, single instance, reset on restart, bounded** (`NBAI_QUOTA_MAX_CALLERS`, least-recently-used eviction). Default 30 per 60 s in `jwt` mode, **off** in `staging-token` mode. The defaults are placeholders, not a capacity decision. Busy engine stays `503 busy` |
| Logs | `time req=<id> METHOD route status=<n> ms=<n> code=<code>` only; no headers, token, client filename, OCR text, image bytes or paths (a test captures stdout and asserts this) |
| Auth | `NBAI_AUTH_MODE=staging-token` (default): one development token from a **mounted file** (`NBAI_API_TOKEN_FILE`), >= 24 printable ASCII chars, no default token, refuses to start (exit 2) without it. `NBAI_AUTH_MODE=jwt`: OAuth2 JWT **access** tokens (RS256/ES256, `kid`, `iss`, `aud`, `exp`, `sub`, scope `ocr:recognize`) validated by Nimbus against a **local key snapshot** (no outbound network, no discovery); the staging token is neither read nor accepted. **Snapshot contract:** one file `jwks.json` = `{"keys":[...], "refreshed_at": <Unix seconds>}` replaced atomically by a trusted publisher; changes are detected by **content digest** (never mtime), a valid replacement takes effect as a whole, freshness is the snapshot's own `refreshed_at` (finite, default 7 days; re-reading, touching or restarting never renews it; expired => `503 auth_keys_stale`), invalid/unreadable/future-dated replacements are ignored without extending the deadline. **Production guard:** `NBAI_PRODUCTION=1` (set only by `deploy/compose.prod.yaml`) makes the API refuse to start unless it is in jwt mode with no staging token file mounted and no `NBAI_STAGING` marker. Caller = validated `iss` + `sub` (never a header). Details: `AUTH.md`. Credentials are never in URLs, logs or responses |

## Configuration (environment)

`NBAI_MODELS=/models` · `NBAI_API_TOKEN_FILE` · `NBAI_BIND=0.0.0.0` (inside the container) · `NBAI_PORT=8080` · `NBAI_MAX_FILE_BYTES=5242880` · `NBAI_MAX_BODY_BYTES=6291456` ·
`NBAI_MAX_PIXELS=2000000` · `NBAI_MAX_SIDE=4096` · `NBAI_READ_DEADLINE_MS=20000` · `NBAI_IDLE_TIMEOUT_MS=10000` · `NBAI_INFERENCE_DEADLINE_MS=30000` · `NBAI_SHUTDOWN_GRACE_MS=60000` · `NBAI_SCRATCH_DIR=/tmp/nbai-scratch`.
Auth and quota: `NBAI_AUTH_MODE` (`staging-token`|`jwt`) · `NBAI_JWT_ISSUER` · `NBAI_JWT_AUDIENCE` · `NBAI_JWT_SCOPE=ocr:recognize` · `NBAI_JWT_JWKS_FILE=/etc/nbai/jwks/jwks.json` · `NBAI_JWT_LEEWAY_SECONDS=30` · `NBAI_JWKS_RELOAD_SECONDS=30` · `NBAI_JWKS_MAX_AGE_SECONDS=604800` (**must be > 0**; 0 is refused at startup) · `NBAI_JWKS_FUTURE_SKEW_SECONDS=300` · `NBAI_PRODUCTION` / `NBAI_STAGING` (deployment markers, see the Auth row) · `NBAI_QUOTA_REQUESTS` · `NBAI_QUOTA_WINDOW_SECONDS=60` · `NBAI_QUOTA_MAX_CALLERS=10000`.
Do not raise the pixel limit just to fit a bigger photo (see measurements).

## Commands (Linux/Ubuntu with Docker Engine; repository root; normal user)

Models must already be provisioned and verified (`make models`); nothing here fetches them.

```sh
# 1. unit/HTTP tests (host JDK 21; Gradle 8.14 cannot run on JDK 25, so pin it as the Makefile does)
./gradlew -Dorg.gradle.java.home=/usr/lib/jvm/java-21-openjdk-amd64 -p ocr-api test

# 2. build the image from the current source
docker build -f ocr-api/Dockerfile -t notebook-ai-ocr-api \
  --build-arg SOURCE_REV="$(git rev-parse HEAD)" \
  --build-arg SOURCE_DIRTY="$(test -n "$(git status --porcelain)" && echo yes || echo no)" .

# 3. a throwaway development token in a private directory (placeholder: choose your own; never commit it)
umask 077; mkdir -p "$HOME/.nbai-dev"; python3 -c 'import secrets;print(secrets.token_urlsafe(32))' > "$HOME/.nbai-dev/token"; chmod 444 "$HOME/.nbai-dev/token"
export NBAI_TOKEN="$(cat "$HOME/.nbai-dev/token")"     # for curl only; the container reads the file

# 4. run: loopback-only port, read-only root, no capabilities, models and token mounted read-only
docker run --rm --name nbai-api --read-only --tmpfs /tmp:rw,exec,size=256m --cap-drop ALL --security-opt no-new-privileges --memory 2g \
  -p 127.0.0.1:18080:8080 -v "$PWD/models:/models:ro" -v "$HOME/.nbai-dev/token:/run/secrets/nbai_api_token:ro" notebook-ai-ocr-api

# 4b. jwt mode instead (local test issuer; no staging token, no identity provider): see scripts/jwt-smoke.sh for the full container flags. Production uses deploy/compose.prod.yaml,
#     which is jwt-only and makes the API refuse to start with any staging configuration.

# 5. call it (second terminal)
curl -s http://127.0.0.1:18080/health/ready
curl -sS -H "Authorization: Bearer $NBAI_TOKEN" -F "image=@src/test/resources/fixtures/print-900x500.png" http://127.0.0.1:18080/v1/ocr

# 6. the real-engine HTTP checks and the measurements used below (need curl, python3 + Pillow; they create their own token and containers)
bash ocr-api/scripts/http-smoke.sh              # staging-token mode, 43 PASS expected
bash ocr-api/scripts/jwt-smoke.sh               # jwt mode + key-snapshot contract + quotas with a LOCAL TEST ISSUER/PUBLISHER (test-issuer.py), 64 PASS expected
bash deploy/scripts/prod-config-check.sh        # production/staging configuration rendering and the startup guard (nothing is started publicly), 23 PASS expected
bash ocr-api/scripts/measure.sh                # MEM=1g N_BIG=8 bash ... for the tighter cap
```

**`/tmp` must be executable and size-bounded.** ONNX Runtime extracts and loads a native library from the temp directory; Docker's `--tmpfs` is `noexec` by default and the load then fails
(`UnsatisfiedLinkError ... failed to map segment`, seen in Phase 1). `--tmpfs /tmp:rw,exec,size=256m` is the narrowest setting verified; the root filesystem stays read-only and all capabilities are dropped.
The published port is bound to `127.0.0.1` only.

Windows (Docker Desktop, Linux containers, WSL 2): the same commands from a WSL shell. **Not executed.**

## Mobile integration note

Nothing is deployed and production authentication is not approved or live. The app uploads the selected page image to the hosted API (so OCR needs connectivity), receives the **exact Raw OCR**, and keeps the editable reviewed text separate.

* `POST /v1/ocr`, `multipart/form-data`, one file part named exactly `image` (JPEG or PNG), header `Authorization: Bearer <access token>`. Send the original photo; do not pre-shrink to dodge limits silently: show a clear message if the app resizes. Keep photos within 4096 px per side and 2 MP.
* **Authentication.** Production design (pending approval of an identity provider): OAuth2 **access tokens** from Authorization Code + PKCE in the system browser; the app is a public client with no secret and never holds a shared key. Private staging (named testers only): a shared staging token, never in the APK. See `AUTH.md`.
* **Statuses:**
  * `200` `recognized`: show `rawText` as read-only **Raw OCR** and copy it into the separate editable **Transcript** (the API never returns corrected text; edits must not overwrite the raw text). `no_text` is a normal 200: tell the user and offer a retake.
  * `401`: access token missing or invalid (expired, wrong audience/issuer, bad signature): follow the sign-in or refresh flow, then retry once.
  * `403` `insufficient_scope`: valid token without the required permission: do not retry unchanged.
  * `429` `quota_exceeded`: this caller's quota is exhausted: honor `Retry-After`, show a clear message, never loop. It is not an engine-busy signal.
  * `503` `busy` / `inference_timeout`: the single OCR slot is in use: bounded backoff (wait `Retry-After` plus jitter, a few attempts, then "busy, try again").
  * `503` `auth_keys_stale`: server-side key availability problem: do **not** refresh or re-issue the user's token to fix it; show "temporarily unavailable" and retry much later. `not_ready`, `models_unavailable`, `shutting_down` are likewise server-side.
  * `413` (`file_too_large`, `image_dimensions_exceeded`, `image_pixels_exceeded`, or the proxy's `request_too_large`): the image must change before any retry.
  * A dropped connection (slow upload cut off, or a restart): retry once after a short delay, then report an error. A non-JSON error body comes from the proxy.

## Test matrix (all against the final sources)

| # | Area | Evidence | Result |
|---|---|---|---|
| 1 | Image build; non-root; readiness with models; OCR unavailable with missing/altered models | `http-smoke.sh` sections 1, 4 (altered = disposable copy, retained models untouched) | PASS |
| 2 | Authorized print fixture over HTTP, `rawText` equals expected text exactly | `http-smoke.sh` section 1 (compared in-script; transcript not printed) | PASS |
| 3 | no_text; whitespace/newline/Unicode round trip | `ApiServerTest` with fake engine (`""`, `" \n"`, CRLF, U+2028, emoji, quotes) | PASS |
| 4 | 401 (none, wrong, Basic), 400 (missing/duplicate/unexpected/malformed/corrupt), 415, 405, size rejections | `ApiServerTest` (32 tests incl. jwt/quota over HTTP; 60 in the module) and `http-smoke.sh` | PASS |
| 5 | Body limit without Content-Length and with a lying one; small PNG over the pixel limit; rejected inputs never reach decode or engine | `ApiServerTest` (decoder and engine call counters = 0) and `http-smoke.sh` (3000x3000 PNG, 5000x200 PNG, 8 MiB chunked) | PASS |
| 6 | Overlap: busy without engine call, recovery; client disconnect and response deadline keep the slot; never two native calls | `ApiServerTest` (max concurrency = 1) and `http-smoke.sh` section 2 (real engine) | PASS |
| 7 | Shutdown rejects new work, never closes an in-use engine, in-flight request completes; restart restores readiness | `ApiServerTest` (incl. grace expiry), `http-smoke.sh` section 3 (SIGTERM, real container) | PASS |
| 8 | Phase 1 proof still builds and runs after the shared `.dockerignore` change | rebuilt `container-proof` image, full proof: `RESULT PASS (pass=13 fail=0 not-run=2)` | PASS |
| 9 | jwt mode: signature, issuer, audience, expiry/leeway, scope (403), alg none, HS256 confusion, no/unknown kid, ID-token-like, wrong `typ`; key rotation, broken key file keeps last good, stale-key 503, fail-closed startup | `JwtAuthTest` (15, incl. the key-snapshot contract), `ProductionGuardTest` (3), `ApiServerTest` (jwt over HTTP), `jwt-smoke.sh` (64 checks) | PASS |
| 10 | Per-caller quota: 429 + Retry-After, caller isolation, recovery, concurrency (exactly the quota passes), bounded state, rejected work never reaches decode/engine, quota distinct from busy | `QuotaTest` (4), `ApiServerTest`, `jwt-smoke.sh` | PASS |
| 11 | API decoder (no metadata-extractor/xmpcore) equals the desktop adapter bit for bit: EXIF 1-8 both byte orders, PNG eXIf, odd values, alpha/gray, public fixtures, real EXIF photo; 3000 damaged inputs never throw | `ImageParityTest` (6) | PASS |
| 12 | Key snapshot: same-mtime and same-size atomic replacement retires a key (also through the container's read-only directory mount); whole-snapshot replacement, nothing merged back; freshness only from `refreshed_at` (touch, identical rewrite, restart do not renew; refresh with unchanged keys does); invalid/unreadable/future-dated replacements ignored without extending the deadline; expired => 503 `auth_keys_stale`, fresh publication restores service; startup fails closed (no snapshot, MAX_AGE 0, no `refreshed_at`) | `JwtAuthTest`, `jwt-smoke.sh` sections 1, 4, 5 | PASS |
| 13 | Production is jwt-only: supported file renders and starts; each required variable refused when missing; production + staging overlay / staging file (both orders) / staging-mode override / both overlays refused by the API at startup | `ProductionGuardTest`, `deploy/scripts/prod-config-check.sh` (23 checks; Compose render + `docker run` with the rendered env) | PASS |
| 14 | Real Docker Compose (local): staging-token overlay (exact fixture, 401, proxy vs API 413s, busy 503, shutdown/restart, missing/altered models) and jwt overlay (401/403, 429, key rotation incl. same-mtime retirement) | `deploy/scripts/compose-check.sh` (44), `compose-jwt-check.sh` (26) | PASS |
| - | Fail-closed startup (no token file -> exit 2); token/filename absent from logs; no upload on disk | `http-smoke.sh` section 5, `ApiServerTest` | PASS |
| - | ARM64, Windows/WSL 2, Hostinger VPS, concurrent clients > 2, real phone photos, 12 MP photos, slow-network clients, load/soak | | **NOT RUN** |

## Measurements (local, single samples; not a validated VPS sizing)

Final image `sha256:ef2271bec13e4bebdc13bc12b9a3667dbb97f61ee21776b0ae6a8e29942c6b9a`, linux/amd64, Docker Engine 28.5.2, 5 CPUs, cgroup v2. Built from `aa76448...` with a **dirty tree** (Phase 1 and Phase 2 files are uncommitted: the image is not reproducible from the HEAD SHA alone).
Method: `scripts/measure.sh`; a **fresh container per scenario** (the cgroup `memory.peak` is cumulative over a container's lifetime), `--memory 2g`; latency is client `curl` wall time (upload + decode + inference + response) and the server's own `ms=` log field; requests are sequential in the same container.

| Scenario | Dimensions | n | First | Min / median / max (client ms) | Container memory.peak |
|---|---|---|---|---|---|
| idle, 10 s after ready | | | | | 190 MiB |
| repeated print fixture | 900x500 (450,000 px) | 20 | 670 ms | 283 / 340 / 670 | 630 MiB (current 621) |
| generated near-limit image (print fixture on a white canvas, PNG 35 KB) | 1600x1250 (2,000,000 px) | 5 | 953 ms | 670 / 724 / 953 | 896 MiB |
| same near-limit image, `--memory 1g` (earlier image, only the HTTP error handler differed) | 1600x1250 | 8 | 975 ms | 639 / 749 / 975 | 931 MiB of 1024 (no OOM kill) |

Reading: the first call in a container is the slowest (warm-up). Peak memory rises mostly from native ONNX Runtime allocations, not the Java heap (default JVM max heap in a 2 GiB container is 512 MiB). The 2,000,000-pixel budget keeps the peak below 1 GiB in these samples versus about 1.8 GiB for the 7.2 MP image in Phase 1, which is why that image is rejected rather than accommodated. **1 GiB leaves about 9% headroom at the pixel limit: do not treat 1 GiB as enough; 2 GiB is the smallest budget these numbers do not contradict, and still needs confirmation on the real VPS (architecture, CPU and RAM unknown).**

## Deployment inputs still open (nothing deployed)

VPS architecture (assumed amd64; ARM64 would need its own build and test) and RAM; pinned image digest and platform; model provisioning on the host (verified read-only mount, no baking); TLS (terminated by the proxy; the API itself speaks plain HTTP); identity provider selection and the real key-publishing job (the API side, JWT validation and the snapshot contract, is implemented and locally verified); production quota values and abuse controls beyond the per-caller quota;
Compose resource limits (memory with headroom, CPU, restart policy, `stop_grace_period` ≥ the shutdown grace); log retention; rollback plan (previous image digest + same models); trimming the ONNX Runtime jar to one platform (the image carries all desktop natives); an engine-concurrency decision (one slot today; more needs measured memory per slot).

**Hosted model permission is unresolved.** The model-redistribution evidence is still `partial` in `packaging/licensing-status.json`, the notice obligations for hosted use of the models and third-party components have not been reviewed, and no legal review was performed. This private verification is not approval for a public rollout.
