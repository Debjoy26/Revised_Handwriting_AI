# Notebook-AI OCR API reference

Not deployed: a private build verified locally (plain HTTP on `127.0.0.1`; TLS is terminated by the reverse proxy in front of it). Machine-readable contract: `openapi.yaml`. Setup and commands: `README.md`. Authentication design: `AUTH.md`.
The API takes one page image and returns the OCR engine's exact raw text. It stores nothing and does no spelling correction.

**Base URL (local test):** `http://127.0.0.1:18080`. Behind the proxy the future base URL is `https://<NBAI_DOMAIN>` (placeholder; only `POST /v1/ocr` is exposed there, not `/health/*`).

## Endpoints at a glance

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/v1/ocr` | Bearer token | Recognize one page image, return raw text |
| GET | `/health/live` | none | Is the HTTP process up (never runs OCR) |
| GET | `/health/ready` | none | Are the verified models loaded and the engine open |

Any other path returns `404` with code `not_found`. Wrong methods return `405` (`Allow` header set).
`429` means the authenticated caller's quota is used up (when the quota is enabled); a busy engine is always `503 busy`.

---

## POST /v1/ocr

Recognize one page image.

**Authentication:** header `Authorization: Bearer <token>`. `staging-token` mode: one shared development token from a mounted file (private staging for named testers only). `jwt` mode (the only mode production accepts): an OAuth2 JWT **access token**, not an ID token (RS256/ES256, with `kid`, `iss`, `aud` = this API, `exp`, `sub`, scope `ocr:recognize`), validated against a local key snapshot `{keys, refreshed_at}`; production approval and the identity provider are still open. Never put a credential in a URL.

**Request:** `Content-Type: multipart/form-data` with **exactly one** file part named `image`.

| Rule | Value (defaults, configurable) |
|---|---|
| Formats | JPEG or PNG, checked from the file content (not the file name or declared type) |
| Max file size | 5 MiB |
| Max request body | 6 MiB (enforced while reading, even without `Content-Length`) |
| Max pixels | 2,000,000 decoded pixels |
| Max width or height | 4096 px each |
| Parts | exactly one, a file part named `image`; duplicates or extra parts are rejected |
| EXIF orientation | applied by the API's own decoder (JPEG APP1 / PNG `eXIf` Orientation tag, parity-tested against the desktop adapter) |

**Success: `200`**

```json
{ "requestId": "req_3f2a9c1e5b7d4e0f8a6b2c4d6e8f0a1b", "outcome": "recognized", "rawText": "Hello world 123\nPack my box 456" }
```

| Field | Meaning |
|---|---|
| `requestId` | server-generated id (also the `X-Request-Id` header) |
| `outcome` | `recognized`, or `no_text` when `rawText` is exactly the empty string |
| `rawText` | exact engine output: line endings, whitespace and Unicode preserved, never trimmed |

No geometry, confidence scores or timings are returned.

**Errors** use one shape (also for errors raised by the HTTP layer):

```json
{ "requestId": "req_...", "error": { "code": "busy", "message": "Another page is being recognized; retry shortly." } }
```

| Status | `error.code` | When | Retry? |
|---|---|---|---|
| 400 | `invalid_parts` | no `image` part, wrong field name, duplicate or extra parts, not a file part | no, fix the request |
| 400 | `empty_image` | the `image` part is empty | no |
| 400 | `malformed_multipart` | body is not valid multipart | no |
| 400 | `image_unreadable` | JPEG/PNG signature but unreadable or corrupt content | no |
| 401 | `unauthorized` | missing or invalid token (jwt: bad signature, issuer, audience, expiry, algorithm, kid, or an ID token); response has `WWW-Authenticate: Bearer realm="notebook-ai"` (adds `error="invalid_token"` when a token was sent); the reason is never revealed | follow the sign-in/refresh flow, then once |
| 403 | `insufficient_scope` | jwt mode: valid token without the `ocr:recognize` scope; `WWW-Authenticate` carries `error="insufficient_scope"` | no, re-authenticate with the right scope |
| 405 | `method_not_allowed` | method other than POST | no |
| 408 | `request_timeout` | upload too slow (read deadline 20 s). The connection is normally just dropped; the status is only logged | once |
| 413 | `request_too_large` | declared or actual body over 6 MiB | no |
| 413 | `file_too_large` | image file over 5 MiB | no |
| 413 | `image_dimensions_exceeded` | width or height over 4096 px | no |
| 413 | `image_pixels_exceeded` | more than 2,000,000 pixels (checked from the header, before decoding) | no |
| 415 | `unsupported_media_type` | request is not `multipart/form-data` | no |
| 415 | `unsupported_image_format` | content is not JPEG or PNG | no |
| 429 | `quota_exceeded` | this caller's quota (requests per window) is used up; `Retry-After` = seconds until a unit frees; checked before the body is read, never reaches the engine | **yes, after `Retry-After`**, no loop |
| 500 | `internal_error` / `recognition_failed` | unexpected failure; message is generic, no internals | maybe once |
| 503 | `busy` | the single inference slot is in use (`Retry-After: 2`) | **yes**, with a cap |
| 503 | `inference_timeout` | response deadline (30 s) passed; the engine call keeps running and the slot stays busy (`Retry-After: 5`) | yes, with a cap |
| 503 | `not_ready` | models still loading (`Retry-After: 5`) | yes, shortly |
| 503 | `models_unavailable` | models missing or altered; OCR stays down until the server is restarted with valid models (`Retry-After: 60`) | no, report unavailable |
| 503 | `auth_keys_stale` | jwt mode: the key snapshot's `refreshed_at` is older than the freshness limit (or the clock is implausible); a server-side key-availability problem the operator must fix by publishing a fresh snapshot; **do not refresh the user's token** (`Retry-After: 60`) | later, report unavailable |
| 503 | `shutting_down` | server is stopping (`Retry-After: 5`) | later |

Protocol-level errors (for example `431 request_headers_too_large`, `400 bad_request`, `414 uri_too_long`) use the same JSON shape.
Error responses to uploads close the connection.

**Behavior worth knowing**
- Only **one** image is recognized at a time and there is no waiting queue: a second request while one is running gets `503 busy` immediately.
- If the caller disconnects or the response deadline passes during recognition, the engine call is **not** cancelled; the slot stays busy until it finishes.
- Checks run cheapest first: token, readiness, **quota**, media type, declared size, slot, then body reading, part rules, image inspection, decode and recognition. Rejected inputs never reach the engine.
- Nothing is written to disk. Logs hold only request id, route, status, time and error code, plus (jwt mode) a short server-side `reason` category and a pseudonymous `caller=<8 hex>` label; never tokens, subjects, key ids, file names or OCR text.

**Example**

```sh
curl -sS -H "Authorization: Bearer $TOKEN" \   # an access token (jwt mode) or, for private staging only, the staging token
  -F "image=@src/test/resources/fixtures/print-900x500.png" \
  http://127.0.0.1:18080/v1/ocr
```

---

## GET /health/live

Liveness. Answers as soon as the HTTP server is up; never runs OCR and does not depend on the models.

`200` → `{"status":"alive"}`

## GET /health/ready

Readiness. `200` only after the model checksums verified and the engine session opened. An occupied inference slot does **not** make the service unready.
No paths, credentials or traces are ever included.

| Status | Body | Meaning |
|---|---|---|
| 200 | `{"status":"ready"}` | OCR available |
| 503 | `{"status":"not_ready","reason":"initializing"}` | models are loading |
| 503 | `{"status":"not_ready","reason":"models_unavailable"}` | models missing or altered (terminal until restart; no retry, no fallback) |
| 503 | `{"status":"not_ready","reason":"shutting_down"}` | server is stopping |

---

## Server configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `NBAI_MODELS` | `/models` | verified models directory (mounted read-only) |
| `NBAI_AUTH_MODE` | `staging-token` | `staging-token` or `jwt` (see AUTH.md) |
| `NBAI_JWT_ISSUER`, `NBAI_JWT_AUDIENCE`, `NBAI_JWT_SCOPE` | -, -, `ocr:recognize` | jwt mode (issuer and audience required; startup fails closed without them) |
| `NBAI_JWT_JWKS_FILE` | `/etc/nbai/jwks/jwks.json` | local key snapshot `{keys, refreshed_at}` (no outbound network); reloaded when its content digest changes |
| `NBAI_JWT_LEEWAY_SECONDS`, `NBAI_JWKS_RELOAD_SECONDS`, `NBAI_JWKS_MAX_AGE_SECONDS`, `NBAI_JWKS_FUTURE_SKEW_SECONDS` | 30, 30, 604800, 300 | token clock allowance; snapshot re-read interval (content digest); snapshot freshness limit (**must be > 0**); allowed `refreshed_at` skew |
| `NBAI_PRODUCTION`, `NBAI_STAGING` | unset | deployment markers set by `deploy/compose.prod.yaml` / `compose.staging.yaml`; production refuses to start unless jwt-only (see AUTH.md) |
| `NBAI_QUOTA_REQUESTS`, `NBAI_QUOTA_WINDOW_SECONDS`, `NBAI_QUOTA_MAX_CALLERS` | 30 in jwt mode / 0 (off) in staging mode, 60, 10000 | per-caller quota (in memory, single instance, reset on restart) |
| `NBAI_API_TOKEN_FILE` | `/run/secrets/nbai_api_token` | staging-token mode only: file holding the shared token (24+ printable ASCII characters; the server refuses to start without it). In production this file must NOT be mounted: the API refuses to start if it is |
| `NBAI_BIND`, `NBAI_PORT` | `0.0.0.0`, `8080` | listen address inside the container |
| `NBAI_MAX_FILE_BYTES`, `NBAI_MAX_BODY_BYTES` | 5242880, 6291456 | upload limits |
| `NBAI_MAX_PIXELS`, `NBAI_MAX_SIDE` | 2000000, 4096 | image limits |
| `NBAI_READ_DEADLINE_MS`, `NBAI_IDLE_TIMEOUT_MS` | 20000, 10000 | slow-upload cut-off, network idle timeout |
| `NBAI_INFERENCE_DEADLINE_MS`, `NBAI_SHUTDOWN_GRACE_MS` | 30000, 60000 | response deadline, shutdown wait |

## Client guidance (mobile app)

| Status | Meaning for the app |
|---|---|
| 200 `recognized` / `no_text` | show `rawText` as read-only Raw OCR (copied into the separate editable Transcript); `no_text`: tell the user, offer a retake |
| 401 | renew the access token via sign-in/refresh, retry once |
| 403 `insufficient_scope` | do not retry unchanged |
| 429 `quota_exceeded` | honor `Retry-After`; no loop |
| 503 `busy` / `inference_timeout` | bounded backoff, a few attempts |
| 503 `auth_keys_stale` | server-side key availability: do not refresh the user's token; retry much later |
| 413 | the image must change before any retry |
| connection reset | retry once after a short delay |

A non-JSON error body comes from the proxy (413, 404, 502), not from the API.

## Status of this API

Not deployed, no production approval. Open: hosted-model permission, identity-provider selection and real-provider testing, the real key publisher (only a local test publisher exists), production quota values, VPS sizing, public TLS (see `deploy/RELEASE_READINESS.md`). See `README.md` for the test matrix and measurements.
