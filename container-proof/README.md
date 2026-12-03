# Container proof (Phase 1 of the hosted-OCR plan)

Private proof that the existing OCR engine, the ONNX Runtime native library, the verified models and the desktop image adapter work together in a Linux
container. **It is not a deployment**: no server, no port, no credentials, no network at runtime, no models or fixtures in the image.

* `ContainerProof.java` contains no recognition logic. It verifies the mounted models, opens `OcrEngine`, decodes through the **unmodified**
  `src/main/java/notebookai/ocr/DesktopImageIO.java` (staged into the build by `stageAdapter`, not copied), and reports PASS/FAIL.
  It never prints OCR text or image bytes (single-image mode prints size, region count and a SHA-256 of the text).
* Separate Gradle build (like `android-proof/`); the desktop build, JavaFX and installers are not involved.
* Build context is an allowlist (`../.dockerignore`): the wrapper, `engine/`, this directory and `DesktopImageIO.java` only.

## Commands (Linux/Ubuntu with Docker Engine; run from the repository root, as your normal user)

Models must already be provisioned and verified (`make models`, or `sh tools/download-models.sh`; nothing here fetches them).

```sh
# 1. build (network: base images, Gradle distribution and Maven dependencies, build time only)
docker build -f container-proof/Dockerfile -t notebook-ai-ocr-proof \
  --build-arg SOURCE_REV="$(git rev-parse HEAD)" \
  --build-arg SOURCE_DIRTY="$(test -n "$(git status --porcelain)" && echo yes || echo no)" .

# 2. full proof: read-only models and fixtures, no network, non-root, read-only root filesystem
docker run --rm --network none --read-only --tmpfs /tmp:rw,exec,size=256m \
  --cap-drop ALL --security-opt no-new-privileges --memory 2g \
  -v "$PWD/models:/models:ro" \
  -v "$PWD/src/test/resources/fixtures:/fixtures:ro" \
  -v "$PWD/samples:/photos:ro" \
  notebook-ai-ocr-proof

# 3. one image (prints dimensions, region count, text hash; exit 3 if the image cannot be decoded)
docker run --rm --network none -v "$PWD/models:/models:ro" -v "/path/to/dir:/in:ro" notebook-ai-ocr-proof --image /in/page.jpg
```

`/photos` is optional (the check is reported NOT RUN without it). Exit codes: 0 all required checks passed, 1 a required check failed,
2 models or fixtures missing/invalid (missing mount, checksum mismatch), 3 image problem.

**`/tmp` must be executable.** ONNX Runtime extracts its native library into the temp directory and loads it. Docker's `--tmpfs` is `noexec` by
default, which fails with `UnsatisfiedLinkError ... failed to map segment from shared object` (observed); hence `exec` above.

Windows (Docker Desktop, Linux containers, WSL 2): run the same commands from a WSL shell. **Not executed** by the author. A PowerShell form would
need `${PWD}` in place of `$PWD` and the same `-v` mounts; also not executed.

## What it checks

| Check | How |
|---|---|
| non-root, read-only mounts, no network | uid from `/proc`, a create-file probe on each mount, interface list |
| model checksums, native init | `ModelAssets.verify()`, `OcrEngine.open` |
| public print fixture | fixture SHA-256, then exact equality with `print-900x500.expected.txt` minus its trailing newline (same rule as the Android proof); no tolerance |
| repeated inference, one session | 5 calls on one engine: identical text and region count, per-call milliseconds |
| close / reopen | idempotent `close()`, `OcrException` after close, reopen reproduces the expected text |
| orientation | generated JPEGs with EXIF tags 2-8 vs the pure-permutation reference (mirrors `DesktopImageIOTest`, **not** the Android suite); the public `handwriting-test.jpg` decodes to 1800x4000 |
| failure paths | run with no `/models`, with a disposable copy of the models with one byte altered, and `--image` with a corrupt, unsupported, missing and unreadable file |

Memory numbers come from `/proc/self/status` (`VmRSS`, `VmHWM`) and the container cgroup (`memory.current`, `memory.peak`), sampled after open, after the
repeats and after the large photo. They are single local samples, **not** a production limit.

NOT covered: real phone photos with camera EXIF, a 12 MP photo, concurrent requests, ARM64, Windows/WSL 2, the Hostinger host.
