# Authentication, key distribution and quotas (design and implementation status)

**Status:** the API validation and quota code is tested against a **local test issuer** (`scripts/test-issuer.py`). A host-side OIDC key publisher and timer are included, but **no identity provider has been provisioned**, no production credential exists, and the timer has not been installed on the VPS.

## 1. Two modes, never mixed

| Mode (`NBAI_AUTH_MODE`) | Use | Credential |
|---|---|---|
| `staging-token` (default) | private staging for **named testers only** | one shared development token read from a mounted file; never in the APK |
| `jwt` | production-style access for the mobile app | OAuth2 JWT **access tokens**, validated locally |

In `jwt` mode the staging token file is neither read nor accepted, and incomplete configuration (no issuer, audience, or usable keys) makes the process **exit with code 2**; there is no fallback to the staging token.
Compose enforces the separation structurally: production is `compose.yaml` + `compose.prod.yaml` ONLY (jwt, no secret, marker `NBAI_PRODUCTION=1`); private staging is `compose.yaml` + `compose.staging.yaml` (token secret, marker `NBAI_STAGING=1`). The API **refuses to start** (exit 2) if `NBAI_PRODUCTION=1` is combined with a non-jwt mode, a mounted staging token file, or the staging marker, in any combination and file order. Local verification uses `compose.staging-token.yaml` or `compose.jwt.yaml` with `compose.local.yaml`.

## 2. Identity provider: proposal (NEEDS APPROVAL; not selected)

Requirements the provider must meet: OIDC/OAuth2 **Authorization Code + PKCE** for a native public client; a registrable **API (resource) with its own audience** and a custom **scope** (`ocr:recognize`);
**JWT access tokens** signed RS256 or ES256 with a published JWKS and `kid`; short token lifetime (<= 15 minutes); refresh tokens or silent re-authentication; user and device revocation; a documented key-rotation schedule.

Proposal: a **managed OIDC provider** (for example Auth0, Amazon Cognito or Microsoft Entra External ID) rather than self-hosting Keycloak on the same small VPS (an identity server needs its own memory, database and patching, and its outage would take the OCR down).
Open caution: a provider whose access tokens have a fixed audience and no custom scopes (for example the default Supabase Auth setup) does not fit this validator without a provider-side change; check before choosing.
The final choice, tenancy, pricing and data-residency are the team's decision.

Values to fix once a provider is approved (placeholders):

| Item | Expected value |
|---|---|
| Issuer (`NBAI_JWT_ISSUER`) | `https://<tenant>.<provider>/` (exact string equal to the token's `iss`) |
| API audience (`NBAI_JWT_AUDIENCE`) | `https://<NBAI_DOMAIN>/v1/ocr` or a fixed identifier such as `notebook-ai-ocr-api` |
| Scope (`NBAI_JWT_SCOPE`) | `ocr:recognize` (the app requests it; the provider grants it per user/client policy) |
| Client registration | one **native/public** client for the Android app, redirect URI = the app's claimed HTTPS link or custom scheme, **PKCE required, no client secret** |
| Token | JWT access token, `alg` RS256 or ES256, header `kid`, claims `iss aud exp sub scope`; `typ` absent, `JWT` or `at+jwt` |

### Auth0 setup, if selected

1. In the tenant dashboard, register **Notebook-AI OCR** under **Applications → APIs**. Use the intended API identifier (for example `https://ocr.example.com/v1/ocr`), **RS256**, and a token lifetime of at most 900 seconds. Add the `ocr:recognize` permission and restrict which clients/users can receive it. With RBAC, grant it to the intended users; the validator checks `scope` or `scp`, not the optional `permissions` claim.
2. Register the Android app as **Native** (public, token endpoint auth method **None**) with its exact callback URI. Use Authorization Code with **S256 PKCE**. The client requests the registered API identifier as `audience` and `ocr:recognize` as a scope; send the API's **access token**, not the ID token. Enable rotating refresh tokens only if the client is ready to store them securely.
3. Use the discovery document's exact `issuer` (including a trailing slash when present) for `NBAI_JWT_ISSUER`; set `NBAI_JWT_AUDIENCE` to the API identifier and `NBAI_JWT_SCOPE` to `ocr:recognize`. Before publishing the API, verify a real-device login against a restricted JWT environment: valid access token → 200 for the public fixture, ID token → 401, valid access token lacking the OCR scope → 403. Never copy access or refresh tokens into deployment config.

References: [Auth0 API registration and signing algorithm](https://support.auth0.com/center/s/article/What-s-the-difference-between-RS256-and-HS256-JWT-signing-algorithms), [native PKCE flow](https://auth0.com/docs/get-started/authentication-and-authorization-flow/authorization-code-flow-with-pkce), and [signing key rotation](https://support.auth0.com/center/s/article/Tenant-Signing-Key-Rotation).

## 3. Mobile sign-in (specification)

1. The app opens the provider's authorization endpoint in the **system browser** (Custom Tab, never an embedded WebView): `response_type=code`, `client_id=<public client>`, `redirect_uri`, `scope=openid offline_access ocr:recognize`,
   `audience=<API audience>` (or the provider's equivalent), a random `state`, and a PKCE `code_challenge` (S256) derived from a random `code_verifier` kept in memory.
2. The user signs in; the provider redirects to the app with `code` and `state`; the app checks `state`.
3. The app exchanges `code` + `code_verifier` at the token endpoint (no client secret: it is a public client) and receives an **access token** and, optionally, a refresh token (stored in the Android Keystore-backed encrypted storage).
4. The app calls `POST /v1/ocr` with `Authorization: Bearer <access token>`. **The API receives access tokens only, never ID tokens** (an ID token carries the client id as audience and no API scope, so it is rejected).
5. On `401` the app refreshes or signs in again; on `403 insufficient_scope` it requests the scope; on `429` it waits `Retry-After`. The token lifetime is the provider's setting (short).

## 4. What the API validates (implemented and tested)

Library: Nimbus JOSE + JWT 9.47 (maintained; no signature or claim code is hand-written). Checked on **every** request, before the body is read:

* signature with a key from the local key set selected by `kid` (a missing or unknown `kid` is rejected); algorithms **RS256 and ES256 only** (no `none`, no HMAC: the HS256-with-public-key confusion attack is tested);
* `iss` equals `NBAI_JWT_ISSUER` exactly; `aud` contains `NBAI_JWT_AUDIENCE`; `exp` required and enforced; `nbf` enforced; `sub` required; leeway `NBAI_JWT_LEEWAY_SECONDS` (30);
* the required scope (`scope` string or `scp` array/string) is present, otherwise **403 `insufficient_scope`**;
* header `typ` absent, `JWT` or `at+jwt`.

Caller identity = validated `iss` + `|` + `sub`. A request header such as `X-User` is never consulted (tested). Rejection responses never say why; the server log records only a short category (`reason=expired|audience|issuer|signature|unknown_kid|...`) and a pseudonymous `caller=<8 hex>` label (SHA-256 prefix of the identity). Tokens, subjects and key ids are never logged.

## 5. Key distribution without opening network egress: the snapshot contract

The API container has **no outbound network** and keeps it: no discovery, no live JWKS fetch. Keys are public and arrive as **one snapshot file**, written by a trusted publisher on the host.

**The file** `NBAI_JWKS_DIR/jwks.json` (mounted read-only at `/etc/nbai/jwks`; mount the **directory**, because a single bind-mounted file would keep pointing at the old inode):

```json
{ "keys": [ { "kty": "RSA", "kid": "...", "n": "...", "e": "AQAB", "use": "sig", "alg": "RS256" } ], "refreshed_at": 1796290000 }
```

* `keys`: the provider's current public keys (RSA or EC, each with a `kid`; private parameters are ignored). `refreshed_at`: integer Unix seconds = **when the publisher last successfully obtained and validated the provider's key set**. Keys and freshness are published together as one consistent snapshot, so they can never disagree.
* The file is replaced **atomically** (write a temp file in the same directory, then rename it over `jwks.json`). Maximum size 256 KiB.

**Host publisher (included, not deployed):** [`deploy/scripts/publish_jwks.py`](../deploy/scripts/publish_jwks.py) fetches the configured issuer's HTTPS discovery document, verifies the exact issuer, and fetches its published `jwks_uri` over HTTPS. It refuses redirects, oversized or ambiguous JSON, and invalid or duplicate supported signing keys. It publishes only the public parameters for usable `RS256` or `ES256` keys. It replaces the snapshot and renews `refreshed_at` only after successful validation, even when the keys have not changed. Fetch, validation, or replacement failure leaves the previous snapshot untouched. Only the host job needs egress; the API still does not have it.

### Install the publisher on the approved Ubuntu VPS

Use the supplied `systemd` service and hourly timer. From the repository root on the VPS:

```sh
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin nbai-jwks
sudo install -d -m 0755 /etc/nbai /opt/nbai/bin
sudo install -d -o nbai-jwks -g nbai-jwks -m 0755 /opt/nbai/jwks
sudo install -m 0644 deploy/scripts/publish_jwks.py /opt/nbai/bin/publish_jwks.py
sudo install -m 0644 deploy/systemd/nbai-jwks.service deploy/systemd/nbai-jwks.timer /etc/systemd/system/
sudoedit /etc/nbai/jwks-publisher.env
```

Put only `NBAI_JWT_ISSUER=<exact approved HTTPS issuer>` in that environment file, replacing the placeholder. Use the same issuer and `NBAI_JWKS_DIR=/opt/nbai/jwks` in the production Compose environment. The service account owns the key directory; neither the API container nor other users should be able to write it. The directory and snapshot are readable by the non-root API; they contain public keys, not secrets. Install the account once and run only one publisher for that directory.

```sh
sudo systemctl daemon-reload
sudo systemctl start nbai-jwks.service
sudo journalctl -u nbai-jwks.service -n 20 --no-pager
sudo systemctl enable --now nbai-jwks.timer
systemctl list-timers nbai-jwks.timer
```

Confirm the first publication succeeded before starting the JWT API. Keep the VPS clock synchronized, monitor failed service runs and snapshot age, and run the service manually after the provider announces or publishes a rotation. Test the exact issuer and rotation behavior before public launch. Local publisher tests: `python -B -m unittest discover -s deploy/scripts -p test_publish_jwks.py`.

**How the API treats the file (implemented; verified in `JwtAuthTest`, in containers and in real Compose):**

| Situation | Result |
|---|---|
| change detection | the file is re-read at most every `NBAI_JWKS_RELOAD_SECONDS` (default 30, on requests) and compared by the **SHA-256 of its content**; mtime and size are never used, so a replacement with the **same mtime and size** is picked up |
| a valid replacement | parsed and validated **completely** first, then replaces the active snapshot **as a whole**: retired keys are not merged back, new keys appear, retained keys keep working |
| malformed, unreadable, over-sized, no usable key, missing/invalid/implausible `refreshed_at` | **ignored** (logged once, reason only); the last good snapshot stays **only until its own freshness deadline**; the bad file never extends it |
| freshness | `refreshed_at` + `NBAI_JWKS_MAX_AGE_SECONDS` (finite, default 604800 = 7 days; **0 is refused at startup**). Past the deadline every request gets **503 `auth_keys_stale`** (`Retry-After: 60`) until a fresh valid snapshot is published |
| renewal | **only** a snapshot with a newer `refreshed_at`. Re-reading, touching the file, rewriting identical bytes, or restarting the API never renews it; a restart against an expired snapshot starts (readiness is unaffected) and keeps answering 503 |
| clock skew | `refreshed_at` more than `NBAI_JWKS_FUTURE_SKEW_SECONDS` (default 300) ahead of the API host's clock is invalid; if the clock later falls that far behind the active snapshot, requests get 503 (`clock_skew` in the log). Publisher and API are expected to share the host clock |
| token signed by a key not in the active snapshot | 401 (fail closed), e.g. the provider rotated before the publisher ran |
| startup without a usable snapshot (missing file, plain JWKS without `refreshed_at`, no key, future-dated) | exit 2 |
| rotation procedure | publish old + new keys (overlap), wait for tokens signed with the old key to expire (token lifetime + leeway), then publish only the new keys; the retired key is rejected on the next reload |

Operations: alert on `auth_keys_stale` and on `jwks replacement rejected` log lines; the key freshness limit should be several publisher intervals (the 7-day default tolerates a long outage but delays detection of a stuck publisher: choose it deliberately).

## 6. Per-caller quota (separate from engine admission)

| Item | Definition |
|---|---|
| Unit | one authenticated attempt on `POST /v1/ocr` while the service is ready, **whatever its outcome** (a malformed request or a busy 503 also consumes a unit, so probing the engine is limited too) |
| Window | sliding window `NBAI_QUOTA_WINDOW_SECONDS` (default 60) |
| Limit | `NBAI_QUOTA_REQUESTS` per caller (default **30 in jwt mode, off in staging-token mode**). Placeholders, not a capacity decision |
| Where | after authentication and readiness, **before the media-type check, the slot and the body read**: a limited caller never causes a read, a decode or an engine call |
| Result | `429 quota_exceeded` with `Retry-After` = seconds until the oldest counted request leaves the window; hammering while limited does not extend the penalty |
| State | **in memory, single instance, reset on restart, not shared across replicas**; bounded: at most `NBAI_QUOTA_MAX_CALLERS` callers (least recently used evicted), each holding at most `limit` timestamps |
| Not | an inference queue; a replacement for `503 busy` (an occupied engine slot is still 503); a global limit |

Consequences to decide before go-live: a restart resets every caller's quota; running two replicas would double the effective limit; a quota per user does not stop a distributed flood from many accounts (provider-side sign-up controls and the proxy are separate layers).

## 7. Verification status

Local only, against the local test issuer/publisher: 60 module tests (`JwtAuthTest` 15, `ProductionGuardTest` 3, `QuotaTest`, `ApiServerTest`), real containers (`scripts/jwt-smoke.sh`, 64 checks incl. same-mtime retirement through the read-only mount and `--network none`), production configuration (`deploy/scripts/prod-config-check.sh`, 23 checks), and real Docker Compose with the `compose.jwt.yaml` overlay (`deploy/scripts/compose-jwt-check.sh`, 26 checks).
**Not verified:** the selected provider's real tokens, the publisher service and timer on the VPS, real token lifetimes and clock skew from a phone, refresh-token behavior, and quota values under real traffic.
