# Notebook-AI: release blockers and Hostinger readiness (Phase 4)

Local work only. Nothing was deployed, committed, pushed or published; no Hostinger login, DNS, firewall or identity-provider change was made.
This is an engineering evidence record, **not legal advice**. Statuses: **CLEARED WITH EVIDENCE**, **NEEDS APPROVAL**, **BLOCKED**.

## 0. Gate summary

| Gate | Status | Basis |
|---|---|---|
| Source diff ready for review (72 new files, 3 modified; no secrets, models, binaries or private data found) | NEEDS APPROVAL (reviewer sign-off) | section 1 |
| Models: private testing with named testers | CLEARED WITH EVIDENCE | 2.1: publisher declares Apache-2.0 on the exact repos |
| Models: hosted inference for external users | **NEEDS APPROVAL** | 2.1: declaration is metadata only (no LICENSE/NOTICE file, no copyright line, silent on training data); permission request drafted (Appendix A) |
| Models: redistribution (baked into an image or an APK) | **BLOCKED** | 2.1: the model repos ship no license text to reproduce; not needed while models stay mounted, never baked |
| xmpcore in the API image | CLEARED WITH EVIDENCE (by removal) | 2.2: exact notice unconfirmable; API no longer contains xmpcore or metadata-extractor; parity proven |
| xmpcore in the **desktop** distribution | **BLOCKED** (unchanged, out of scope) | `packaging/licensing-status.json` still lists it unresolved |
| Notices for the other API components ship in the image | CLEARED WITH EVIDENCE | 2.3: `THIRD-PARTY-NOTICES.txt` + license texts verified inside the image |
| Production authentication (JWT validation, key file, fail closed) | implemented + locally verified; **identity provider NEEDS APPROVAL** | `ocr-api/AUTH.md` |
| Per-caller quotas (429) | implemented + locally verified; **values NEED a sizing decision** | `ocr-api/AUTH.md` section 6 |
| Hostinger staging (VPS facts, DNS, registry, digest, testers) | **BLOCKED** (inputs missing) | section 4 |
| Public rollout | **BLOCKED** | all of the above + sustained-load/soak evidence |

## 0b. Phase 5B update (supersedes counts below where they differ)

Fixed after review: key snapshot reload by content digest with freshness from `refreshed_at` (60 module tests, `jwt-smoke.sh` 64, real Compose 44 staging + 26 jwt); production is jwt-only with a startup guard (`prod-config-check.sh` 23); mobile notes and handoff docs corrected. Details: `deploy/RUNBOOK.md` section 12d. Newly added files: `deploy/compose.staging.yaml`, `ProductionGuard.java`, `ProductionGuardTest.java`, `deploy/scripts/prod-config-check.sh`. Still open: provider selection, the real key publisher, hosted-model permission, production quota values, VPS sizing, public TLS. Images remain local dirty-source builds (p5b `70c89b6a...`, Compose-built `f0dd5f8b...`), not releases.

## 1. Review package and release evidence checklist

### 1.1 Exact file list (`git status`, excluding `.agents/` and `skills-lock.json`, which are NOT part of the proposed diff)

Modified (3): `docs/MOBILE_HANDOFF.md`, `docs/ENGINE.md`, `HANDOFF.md` (short current-plan notes: mobile OCR is upload to the hosted API; Android on-device material is historical evidence; the stale "no new backend" wording is corrected).

New (72):
* `.dockerignore` (allowlist build context; verified it admits only the wrapper, `engine/`, `container-proof/`, `ocr-api/` minus tests/docs/scripts, and `DesktopImageIO.java` for the proof build)
* `container-proof/` (5): Phase 1 proof (`build.gradle`, `settings.gradle`, `Dockerfile`, `README.md`, `ContainerProof.java`)
* `ocr-api/` build and docs (8): `build.gradle`, `settings.gradle`, `Dockerfile`, `openapi.yaml`, `api.md`, `AUTH.md`, `README.md`, `THIRD-PARTY-NOTICES.txt`; `ocr-api/licenses/` (9 license/notice texts)
* `ocr-api/scripts/` (4): `http-smoke.sh`, `jwt-smoke.sh`, `measure.sh`, `test-issuer.py` (local test issuer/snapshot publisher: throwaway keys only)
* `ocr-api/src/main` (22; adds `ProductionGuard`): server, servlets, `ApiImageDecoder`, `ExifOrientation`, `JwtAuth`, `TokenAuth`, `Authenticator`, `Caller`, `Quota`, `Admission`, `EngineHost`, `EngineRecognizer`, ...
* `ocr-api/src/test` (6): `ApiServerTest`, `ImageParityTest`, `JwtAuthTest`, `JwtTestSupport`, `ProductionGuardTest`, `QuotaTest`
* `deploy/` (17; adds `compose.staging.yaml` and `scripts/prod-config-check.sh`): `compose.yaml`, `compose.local.yaml`, `compose.prod.yaml`, `compose.staging.yaml`, `compose.staging-token.yaml`, `compose.jwt.yaml`, `caddy/{Caddyfile,Caddyfile.local,common.caddy}`, `.env.example`, `.gitignore`, `RUNBOOK.md`, `RELEASE_READINESS.md`, `scripts/{proxy-check,compose-check,compose-jwt-check}.sh`

Scans run on that set: no private keys, JWTs, cloud keys, personal paths or e-mail addresses; no `.onnx`, `.jar`, `.zip`, `.png/.jpg`, `.pem` or other binaries (the 333 KB `onnxruntime-ThirdPartyNotices.txt` is the largest file); build outputs (`ocr-api/build`, `.gradle`) are git-ignored. Test credentials and the local test issuer's keys are generated at run time in temp directories and removed.

### 1.2 Release evidence checklist (all required before a release is called a release)

- [ ] Reviewer approval of the diff above; separate commit(s) on a reviewed branch (not done: nothing is committed).
- [ ] `./gradlew -p ocr-api cleanTest test` green **from the committed checkout** (60 tests passed locally on the working tree).
- [ ] Image built from that checkout with `SOURCE_DIRTY=no` and `SOURCE_REV=<full SHA>`; the label and the provenance recorded.
- [ ] `http-smoke.sh`, `jwt-smoke.sh`, `prod-config-check.sh`, `compose-check.sh`, `compose-jwt-check.sh` re-run against that image (results attached).
- [ ] **Separate registry approval**, then push and capture the immutable **manifest digest** (`<registry>/<repository>@sha256:<manifest-digest>`); a local image ID is never used as a registry reference.
- [ ] The model hash set recorded next to the application digest (section 2.1 table) and `sha256sum -c` run on the VPS copy.
- [ ] Notices: the shipped `THIRD-PARTY-NOTICES.txt` hash recorded; model-permission decision recorded (2.1).
- [ ] **The current local images are not releases**: `notebook-ai-ocr-api:p4` (`4a92b228...`), the Compose-built `notebook-ai-ocr-api:local` (`00bfaf35...`) and `:latest` (`ef2271be...`) were all built from a dirty tree and have no registry digest.

## 2. Rights and notices

### 2.1 Detector and recognizer models

| | Detector | Recognizer |
|---|---|---|
| Publisher / source | `PaddlePaddle` org on Hugging Face: `PaddlePaddle/PP-OCRv6_small_det_onnx` | `PaddlePaddle/PP-OCRv6_small_rec_onnx` |
| Pinned commit (verified on the API: author PaddlePaddle, not gated, tags `license:apache-2.0`, `arxiv:2606.13108`) | `28fe5895c24fd108c19eb3e8479f4ab385fbfc62` (2026-06-18) | `b8f84f0b80c529de40b4fbb3544b84fa7233a513` (2026-06-18) |
| Download source | `tools/download-models.sh` (pinned `resolve/<commit>/inference.onnx` and `inference.yml`) | same |
| Files and SHA-256 (`models/checksums.sha256`) | `det.onnx` (9,880,512 B) `d73e0058b7a8086bbd57f3d10b8bcd4ff95363f67e06e2762b5e814fe9c9410e`; `det.yml` `193f435274bf9f0b5f71a929bbfbcf148282df7e633b34e7c373e8f44741b516` | `rec.onnx` (21,159,378 B) `5435fd747c9e0efe15a96d0b378d5bd157e9492ed8fd80edf08f30d02fa24634`; `rec.yml` `ab078671bb49f06228eadccd34f1bb501e157f7a047095ffb943ba81512c77d1` |
| License evidence | model card front matter `license: apache-2.0` at that commit (retrieved 2026-12-03); repo tree at the commit: `.gitattributes`, `README.md`, `inference.json`, `inference.onnx`, `inference.yml` (**no LICENSE, no NOTICE**); the card's license badge links to `./LICENSE`, which does not exist | same |

The Apache-2.0 text of the upstream **PaddleOCR code** repository (`third-party/PaddleOCR-LICENSE`, which has no NOTICE file) is context only and is **not** used as evidence for the model weights.

The publisher's pinned [detector tree](https://huggingface.co/PaddlePaddle/PP-OCRv6_small_det_onnx/tree/28fe5895c24fd108c19eb3e8479f4ab385fbfc62) and [recognizer tree](https://huggingface.co/PaddlePaddle/PP-OCRv6_small_rec_onnx/tree/b8f84f0b80c529de40b4fbb3544b84fa7233a513) still show the `apache-2.0` label and no separate license or notice file. The [Apache-2.0 text](https://www.apache.org/licenses/LICENSE-2.0) is the legal reference, not evidence that additional terms do or do not apply to these specific exports. Record the owner's or counsel's approval of the exact revisions and server-only scope, or attach the publisher's written confirmation, before changing the hosted-inference gate. Approval for serving OCR output does not clear redistribution of the files.

| Use | Status | Reasoning |
|---|---|---|
| Private testing by named testers | **CLEARED WITH EVIDENCE** | the publisher explicitly declares Apache-2.0 for these exact repositories; use is permitted |
| Hosted inference for external users (the mobile app) | **NEEDS APPROVAL** | Apache-2.0 would permit use as a service, but the only evidence is a metadata declaration: no license text or copyright holder line in the repos, nothing about training-data restrictions. The project owner (or counsel) must accept that declaration or obtain written confirmation (Appendix A). **Keep external hosted use blocked until decided.** |
| Redistribution of the model files (inside an image, an APK, an installer) | **BLOCKED** | Apache-2.0 redistribution requires the license text and notices to accompany the files, and the model repos provide none to reproduce. Not triggered by the current design: models are **mounted at run time, never baked**. Mounting them outside the image does not create rights; it only avoids redistributing them. The desktop installers and the Android proof APK that bundle the models fall under this row and are out of scope here |

### 2.2 `com.adobe.xmp:xmpcore:6.1.11`

* **How it entered the API:** `metadata-extractor 2.19.0` (used by the desktop image adapter for the EXIF Orientation tag) depends on it; `gradle dependencyInsight` showed the single path `runtimeClasspath -> metadata-extractor:2.19.0 -> xmpcore:6.1.11`.
* **Exact artifact:** `xmpcore-6.1.11.jar`, SHA-256 `8f7033c579b99fa0d9d6ddcb9448875b5e4b577c350002278ce46997d678b737` (142,953 bytes; identical in the Gradle cache and the shipped image). Contents: `META-INF/MANIFEST.MF` + 59 classes. **No LICENSE, NOTICE or copyright text in the jar.** Manifest: `Bundle-License: https://opensource.org/licenses/BSD-3-Clause`, vendor "Adobe Systems Incorporated".
* **Maven metadata** (POM SHA-256 `719118182102c2533e92a2f67c03510264e6160571a738ac863e75712417323d`): license label "The BSD 3-Clause License (BSD3)"; project URL `https://www.adobe.com/devnet/xmp/library/eula-xmp-library-java.html` (**now HTTP 404**); SCM on Adobe's private corporate git; developer "Priyanka Gupta, adobe". No sources or javadoc jar on Maven Central (404).
* **Adobe notice text found:** only a Wayback Machine capture (2021-06-16) of that EULA page: a BSD-3-style text "Copyright (c) 2009, Adobe Systems Incorporated" for an older "XMP Toolkit for Java" download whose page title says "ActionScript". The separate `adobe/XMP-Toolkit-SDK` repository has a BSD-3 text "Copyright (c) 2020, Adobe", but that is a different (C++) product.
* **Missing:** a notice that provably belongs to **6.1.11**: the copyright year(s)/holder line to reproduce for this binary, and a confirmation that the 2009 text applies to the 2020-era build. A POM label alone is not clearance of the notice obligation.
* **Decision:** the notice cannot be confirmed, so an **API-only replacement** was implemented (no JAR exclusion trick; no desktop change):
  * `ExifOrientation` reads only tag 0x0112 from a JPEG APP1 "Exif" segment or a PNG `eXIf` chunk, bounds-checked; `ApiImageDecoder` mirrors the desktop adapter's decode steps; `ImageInspector` (header-only dimension and pixel checks before any decode) never used metadata-extractor.
  * The unmodified desktop adapter + metadata-extractor are compiled into the **test** source set only, as the oracle.
* **Evidence that behavior is preserved** (`ImageParityTest`, 6 tests, plus containers): every EXIF orientation 1-8 in both byte orders (also with an XMP APP1 segment first); odd values (0, 9, 255, 65535, wrong type/count); PNG `eXIf` 1-8; ARGB, gray, RGB, BGR PNGs; the print fixture; the real EXIF-rotated photo `samples/handwriting-test.jpg` (1800x4000 after rotation): **identical width, height and every pixel byte** to the desktop adapter; 3,000 damaged/truncated inputs never throw. In the rebuilt image: exact print-fixture text (JPEG and PNG), pre-decode 413 for the 3000x3000 PNG, 43 smoke checks and 44 Compose checks pass.
* **Result in the image:** `find / -iname '*xmpcore*' -o -iname '*metadata-extractor*'` -> 0; no `com/adobe/internal/xmp` or `com/drew` classes in any jar.
* **Status:** **CLEARED WITH EVIDENCE** for the API image (dependency removed and replacement verified). Residual risk: orientation parity for exotic metadata layouts that metadata-extractor handles but the minimal reader does not (for example EXIF in other containers, or a second IFD); such images fall back to "normal" orientation. Real phone-photo orientation remains a listed gap.
* **Out of scope and still open:** the **desktop distribution** (installers, `build.gradle`) still bundles xmpcore; `packaging/licensing-status.json` keeps it unresolved and release-blocking for desktop releases.

### 2.3 Other components in the API image

Verified inside the built image (`/opt/nbai-api/licenses/`): `THIRD-PARTY-NOTICES.txt` (hash equal to the repository copy), `Apache-2.0.txt` (apache.org text, SHA-256 `cfc7749b...`), `EPL-2.0.txt` (eclipse.org text), `MIT-slf4j-QOS.ch.txt` and `NOTICE-jackson-core.txt` (extracted from the jars), `MIT-onnxruntime-Microsoft.txt`, `onnxruntime-ThirdPartyNotices.txt` (unmodified from the ONNX Runtime jar), `NOTICE-jetty-12.0.16.txt` and `LICENSE-jakarta-servlet-api-6.0.0.md` (upstream tags), the project's BSD-3 text.

| Component | License used | Status |
|---|---|---|
| Jetty 12.0.16 (7 jars) | EPL-2.0 OR Apache-2.0 (project NOTICE); used under Apache-2.0 | CLEARED WITH EVIDENCE (notice + texts ship) |
| Jakarta Servlet API 6.0.0 | EPL-2.0 OR GPL-2.0 w/ Classpath Exception; used under EPL-2.0 | CLEARED WITH EVIDENCE |
| Jackson-core 2.18.2 | Apache-2.0 (+ NOTICE) | CLEARED WITH EVIDENCE |
| Nimbus JOSE+JWT 9.47 (bundles shaded Gson 2.11.0 and jcip-annotations 1.0-1) | Apache-2.0 (POM) | CLEARED WITH EVIDENCE |
| SLF4J 2.0.16 | MIT | CLEARED WITH EVIDENCE |
| ONNX Runtime 1.22.0 | MIT + its ThirdPartyNotices | CLEARED WITH EVIDENCE |
| Temurin 21 JRE / Ubuntu 24.04 base | GPL-2.0+CPE / per-package; legal files live in the base image | noted (obligations of the base image stay with the base image) |
| Caddy 2.11.9 (separate proxy image) | Apache-2.0 | NEEDS APPROVAL only if the proxy image is redistributed; it is pulled by digest, not rebuilt |

## 3. Production authentication and quotas

Implemented and verified locally (details and limits in `ocr-api/AUTH.md`): JWT access-token validation with Nimbus (signature, issuer, audience, expiry, scope, RS256/ES256 only), caller identity from `iss`+`sub`, fail-closed startup with no fallback to the staging token, JWKS as a local file with reload/rotation/stale behavior (no egress opened), per-caller sliding-window quota returning 429 + `Retry-After`, distinct from the engine's `503 busy`.
Evidence (Phase 5B): 60 module tests; `jwt-smoke.sh` 64 PASS (including same-mtime key retirement, freshness and `--network none`); `prod-config-check.sh` 23 PASS; real Compose with `compose.jwt.yaml` 26 PASS; the staging-token path re-verified (43 container checks, 44 Compose checks).
The host-side OIDC key publisher and hourly timer are provided in `deploy/scripts/publish_jwks.py` and `deploy/systemd/`; they have not been configured or run on the VPS. **Open (NEEDS APPROVAL):** identity provider and Android client registration, verifying the real publisher schedule and token flow, quota numbers (30 per 60 s is a placeholder), and real-device behavior. Neither Compose nor TLS solves these.

## 4. Hostinger readiness

### 4.1 Inputs still missing (do not guess, do not purchase)

VPS **CPU architecture** (the image is linux/amd64 only; ARM64 would need its own build and test) · **vCPU count** · **RAM** and swap policy · disk · Ubuntu release · Docker Engine and Compose plugin versions on the VPS · the **DNS hostname** and DNS access · the **registry** (name, visibility, who pushes) · **named staging testers** and their networks · **identity provider** details (issuer, audience, client id, redirect URI, key-rotation schedule) · quota policy owner · who holds the staging token and the on-call contact · hosted-model permission decision.

### 4.2 Carry-forward measurements (local, linux/amd64, 5 vCPU host with other containers running; not VPS numbers)

| Setting | print 900x500 median | generated 1600x1250 (2 MP) median | Source |
|---|---|---|---|
| no CPU cap, direct | 340-362 ms | 716-724 ms | Phase 2 |
| `--cpus 5`, direct | 428 ms | 720 ms | Phase 3 comparison (8 requests) |
| **`--cpus 2`, direct** | 859 ms | 1366 ms | Phase 3 comparison (8 requests) |
| `--cpus 2`, through the proxy (TLS handshake per request) | 785 ms (n=20) | 1462 ms (n=5) | Phase 3 |

API container memory peak at a 2 GiB cap: 190 MiB idle, 630 MiB after 20 print scans, 896-913 MiB after five 2 MP scans; proxy about 20 MiB. A 1 GiB cap peaked at 931 MiB (no headroom; not sizing approval). Two clients overlapping passed; **sustained load and soak are unverified**. A 2 vCPU limit roughly doubles OCR time: choose vCPUs deliberately.

### 4.3 Staging sizing test (to run on the real VPS after approval; define, do not run now)

Goal: decide VPS size and API/proxy limits from measurement, with headroom. Setup: the exact release digest and model set, the private staging Compose pair (`compose.yaml` + `compose.staging.yaml`), TLS on, run from an authorized tester machine over the real network path; the host otherwise idle except the normal stack. Record host facts first (CPU model, vCPU, RAM, swap, kernel, Docker, Compose). Test caller quotas separately with `compose.yaml` + `compose.prod.yaml` in a restricted JWT environment after the real provider is ready; never add a staging or local auth overlay to production.

1. **Inputs (public or synthetic only):** the committed print fixture (450,000 px); a generated 2,000,000-pixel image (the print fixture on a white 1600x1250 canvas, as in `measure.sh`); a mid-size 1,000,000-pixel image; a JPEG variant of each. Never private notebook images.
2. **Warm-up and idle:** start fresh, wait 60 s, record API, proxy and host memory at idle.
3. **Repeated near-limit scans:** >= 100 sequential 2 MP requests in one container lifetime plus >= 100 print requests; record per-request client latency (p50, p95, p99, max), API-side `ms`, and `memory.current`/`memory.peak` of API and proxy every 5 s (growth over time reveals leaks); host `MemAvailable` and swap use.
4. **Controlled overload:** 2, 4, 8 and 16 concurrent clients for 5 minutes each: the share of `200`, `503 busy` and errors; latency percentiles of accepted requests; confirm the single slot (max concurrent engine calls = 1), that busy responses stay fast, memory stays flat, and no OOM kill occurs. Repeat with one caller and then several callers in the restricted JWT environment at the candidate production quota to confirm 429 behavior and Retry-After.
5. **Recovery and restart:** stop with a request in flight, restart, readiness time, first-request latency after restart; verify the quota reset on restart is acceptable.
6. **Headroom criteria (proposed; the team decides):** API `memory.peak` <= 70 percent of its limit; host `MemAvailable` >= 25 percent of RAM and no swap use during overload; no OOM kills; p95 accepted-request latency within the product's target; CPU saturation observed and a vCPU count chosen from it. Report the host, image digest, dimensions, repeat counts and the method for every number, and label them as that VPS only.
7. Do not extrapolate to other hosts, ARM64 or Windows/WSL 2.

### 4.4 Release sequence (each arrow is a separate approval or hold point)

approve the source diff (section 1) -> commit the reviewed source -> build and test from that checkout (tests, scripts in 1.2, `SOURCE_DIRTY=no`) -> **separate registry approval** -> push; record the immutable **manifest digest** and the model hash set (2.1) -> **separate VPS staging approval** (inputs in 4.1 complete, models verified on the host, secrets provisioned, DNS and firewall reviewed) -> staging deploy with the restricted smoke test and the sizing test (4.3) -> separate go-live approval for public access (identity provider live, quotas set, model permission decided, rollback rehearsed). Rollback keeps the previous digest + compatible model set + Compose/proxy config (`RUNBOOK.md` section 10).

### 4.5 Unresolved decisions (owners to be named)

1. Hosted-model permission: accept the Apache-2.0 declaration or obtain written confirmation (Appendix A). 2. Identity provider selection and client registration. 3. Quota values and window, and whether single-instance in-memory quotas are acceptable at launch. 4. VPS architecture, vCPU and RAM after the sizing test. 5. Registry choice and image retention. 6. Whether the desktop distribution's xmpcore issue is resolved separately (it is not part of the API). 7. Whether the Caddy image is pinned by digest and mirrored.

## Appendix A: draft permission request (to the model publisher; not sent)

> **To:** PaddlePaddle / PaddleOCR maintainers, `paddleocr@baidu.com` (listed in their [project metadata](https://github.com/PaddlePaddle/PaddleOCR/blob/main/pyproject.toml))
> **Subject:** Confirmation of license terms for PP-OCRv6_small ONNX models (hosted inference use)
>
> We plan to run `PaddlePaddle/PP-OCRv6_small_det_onnx` (commit `28fe5895c24fd108c19eb3e8479f4ab385fbfc62`) and `PaddlePaddle/PP-OCRv6_small_rec_onnx` (commit `b8f84f0b80c529de40b4fbb3544b84fa7233a513`) unmodified, as a server-side OCR service for a mobile notes application used by external users. The model files are not distributed to users or bundled in the app.
> The model cards declare `license: apache-2.0`, but the repositories contain no LICENSE or NOTICE file and the card's license badge links to a missing `./LICENSE`. Could you please confirm in writing:
> 1. that the Apache License 2.0 applies to the model weights and configuration files in these two repositories (`inference.onnx`, `inference.yml`);
> 2. the copyright holder name and any notice text you want reproduced if the files are ever redistributed;
> 3. whether operating them as a hosted inference service for third parties is permitted under that license;
> 4. whether any restrictions apply that derive from the training data or its licenses.
> We would attribute the models to PaddlePaddle in our notices. Thank you.

## Appendix B: evidence artifacts

xmpcore jar `8f7033c579b99fa0d9d6ddcb9448875b5e4b577c350002278ce46997d678b737`; xmpcore POM `719118182102c2533e92a2f67c03510264e6160571a738ac863e75712417323d`; nimbus-jose-jwt-9.47 `8f5b5843c44753fb04441c798e1778e275dae9347f57ea11e67cf0fb1ad9fd35`; Apache-2.0 text `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30`; EPL-2.0 text `0becf16567beb77fa252b7664631dd177c8f9a1889e48995b45379c7130e5303`; shipped `THIRD-PARTY-NOTICES.txt` `dfbc62bce62a933349c9f98ba6a4bd55d509975732621c3a2bd07e8b83addaa3`; images (all dirty-source, local): `notebook-ai-ocr-api:p4` `sha256:4a92b228461835cae56bc5dc733fd5a53786fbe3f7ffc7ce0d5488b179fc8021`, Compose-built `:local` `sha256:00bfaf35208b18cc359c938b9c41af1d45d99be1fdd28aefa111f9b1877cea11`.
