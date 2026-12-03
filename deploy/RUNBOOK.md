# Notebook-AI OCR: Compose stack, HTTPS proxy and Hostinger handoff (Phase 3 deployment preparation)

**Nothing in this document has been deployed.** No connection to Hostinger, DNS, firewall, registry, credential issuance, push or commit was made.
Hostnames, registry and image references below are placeholders (`ocr.example.invalid`, `<registry>/<repository>@sha256:<manifest-digest>`).

## 0. Status and checklists

| Checklist | State |
|---|---|
| **Local Compose verified (2026-12-03, Docker 28.5.2 + Compose 2.40.3-3, project `nbai-p3b`)** | **Done.** Merged local and production configs validate (re-checked in Phase 4 section 12c and Phase 5B section 12d); the real local stack passed startup-ordering, exact-fixture, rejection, stop/restart and missing/altered-model checks (section 12b: 44 PASS, 0 FAIL, 1 subcheck NOT RUN: the full 70 s stop timeout). The earlier 54 `docker run` checks (section 12) are separate baseline evidence. |
| **Private VPS staging** | NOT STARTED (needs approval, VPS facts, DNS, models on the host, a reviewed release digest) |
| **Public production** | NOT APPROVED. Blocked by the go-live blockers in section 7 |

### Hostinger private staging quickstart

Use a **Linux x86-64 Hostinger VPS**, not shared hosting. A new VPS can use [Hostinger's Ubuntu Docker template](https://www.hostinger.com/support/8306612-how-to-use-the-docker-vps-template-at-hostinger/); do not reinstall an existing server to add Docker. Run `uname -m`, `docker info`, `docker compose version`, `python3 --version` (3.11+), `free -h`, and `df -h` on the VPS. Prefer SSH over pasting a single YAML into Docker Manager: this stack uses two Compose files plus host-mounted files. **No Auth0 tenant, Android callback, or key publisher is needed for this staging path.** Use authorized named testers and public/synthetic fixtures only.

1. **Obtain reviewed images and files.** Build and smoke-test the API for `linux/amd64` from a reviewed clean checkout, publish to the approved private registry, and record its manifest digest and the Caddy digest (section 5). Put the matching checkout on the VPS, including `deploy/` and `models/checksums.sha256`. Keep API and proxy credentials outside the repository; authenticate to the registry on the VPS if required.
2. **Provision models and a staging-only token.** Put `det.onnx`, `det.yml`, `rec.onnx`, and `rec.yml` from the verified download, plus the unchanged checkout manifest, in `/opt/nbai/models` (directory `0755`, files `0644`). Generate the token **once** on the VPS as shown below. Do not share it in chat, put its value in `.env.staging`, or ship it in the Android app.
3. **Prepare network and config.** In the domain's DNS, [point the staging subdomain at the VPS](https://www.hostinger.com/support/4468886-how-to-manage-a-records-at-hostinger/). Ensure port 80 can serve the certificate challenge and port 443 is restricted to tester networks; allow SSH only from admin networks where practical. Do not open port 8080. Check for existing listeners on 80/443 before starting this stack. Copy `.env.staging.example` to `.env.staging` and fill in both digests, the staging hostname, and the certificate contact. The [Hostinger firewall guide](https://www.hostinger.com/support/4805502-how-to-set-up-a-firewall-at-vps/) covers hPanel rules.

```sh
# First-time token creation; refuses to overwrite an existing token.
sudo install -d -m 0700 /opt/nbai/secrets
sudo sh -c 'set -C; umask 0222; openssl rand -hex 32 > /opt/nbai/secrets/api_token'
```

From the checkout's `deploy/` directory on the VPS, use the same project name throughout. `sudo` below is for a root-owned token and system Docker; if you authenticated to the registry as root, run Compose with the same root Docker configuration.

```sh
sudo python3 scripts/hostinger_preflight.py
dc() { sudo docker compose -p nbai-hostinger-staging -f compose.yaml -f compose.staging.yaml --env-file .env.staging "$@"; }
# Only after preflight passes and DNS, firewall, registry and staging are approved:
dc pull
dc up -d --wait --wait-timeout 180
dc ps
```

Preflight does not pull, start containers, or verify DNS/TLS. After startup, run the restricted HTTPS fixture checks from section 5: valid bearer token → `200` and expected text; no token → `401`; oversized request → `413`. Check that port `8080` is unreachable externally. For public traffic, use the separate JWT-only production pair **only** after all section 7 blockers are resolved.

## 1. What is in `deploy/`

| File | Purpose |
|---|---|
| `compose.yaml` | base: `api` + `proxy`, hardening, health check, limits, logging; **no published ports, no image** |
| `compose.prod.yaml` | **PRODUCTION, jwt-only and self-contained** (use with `compose.yaml` only): `NBAI_AUTH_MODE=jwt`, required JWT settings, read-only key directory, no secret, marker `NBAI_PRODUCTION=1`, proxy 80/443, `NBAI_DOMAIN`/`ACME_EMAIL` required; the API refuses to start if production is combined with anything staging-like |
| `compose.staging.yaml` | private VPS staging (use with `compose.yaml` only): shared staging token as a Compose secret, marker `NBAI_STAGING=1`, proxy 80/443; refused by the API if combined with `compose.prod.yaml` |
| `compose.staging-token.yaml`, `compose.jwt.yaml` | LOCAL verification overlays (with `compose.local.yaml`): staging token / jwt + key directory |
| `compose.local.yaml` | local override: builds from the checkout, proxy on `127.0.0.1:18443` only, `caddy/Caddyfile.local` |
| `caddy/Caddyfile`, `caddy/Caddyfile.local`, `caddy/common.caddy` | proxy configuration (public ACME TLS / local internal CA / shared routes and limits) |
| `.env.example`, `.gitignore` | placeholders only; real `.env*` and `secrets/` are git-ignored |
| `scripts/proxy-check.sh`, `compose-check.sh`, `compose-jwt-check.sh`, `prod-config-check.sh` | local verification (sections 11, 12, 12b-12d) |
| `scripts/publish_jwks.py`, `systemd/nbai-jwks.{service,timer}` | host-side OIDC key publication and hourly refresh, not installed; see `ocr-api/AUTH.md` section 5 |

Variable names are the ones the API really reads (`ocr-api/src/main/java/notebookai/api/ApiConfig.java`): port **8080**, models **`/models`** (`NBAI_MODELS`), token file **`/run/secrets/nbai_api_token`** (`NBAI_API_TOKEN_FILE`),
native-library extraction in **`/tmp`** (`NBAI_SCRATCH_DIR=/tmp/nbai-scratch` for the unused spool), readiness `GET /health/ready`, shutdown grace **60 s** (`NBAI_SHUTDOWN_GRACE_MS=60000`). All OCR limits stay at their defaults and none is overridden here.

## 2. Decisions and why

* **Proxy: Caddy.** Automatic ACME certificates and renewal with a few lines of configuration, a streaming reverse proxy with an explicit request-body limit, and no retry of a single upstream. `caddy validate` accepts both Caddyfiles (v2.11.9).
  The proxy is its own container with its own volume and no access to models or the token.
* **Topology.** `api` is only on `backend` (`internal: true`: no route to or from the outside, no outbound traffic); `proxy` is on `backend` and `edge` and is the **only** service that publishes ports.
* **Routes.** Only `POST /v1/ocr` is proxied. `/health/*` and everything else answer 404 at the proxy (health is checked inside the host, section 8).
* **Limits.** The proxy rejects bodies over **6 MiB** (the API's own multipart ceiling, 6291456 bytes). Image bytes (5 MiB), dimensions and pixels remain the API's job. Both layers were exercised (section 12): the proxy rejects the 8 MiB bodies, the API rejects the 5.6 MiB file and the 3000x3000 PNG.
  **Proxy-generated errors are Caddy's plain, empty-body responses (413, 404, 502), not the API JSON envelope**; the mobile client must treat a non-JSON error body as such.
* **No automatic POST retries** (`lb_try_duration 0`; verified: the API saw exactly one request per client request). Proxy timeouts (response 45 s, body read 30 s) are deliberately longer than the API's (inference 30 s, read 20 s) so the API answers first. **A client or proxy timeout never cancels native work**: the API keeps its single slot until the engine call returns (verified through the proxy with an aborted request).
* **Logging.** No access log. Runtime errors only, with all request headers removed and the URI replaced by `REDACTED` (verified: token, client filename and query string absent from proxy and API logs). Error entries still contain the client IP. Both containers rotate logs (10 MB x 3).
* **Health check.** The API check runs `GET /health/ready` from inside the container with `bash` (present in the image; `curl` is too). The proxy starts only after the API is healthy (`depends_on: service_healthy`). **Compose does not restart a running-but-unhealthy container** (section 8).

## 3. Inputs required before anything runs on the VPS (hold point 1)

Record: CPU architecture (**the image is linux/amd64 only; ARM64 was never built or tested**), vCPU count, RAM, disk, Docker Engine and Compose versions (Compose v2 plugin), OS release, public IP, the confirmed hostname, DNS control, who may reach the service (named testers, their networks), and the exact intended platform (`linux/amd64` + Ubuntu release).

## 4. Sizing (measured locally; not a VPS recommendation)

Host: Kali x86_64, 5 vCPU, 9.1 GB RAM, **11 other containers running**, load ~2. API image `sha256:ef2271be...` (local ID, dirty tree), Caddy 2.11.9. Method: `scripts/proxy-check.sh`; fresh api+proxy per scenario, `--memory 2g --cpus 2` on the API, cgroup `memory.current`/`memory.peak` read in each container, latency = `curl` wall time through the proxy (includes one TLS handshake per request), sequential requests.

| Scenario (public fixture / synthetic image) | n | Proxy-visible latency median (min-max) | API memory idle -> after (peak) | Proxy memory (peak) | Host MemAvailable |
|---|---|---|---|---|---|
| print fixture 900x500, 450,000 px | 20 | 785 ms (691-1232) | 155 -> 582 MiB (582) | 17 -> 20 MiB | 4456 -> 3771 MiB |
| generated 1600x1250, 2,000,000 px (print fixture on white) | 5 | 1462 ms (1404-1822) | 158 -> 884 MiB (913) | 14 -> 16 MiB | -> 3491 MiB |

* **CPU limit matters.** The same API without a CPU cap measured 362 / 716 ms medians (Phase 2) and **with `--cpus 2` 859 / 1366 ms** in a direct comparison (8 requests each; cpus 5: 428 / 720 ms). The Compose default `API_CPUS=2` therefore roughly doubles OCR time on this host. Choose vCPUs from the VPS and re-measure there.
* Memory is dominated by ONNX Runtime native allocations; the earlier 1 GiB cap run peaked at 931 MiB, which is **not** sizing approval. 2 GiB is the *test* configuration. The VPS also needs memory for Ubuntu, Docker, the proxy (~20 MiB measured), and anything else on it. Select the VPS only after confirming architecture, RAM and CPU and re-measuring there with headroom.
* Not measured: ARM64, Windows/WSL 2, Hostinger, concurrent clients, long soak, real phone photos.

## 5. First-deployment checklist (each item is a hold point; stop and get approval where marked)

1. **Confirm VPS facts** (section 3). **Approval needed before any VPS access.**
2. **Review and commit Phase 1-3 sources separately** (`container-proof/`, `ocr-api/`, `deploy/`, `.dockerignore`) and cut a release **from the reviewed checkout**, not from this dirty tree. A local image ID (such as `ef2271be...`) is not a release artifact and never goes into a registry reference.
3. **After separately approved publication**, capture the immutable registry **manifest digest** and set `OCR_API_IMAGE=<registry>/<repository>@sha256:<manifest-digest>`. Pin the proxy by digest too (`PROXY_IMAGE`).
4. **Models on the host** (not in the image): `sh tools/download-models.sh` on a build machine (pinned Hugging Face commits, see `MODEL_MANIFEST.md`), verify `sha256sum -c models/checksums.sha256`, copy to `/opt/nbai/models` (files `0644`, directory `0755`, so uid 10001 can read), mounted read-only. Record the model identity, the pinned commits and the four SHA-256 values next to the application digest.
5. **Licensing and permission review (blocking for external use).** Hosted use of the PP-OCRv6 models is not cleared (`ppocrv6-model-redistribution`: partial). **Phase 4:** the API image no longer contains `xmpcore` or `metadata-extractor` (the API reads the EXIF orientation itself; bit-for-bit parity with the desktop adapter is tested), and it now ships `THIRD-PARTY-NOTICES.txt` plus the license texts for every remaining component (`/opt/nbai-api/licenses`). The model rights decision (hosted use by external users) is still open: `RELEASE_READINESS.md` section 2.1 and the drafted request. Private staging for named testers is the most this task prepares.
6. **Secrets.** On the VPS: `install -d -m 0700 /opt/nbai/secrets`; generate the staging token there (`python3 -c 'import secrets;print(secrets.token_urlsafe(32))' > /opt/nbai/secrets/api_token`), `chmod 0444` inside the 0700 directory (or `chown 10001:10001` + `0400`). The token never goes into the repo, an image, `.env`, a build argument, a URL or a command line you paste anywhere.
7. **DNS, TLS, firewall.** DNS A/AAAA for the hostname to the VPS **before** first start (ACME HTTP-01). Allow inbound 80 and 443 only (plus SSH from admin networks); everything else denied. Certificates renew automatically in the `caddy_data` volume; keep ports 80/443 open for renewal; check `docker compose logs proxy` for ACME warnings; do not delete `caddy_data` (rate limits).
8. **Configure**: copy `.env.example` to `.env` (placeholders replaced; every production variable is **required**: Compose refuses to render without it), then render and review: **production** `docker compose -f compose.yaml -f compose.prod.yaml --env-file .env config`; **private staging** `docker compose -f compose.yaml -f compose.staging.yaml --env-file .env config`. Never combine `compose.prod.yaml` with `compose.staging.yaml`, `compose.staging-token.yaml`, `compose.jwt.yaml` or a mode override: the API refuses to start (production is jwt-only). Preflight: `grep -E "NBAI_(AUTH_MODE|PRODUCTION)" <(docker compose ... config)` must show `jwt` and `"1"` (a preflight is useful but the API guard is the enforcement).
9. **Start**: `docker compose -f compose.yaml -f compose.prod.yaml --env-file .env up -d` (production) or `... -f compose.staging.yaml ...` (private staging); wait for `api` to be `healthy`; `proxy` starts after it.
10. **Restricted HTTPS smoke test before sharing the URL** (from an allowed tester machine): `POST /v1/ocr` with the public fixture and `$NBAI_TOKEN` (set from the secure channel, never typed into shared logs): expect 200 and the committed text; 401 without a token; 413 for an oversized body. Verify the API port is not reachable (section 9).
11. Share the base URL and token with named testers only, via the channel in section 6.

## 6. Private staging access (shared token, named testers only)

* **Access path.** Preferred: restrict by network (firewall allow-list of tester IPs, or a private overlay network, or an SSH tunnel to a loopback-bound proxy) *and* the bearer token over HTTPS. A shared staging token is **never** shipped in the APK.
* **Invocation:** `docker compose -f compose.yaml -f compose.staging.yaml --env-file .env ...` (token secret via `NBAI_TOKEN_FILE`; marker `NBAI_STAGING=1`). Staging uses the shared token only; production uses JWTs only (section 7).
* **Issue:** generate on the VPS (section 5.6); one token exists at a time (the API supports a single token). **Distribute:** per tester through a private, expiring channel (password manager share), never email/chat history or the repo. **Rotate:** write a new token file and `docker compose ... restart api` (a short interruption; all testers must receive the new value at once). **Revoke:** rotate; there is no per-tester revocation with a single shared token. Rotate on any suspected exposure and when a tester leaves.
* The API compares the token in constant time and never logs it; the proxy removes the `Authorization` header from error logs.

## 7. Production access: BLOCKED (go-live blockers)

Do not open the service to the public mobile app until all of these exist **and are verified**; neither Compose nor TLS solves them:

1. **Identity provider and token flow: validation IMPLEMENTED and locally verified; provider NOT provisioned.** `compose.prod.yaml` runs the API in `NBAI_AUTH_MODE=jwt` (signature RS256/ES256, issuer, audience, expiry, scope, caller = `iss`+`sub`), fail-closed, never accepting the staging token. The host-side publisher and hourly timer are included, not installed. Follow `ocr-api/AUTH.md` section 5 to publish the initial snapshot and verify the timer before starting the JWT API. The API reads the snapshot from a read-only directory, detects changes by content digest, takes freshness only from `refreshed_at` (finite, default 7 days; expired => `503 auth_keys_stale`), and never renews freshness by re-reading, touching or restarting. Open: provider and public Android client registration (Authorization Code + PKCE), installing and verifying the refresh job on the VPS, and real-device verification.
2. **Per-caller quotas: IMPLEMENTED and locally verified; values open.** `429 quota_exceeded` + `Retry-After` per authenticated caller, enforced before the body is read, separate from `503 busy`; in memory, single instance, reset on restart. Open: production numbers (the 30 per 60 s default is a placeholder), whether per-instance in-memory state is acceptable, distributed-abuse controls.
3. **Hosted-model permission** (still NEEDS APPROVAL; permission request drafted) **and notices.** The xmpcore issue is resolved for the API image by removing it (parity-verified); see `RELEASE_READINESS.md` section 2. The desktop distribution is unchanged and out of scope.
4. Capacity decision for concurrency (one slot today) from measurements on the real VPS; DDoS/abuse posture; log retention and privacy statement for uploaded images.

## 8. Operations

All commands from `deploy/` with the production pair `-f compose.yaml -f compose.prod.yaml --env-file .env` (abbreviated `dc` below; for private staging use `-f compose.staging.yaml` instead of `-f compose.prod.yaml`). Authentication is selected by the file, not by an overlay: `compose.prod.yaml` = jwt only, `compose.staging.yaml` = shared token. The base file mounts no secret.

| Task | Command / expectation |
|---|---|
| Status | `dc ps` (api `healthy`; proxy `running`) |
| Readiness from inside the host | `dc exec api bash -c 'exec 3<>/dev/tcp/127.0.0.1/8080; printf "GET /health/ready HTTP/1.0\r\n\r\n" >&3; head -n1 <&3'` -> `HTTP/1.1 200 OK` |
| **Model checksum failure (detect)** | the API container keeps running but is **`unhealthy`** and OCR answers `503 models_unavailable`; on first start the proxy does not start (dependency unhealthy). **Compose does not restart it.** Monitor `dc ps` / alert on `unhealthy`. |
| Diagnose | `dc logs api` -> `engine initialization failed ... checksum problems: <file>`; compare the host files with `sha256sum -c checksums.sha256`; check the read-only mount path and file modes (uid 10001 must read them) |
| Recover | restore the verified model files, then `dc up -d --force-recreate api` (or `dc restart api`); wait for `healthy`; run the public-fixture check |
| Logs | `dc logs --tail 200 api proxy` (bounded rotation 10 MB x 3 per container) |
| Restart | `dc restart api`. **Interruption:** single instance, so OCR is unavailable for the stop (up to the 60 s drain if a call is running, ~1-2 s idle, measured) plus model load and readiness (seconds); in-flight requests finish, new ones get `503 shutting_down` then proxy `502` while the API is down. `stop_grace_period` is 70 s. |
| Stop grace check | `dc config | grep stop_grace_period` -> `1m10s`; `docker inspect "$(dc ps -q api)" -f '{{.Config.StopTimeout}}'` -> `70` (verified, section 12b) |

## 9. Verify the API port is not reachable directly

1. `dc port api 8080` prints nothing, and `dc ps` shows ports only on `proxy`.
2. On the VPS: `ss -ltnp` lists only the proxy's 80/443 (docker-proxy) and SSH; no 8080.
3. **From a machine outside the VPS**: `curl -m 5 http://<vps-ip>:8080/health/live` fails (timeout/refused); `nmap -p 80,443,8080 <vps-ip>` shows 8080 closed/filtered. This outside check is the real proof.
4. Locally observed: the API has no published port, is on an `internal` network, has no outbound connectivity, and a request through the proxy to `/health/ready` gets 404. **Note:** on the same host, a process can still reach the API container's bridge IP directly (measured: HTTP 200 from the host namespace); that is host-local, not an exposure to the network.

## 10. Rollback

Keep, for the last known-good release: the previous **image digest**, the **model checksum set** compatible with it, and the Compose/proxy files (tag the config in Git). To roll back: set `OCR_API_IMAGE` to the previous digest, restore the matching models if they changed, `dc up -d` (`--force-recreate api`), wait for `healthy`, run the public-fixture check over HTTPS and confirm exact text. Expect the single-instance interruption described in section 8. **First deployment (no previous release):** there is nothing to roll back to; the fallback is to remove access (firewall close 80/443 or `dc stop proxy`) or stop the service (`dc down`), keep `caddy_data`, and investigate.

## 11. Local Compose verification commands (run 2026-12-03; results in sections 12b, 12c and 12d)

Needs the Compose v2 plugin (`docker compose version`). Use a **unique project name** (`-p`), keep the token file, the key directory and the env file **outside the repository**, and use `compose.local.yaml` with exactly one auth overlay.

```sh
cd deploy
S="$(mktemp -d)"; chmod 700 "$S"; umask 022
export SOURCE_REV="$(git rev-parse HEAD)" SOURCE_DIRTY="$(test -n "$(git status --porcelain)" && echo yes || echo no)"

# --- A. staging-token overlay (local) ---
python3 -c 'import secrets;print(secrets.token_urlsafe(32))' > "$S/token"; chmod 444 "$S/token"             # disposable local token; never printed
printf 'NBAI_MODELS_DIR=%s\nNBAI_TOKEN_FILE=%s\n' "$(cd .. && pwd)/models" "$S/token" > "$S/env.local"
dc() { docker compose -p nbai-local -f compose.yaml -f compose.local.yaml -f compose.staging-token.yaml --env-file "$S/env.local" "$@"; }
dc config -q && dc config > "$S/rendered.yaml"; grep -cF "$(cat "$S/token")" "$S/rendered.yaml"             # expect 0
dc build && dc up -d && dc ps                                                                               # the proxy starts only after the API reports healthy
PN=nbai-local ENVFILE="$S/env.local" bash scripts/compose-check.sh                                          # about 4 minutes
dc down; docker volume rm nbai-local_caddy_data nbai-local_caddy_config                                     # only this project's own resources

# --- B. jwt overlay with a LOCAL TEST ISSUER/PUBLISHER (no identity provider) ---
../ocr-api/scripts/test-issuer.py init "$S/idp"; chmod 755 "$S/idp" "$S/idp/jwks"
printf 'NBAI_MODELS_DIR=%s\nNBAI_JWKS_DIR=%s\nNBAI_JWT_ISSUER=https://issuer.test.invalid/\nNBAI_JWT_AUDIENCE=notebook-ai-ocr-api\nNBAI_QUOTA_REQUESTS=3\nNBAI_QUOTA_WINDOW_SECONDS=20\nNBAI_JWKS_RELOAD_SECONDS=1\n' \
  "$(cd .. && pwd)/models" "$S/idp/jwks" > "$S/env.jwt"
jc() { docker compose -p nbai-localjwt -f compose.yaml -f compose.local.yaml -f compose.jwt.yaml --env-file "$S/env.jwt" "$@"; }
jc config -q && jc up -d && PN=nbai-localjwt ENVFILE="$S/env.jwt" IDP="$S/idp" bash scripts/compose-jwt-check.sh
jc down; docker volume rm nbai-localjwt_caddy_data nbai-localjwt_caddy_config

# --- C. production and staging configuration: renders with placeholders only, NOTHING is started ---
IMAGE=notebook-ai-ocr-api:local bash scripts/prod-config-check.sh      # renders each supported/refused combination; runs the API image with the rendered env (docker run, no network)
```

`scripts/compose-check.sh` drives every start, stop and restart through Compose and creates and removes two disposable projects (`<name>-alt`, `<name>-miss`); `scripts/compose-jwt-check.sh` checks the jwt overlay through the proxy;
`scripts/prod-config-check.sh` checks the production file, each required variable, and the refused combinations. `scripts/proxy-check.sh` is the older `docker run` variant (it does not exercise Compose).

## 12. Baseline: `scripts/proxy-check.sh` (plain `docker run` topology, 54 PASS, 0 FAIL; not Compose evidence)

Commands: `bash deploy/scripts/proxy-check.sh` (needs docker, curl, python3 + Pillow, images `notebook-ai-ocr-api` and `caddy:2.11.9-alpine`). TLS used **Caddy's internal local CA for `localhost`**; this says nothing about public DNS or certificate issuance.

| # | Check | Result |
|---|---|---|
| 1 | Stack hardening: API uid 10001, read-only root, `cap_drop ALL`, no-new-privileges, 2 GiB limit, stop timeout 70, models and token mounts read-only, token readable by uid 10001, no published API port, no outbound network, proxy publishes only `127.0.0.1:18443`; log rotation set | PASS (`docker run` mirror of compose.yaml; the real Compose evidence is section 12b) |
| 2 | Readiness health check healthy with valid models; missing and disposable altered models: API `unhealthy`, OCR `503 models_unavailable` through the proxy, diagnosis in the API log, container keeps running (no auto-restart) | PASS |
| 3 | Exact public fixture through the proxy (parsed `rawText`, compared in-script, no transcript printed) | PASS |
| 3 | 401 (**API**), 8 MiB body declared and chunked 413 (**proxy**, empty body), 5.6 MiB file 413 (**API**, `request_too_large`), 3000x3000 PNG 413 (**API**, `image_pixels_exceeded`), busy 503 + recovery (**API**), `/health/ready` and `/` 404 (**proxy**) | PASS |
| 4 | Client abort through the proxy: next request is `503 busy` until the native call returns, then recovers | PASS (timing-based). Proxy-timeout case NOT RUN independently; covered deterministically by `ocr-api` tests |
| 5 | SIGTERM with a request in flight: in-flight 200, new request `503 shutting_down`, exit 143 after hook; restart restores readiness and exact text; API down -> proxy 502 (own body). Stop took 2.2 s with a call in flight, 1.2 s idle | PASS (`docker stop -t 70`; Compose stop: section 12b) |
| 6 | Logs: no token, client filename, query string or Authorization in API or proxy logs | PASS |
| 7 | Production `Caddyfile` validates; Caddy binds :443 with only `NET_BIND_SERVICE` and a read-only root (not published) | PASS |
| 8 | Memory and latency, API and proxy separately, host headroom | section 4 |
| - | Windows/WSL 2, ARM64, Hostinger, public DNS/ACME, concurrent clients > 2 | **NOT RUN** |

## 12b. Real Docker Compose run (2026-12-03): 44 PASS, 0 FAIL, 1 subcheck NOT RUN

Host: Kali x86_64 (linux/amd64), Docker Engine 28.5.2, Compose 2.40.3-3, context `default` (`unix:///var/run/docker.sock`), project `nbai-p3b`. Files: `compose.yaml` + `compose.local.yaml` (local), `compose.yaml` + `compose.prod.yaml` with `.env.example` (production merge, validation only).
API image used: `notebook-ai-ocr-api:local` = `sha256:e981e247ee1e366bf5a1bf88a52bffa3c631f40ca2c3a381018f67b4e128cf98`, built by `docker compose build` from the checkout at HEAD `aa76448...` with **dirty source** (`SOURCE_DIRTY=yes`): a local, non-reproducible build, not a release. Proxy `caddy:2.11.9-alpine` `sha256:5813f7eb...`. Token and env file were outside the repository; the token never appeared in config, logs or output.

| Check | Result |
|---|---|
| Local merged config `config -q`; rendered config contains the token value 0 times; proxy `127.0.0.1:18443` only; API no ports | PASS |
| Production merged config with placeholders `config -q`; proxy 80/443 only; API no ports; image is the placeholder digest; not started, no pull, no DNS/ACME | PASS |
| Both merges: proxy on `backend`+`edge`, API on internal `backend`; healthcheck; `depends_on: service_healthy`; read-only mounts; 2 GiB / 2 CPU / 256 PID limits; `stop_grace_period 1m10s` | PASS |
| **Startup ordering observed**: sampled every 0.5 s, the proxy stayed `created` while the API went `starting` -> `healthy` (~5 s); Caddy started ~0.4 s after the first healthy probe (`up -d` printed `api Healthy` before `proxy Started`) | PASS |
| Running API: uid 10001 (process too), read-only root, caps dropped, no-new-privileges, 2 GiB, 2 CPUs, `StopTimeout` 70, no published port, only internal `backend` network, mounts read-only, token readable, no outbound access | PASS |
| Only the proxy listener is published (`127.0.0.1:18443`; the `80/tcp 443/tcp 2019/tcp` shown by `compose ps` are image metadata, not bindings) | PASS |
| Through the proxy: exact fixture; 401 (none and wrong token); 8 MiB body 413 **from the proxy** (Content-Length and chunked; empty, non-JSON body); 5.6 MiB file 413 **from the API** (`request_too_large`); 3000x3000 PNG 413 **from the API** (`image_pixels_exceeded`); overlap 503 `busy` (API) then recovery; `/health/live`, `/health/ready`, `/` -> 404 (proxy) | PASS |
| `compose stop api` with a request in flight: request finished 200; probes saw `503 busy` then `503 shutting_down`; exit 143; Docker events `kill(signal 15)` then `die(exit 143)` (no SIGKILL); API log `engine closed`; stop returned in 2.5 s; proxy kept running and answered 502 (own empty body) while the API was down | PASS |
| Full 70 s stop timeout exercised | **NOT RUN** (only the applied value `StopTimeout=70` was verified; forcing a >60 s native call needs an API change) |
| Restart: `compose up -d api` healthy in 5.5 s, `compose restart api` (idle) healthy in 6.6 s; exact fixture after each; proxy `RestartCount` 0 | PASS |
| Compose logs hold no token, client filename, query string or Authorization | PASS |
| **Missing and altered models** (disposable copies, separate projects): `compose up -d` fails after ~91 s with `dependency failed to start: container ...-api-1 is unhealthy`; API container `unhealthy` but running and **not restarted** (RestartCount 0); **proxy never started** (held back by its dependency; so no OCR listener); API log shows `engine initialization failed`; restoring the file + `compose restart api` -> healthy, then `compose up -d` starts the proxy | PASS |
| Disposable projects and their volumes removed; verified models directory unchanged (`sha256sum -c`) | PASS |
| Teardown: `docker compose -p nbai-p3b down`, its two volumes removed by name; no `nbai-p3b*` container, network or volume remains; unrelated containers, volumes and images untouched; no prune | PASS |

Evidence sources: everything in this table is from the **real Compose run** except the deterministic API behaviors it relies on (slot kept after client disconnect or inference deadline, slow-upload cut-off), which remain the Phase 2 tests, and the 54 `docker run` checks in section 12. **Distinguishing the failure modes:** an *unhealthy API* is a running container with `Health=unhealthy` (the proxy, if already running, forwards and gets `503 models_unavailable`); a *proxy held back by its dependency* is a container in state `created` that never started.
Not covered: Windows/WSL 2, ARM64, Hostinger, public DNS/ACME and certificates (TLS here used Caddy's internal local CA for `localhost`), concurrent clients, soak.

## 12c. Phase 4 re-verification through real Compose (2026-12-03, new image, auth split into overlays)

Compose-built `notebook-ai-ocr-api:local` = `sha256:00bfaf35208b18cc359c938b9c41af1d45d99be1fdd28aefa111f9b1877cea11` (dirty source, not a release). The API now uses its own EXIF reader (no `metadata-extractor`/`xmpcore`) and ships the notices.

| Check | Result |
|---|---|
| All four merges validate (`local`/`prod` x `staging-token`/`jwt`): jwt merges have no secret and mount `/etc/nbai/jwks` read-only; staging merges mount the secret; the API publishes no port in any; the proxy publishes `127.0.0.1:18443` (local) or 80/443 (prod, not started) | PASS |
| `compose-check.sh` (staging-token overlay), same 44 checks as section 12b: exact fixture, 401, proxy 413 vs API 413s, busy 503 + recovery, `/health/*` 404, stop with a request in flight (`shutting_down`, exit 143, no SIGKILL), restart, missing/altered models (API unhealthy and not restarted, proxy never started, recovery) | PASS, 44 of 44 (a first run failed 2 checks only because my shell's `umask 077` made the disposable model copy unreadable to uid 10001; the script now sets permissions explicitly and the rerun passed) |
| `compose-jwt-check.sh` (jwt overlay): no secret mounted, `NBAI_AUTH_MODE=jwt`, read-only mounts, no outbound network; 401 (none, static token, expired), 403 (scope), valid token 200 with the **exact fixture**, `/health` 404, 429 after the quota with another caller unaffected and recovery after the window, key rotation (new key 401 until published, then 200; retired key 401) without a restart, no token/subject in logs | PASS, 22 of 22 |
| Not run: the full 70 s stop timeout; sustained load; a real identity provider; Windows/WSL 2; ARM64; Hostinger; public TLS | NOT RUN |

## 12d. Phase 5B re-verification (2026-12-03): key-snapshot contract, JWT-only production

New results; the earlier numbers (sections 12, 12b, 12c) came from earlier images and are unchanged. Docker 28.5.2, Compose 2.40.3-3, linux/amd64, dirty tree. Images: `docker build` tag `notebook-ai-ocr-api:p5b` = `sha256:70c89b6a9fb3060bb5d26c74d947fc5503a2ed97f1062be72ab81a82a553a91b` (container checks); Compose-built `notebook-ai-ocr-api:local` = `sha256:f0dd5f8b6a5627d81570186c6e0025a8c641030fddde9e4042f97701cd94c59a` (Compose checks). Both local, dirty-source, no registry digest.

| Check | Result |
|---|---|
| Module tests (`./gradlew -p ocr-api cleanTest test`): API 32, parity 6, JWT/key-snapshot 15, production guard 3, quota 4 | PASS, 60 of 60 |
| `jwt-smoke.sh` (container): fail-closed startup incl. MAX_AGE=0 and a plain JWKS without `refreshed_at`; token validation; quota 429 vs busy 503; **same-mtime and same-size atomic replacement through the read-only directory mount retires k2 within the reload interval while a retained key still works**; corrupt replacement keeps the last good snapshot; touching/identical rewrite/invalid replacement/restart do not renew freshness (503 `auth_keys_stale`); future-dated replacement rejected; fresh publication restores service; refresh with unchanged keys renews freshness; `--network none`; log hygiene | PASS, 64 of 64 |
| `prod-config-check.sh`: production renders (jwt-only, no secret, read-only key dir, no API port, finite freshness, marker); each of 7 required variables removed separately is refused; staging renders and requires its token file; local overlays render; with the rendered environment the supported production API starts, accepts a valid JWT and rejects a staging-style token; production + staging-token overlay, + staging file (both orders), + a staging-mode override, + both overlays are all **refused by the API at startup (exit 2)**; production + a redundant jwt overlay and private staging start | PASS, 23 of 23 (Part A: Compose render only; Part B: `docker run` with the rendered environment) |
| Real Compose, `compose-check.sh` (local + staging-token): exact fixture, 401, proxy 413 vs API 413s, busy 503 + recovery, `/health/*` 404, stop with a request in flight, restart, missing/altered models | PASS, 44 of 44 |
| Real Compose, `compose-jwt-check.sh` (local + jwt): wiring, 401/403, exact fixture, 429 + recovery, **same-mtime/same-size retirement through the mount**, no token/subject in logs | PASS, 26 of 26 |
| Not run: a real identity provider; the real publisher/refresh job (only a local test publisher exists); sustained load; ARM64; Windows/WSL 2; Hostinger; public TLS | NOT RUN |

## 13. Mobile handoff

* **Base URL:** `https://<NBAI_DOMAIN>` (placeholder; nothing is deployed). **Contract:** `ocr-api/openapi.yaml` (`ocr-api/api.md` is a readable summary). **Request:** `POST /v1/ocr`, `multipart/form-data`, one file part `image` (JPEG or PNG), `Authorization: Bearer <access token>`.
  Example (the token comes from the sign-in flow or, for private staging, from the tester channel; never typed into shared logs): `curl -sS -H "Authorization: Bearer $TOKEN" -F "image=@src/test/resources/fixtures/print-900x500.png" https://<NBAI_DOMAIN>/v1/ocr`
* **Authentication.** *Production design (not approved, not live):* OAuth2 JWT **access tokens** from the chosen identity provider via Authorization Code + PKCE in the system browser; the app is a public client with no secret. *Private staging (named testers only):* the shared staging token. A staging token is never shipped in the APK. Provider selection and the key-publishing job are still open (section 7).
* **What each status means for the app:**
  * `200` with `outcome: "recognized"`: show `rawText` as read-only **Raw OCR** and copy it into the separate editable **Transcript**; `outcome: "no_text"` is normal: tell the user nothing was found and offer a retake.
  * `401`: the access token is missing or not valid (expired, wrong audience or issuer, bad signature): follow the sign-in or token-refresh flow, then retry once.
  * `403` (`insufficient_scope`): the token is valid but lacks the required permission: **do not retry with the same token**; request the scope or tell the user they are not allowed.
  * `429` (`quota_exceeded`): this caller's quota is used up: **honor `Retry-After`** and show a clear message; do not loop; it is not the engine being busy.
  * `503` `busy` (also `inference_timeout`): the single OCR slot is occupied: **bounded backoff** (wait `Retry-After` plus jitter, a few attempts, then "busy, try again").
  * `503` `auth_keys_stale`: a **server-side key-availability problem**; refreshing or re-issuing the user's token does **not** help and must not be repeated; show "service temporarily unavailable" and retry later with a long delay. (`not_ready`, `models_unavailable`, `shutting_down` are also server-side unavailability.)
  * `413` (proxy `request_too_large`; API `file_too_large`, `image_dimensions_exceeded`, `image_pixels_exceeded`): **the image must change** (smaller, recompressed, resized) before any retry; the same bytes always fail again.
  * A **connection reset** (a slow upload cut off at 20 s, or a restart): retry once after a short delay, then report an error. A non-JSON error body comes from the proxy (413, 404, 502).
* OCR requires connectivity: the app uploads the selected image, receives the **exact Raw OCR**, and keeps the editable reviewed text separate.

## 14. Documentation correction (applied)

`docs/MOBILE_HANDOFF.md` described the Android engine as the on-device OCR path. A short note was added at its top: the **mobile OCR plan is now upload to the hosted API** (this document and `ocr-api/`); the Android on-device material is retained as engine-portability evidence, not the product plan. `docs/ENGINE.md` and `HANDOFF.md` carry the same short plan note (Phase 5B), and the stale "no new backend" wording in `docs/MOBILE_HANDOFF.md` was corrected. README, installation and spelling documents describe the **desktop** app and the spelling module and remain correct as written ("offline" there refers to the desktop application).
