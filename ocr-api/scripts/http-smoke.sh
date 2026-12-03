#!/usr/bin/env bash
# Real-engine HTTP checks against the API CONTAINER (Phase 2). Local/private only: publishes to 127.0.0.1, uses a freshly generated throwaway token,
# public fixtures and generated images only, a disposable copy of the models for the altered-model case. Prints PASS/FAIL, never OCR text.
#   ocr-api/scripts/http-smoke.sh            # needs: docker, curl, python3 with Pillow; image notebook-ai-ocr-api already built
# Env: IMAGE (default notebook-ai-ocr-api)  PORT (default 18080)  MEM (default 2g)  OUT (log directory, default a temp dir)
set -u
IMAGE=${IMAGE:-notebook-ai-ocr-api}
PORT=${PORT:-18080}
MEM=${MEM:-2g}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
W=$(mktemp -d); chmod 700 "$W"
OUT=${OUT:-$W}; mkdir -p "$OUT"
FX="$ROOT/src/test/resources/fixtures"
BASE="http://127.0.0.1:$PORT"
FAILS=0
TOKEN=$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')
printf '%s\n' "$TOKEN" > "$W/token"; chmod 444 "$W/token"   # readable by the container user; the 0700 parent keeps other host users out
cleanup() { docker rm -f nbai-api-smoke >/dev/null 2>&1; rm -rf "$W"; }
trap cleanup EXIT

pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; FAILS=$((FAILS+1)); }
check() { if [ "$2" = "$3" ]; then pass "$1"; else fail "$1 (got $2, want $3)"; fi; }

start() { # $1 = models dir or "" (no mount)
  docker rm -f nbai-api-smoke >/dev/null 2>&1
  local m=(); [ -n "$1" ] && m=(-v "$1:/models:ro")
  docker run -d --name nbai-api-smoke --read-only --tmpfs /tmp:rw,exec,size=256m --cap-drop ALL --security-opt no-new-privileges \
    --memory "$MEM" -p "127.0.0.1:$PORT:8080" "${m[@]}" -v "$W/token:/run/secrets/nbai_api_token:ro" "$IMAGE" >/dev/null
}
wait_live() { for _ in $(seq 1 60); do [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health/live")" = 200 ] && return 0; sleep 0.5; done; return 1; }
wait_ready() { for _ in $(seq 1 120); do [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health/ready")" = 200 ] && return 0; sleep 0.5; done; return 1; }
code() { curl -s -o "$W/body" -w '%{http_code}' "$@"; }
jget() { python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(eval(sys.argv[2]))' "$W/body" "$1" 2>/dev/null; }
auth=(-H "Authorization: Bearer $TOKEN")

python3 - "$FX/print-900x500.png" "$W" <<'E'
import sys, io
from PIL import Image
src, w = sys.argv[1], sys.argv[2]
im = Image.open(src).convert("RGB")
c = Image.new("RGB", (1600, 1250), "white"); c.paste(im, (350, 375)); c.save(w + "/near-limit-1600x1250.png")   # exactly 2,000,000 px
Image.new("L", (3000, 3000), 255).save(w + "/bomb-3000x3000.png")                                           # 9 MP, tiny encoded
Image.new("RGB", (5000, 200), "white").save(w + "/too-wide.png")                                       # 1 MP but wider than 4096
Image.open(src).convert("RGB").save(w + "/print.jpg", quality=95)
open(w + "/notimage.png", "wb").write(b"not an image at all")
open(w + "/corrupt.png", "wb").write(open(src, "rb").read()[:40] + b"\0" * 300)
# a multipart body larger than the body limit, for the no-Content-Length test
b = "XBOUNDARY"; body = ("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"a.png\"\r\nContent-Type: image/png\r\n\r\n" % b).encode() + b"\0" * (8 * 1024 * 1024) + ("\r\n--%s--\r\n" % b).encode()
open(w + "/huge.multipart", "wb").write(body)
E

echo "== 1. models present: readiness, fixture over HTTP"
start "$ROOT/models"; wait_live && pass "liveness answers" || fail "liveness"
wait_ready && pass "readiness 200 after verified models loaded" || fail "readiness"
check "non-root" "$(docker exec nbai-api-smoke sh -c 'id -u')" 10001
check "unauthenticated -> 401" "$(code -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 401
curl -s -D "$W/h" -o /dev/null -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr"; grep -qi '^www-authenticate: bearer' "$W/h" && pass "401 carries a Bearer challenge" || fail "challenge"
check "wrong token -> 401" "$(code -H 'Authorization: Bearer wrongwrongwrongwrongwrongwrong' -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 401
check "print fixture over HTTP -> 200" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 200
EXPECTED="$FX/print-900x500.expected.txt"
python3 - "$W/body" "$EXPECTED" <<'E' && pass "rawText equals the committed expected text exactly" || fail "rawText differs from the committed expected text"
import json, sys
d = json.load(open(sys.argv[1])); exp = open(sys.argv[2], encoding="utf-8").read()
exp = exp[:-1] if exp.endswith("\n") else exp
assert d["outcome"] == "recognized" and d["rawText"] == exp and sorted(d) == ["outcome", "rawText", "requestId"]
E
check "same fixture as JPEG upload -> 200" "$(code "${auth[@]}" -F "image=@$W/print.jpg;type=image/jpeg" "$BASE/v1/ocr")" 200
check "text file -> 415" "$(code "${auth[@]}" -F image=@"$W/notimage.png" "$BASE/v1/ocr")" 415
check "corrupt PNG -> 400" "$(code "${auth[@]}" -F image=@"$W/corrupt.png" "$BASE/v1/ocr")" 400
check "duplicate image parts -> 400" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 400
check "unexpected extra part -> 400" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" -F note=hello "$BASE/v1/ocr")" 400
check "missing image part -> 400" "$(code "${auth[@]}" -F note=hello "$BASE/v1/ocr")" 400
check "JSON body -> 415" "$(code "${auth[@]}" -H 'Content-Type: application/json' -d '{}' "$BASE/v1/ocr")" 415
check "9 MP PNG (tiny file) -> 413" "$(code "${auth[@]}" -F image=@"$W/bomb-3000x3000.png" "$BASE/v1/ocr")" 413
check "  ... code" "$(jget "d['error']['code']")" image_pixels_exceeded
check "5000x200 PNG (1 MP, too wide) -> 413" "$(code "${auth[@]}" -F image=@"$W/too-wide.png" "$BASE/v1/ocr")" 413
check "  ... code" "$(jget "d['error']['code']")" image_dimensions_exceeded
check "8 MiB body, Content-Length declared -> 413" "$(code "${auth[@]}" -H 'Content-Type: multipart/form-data; boundary=XBOUNDARY' --data-binary @"$W/huge.multipart" "$BASE/v1/ocr")" 413
check "8 MiB body, chunked (no Content-Length) -> 413" "$(code "${auth[@]}" -X POST -H 'Content-Type: multipart/form-data; boundary=XBOUNDARY' -H 'Transfer-Encoding: chunked' -T - "$BASE/v1/ocr" < "$W/huge.multipart")" 413
check "GET /v1/ocr -> 405" "$(code "${auth[@]}" "$BASE/v1/ocr")" 405

echo "== 2. overlap on the real engine (serialized, busy, recovery)"
( curl -s -o "$W/first" -w '%{http_code}' "${auth[@]}" -F image=@"$W/near-limit-1600x1250.png" "$BASE/v1/ocr" > "$W/first.code" ) &
sleep 0.4
check "overlapping request -> 503" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 503
check "  ... code" "$(jget "d['error']['code']")" busy
check "readiness stays 200 while busy" "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health/ready")" 200
wait; check "first (near-limit) request -> 200" "$(cat "$W/first.code")" 200
check "admission recovered -> 200" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 200

echo "== 3. graceful shutdown with a request in flight, then restart"
( curl -s -o /dev/null -w '%{http_code}' "${auth[@]}" -F image=@"$W/near-limit-1600x1250.png" "$BASE/v1/ocr" > "$W/inflight.code" ) &
sleep 0.25; docker kill -s TERM nbai-api-smoke >/dev/null   # timing-sensitive: the probe must land while the call is still running
during=$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")
wait; check "in-flight request completes during shutdown -> 200" "$(cat "$W/inflight.code")" 200
[ "$during" = 503 ] && [ "$(jget "d['error']['code']")" = shutting_down ] && pass "new request during shutdown -> 503 shutting_down" || fail "during shutdown got $during"
sleep 2; docker logs nbai-api-smoke 2>&1 | grep -q 'engine closed' && pass "engine closed only after the call returned (log)" || fail "shutdown log"
rc=$(docker wait nbai-api-smoke); [ "$rc" = 0 ] || [ "$rc" = 143 ] && pass "exited on SIGTERM (code $rc; 143 = 128+SIGTERM after the shutdown hook ran)" || fail "exit code $rc"
start "$ROOT/models"; wait_ready && pass "restart restores readiness" || fail "restart readiness"
check "OCR works after restart" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 200
docker logs nbai-api-smoke > "$OUT/container-1.log" 2>&1
if grep -q "$TOKEN" "$OUT/container-1.log"; then fail "token found in container log"; else pass "token not in container log"; fi
grep -q 'print-900x500' "$OUT/container-1.log" && fail "client filename in container log" || pass "client filename not in container log"

echo "== 4. models missing / altered: OCR unavailable"
start ""; wait_live
sleep 3
check "missing models: readiness 503" "$(curl -s -o "$W/body" -w '%{http_code}' "$BASE/health/ready")" 503
check "  ... reason" "$(jget "d['reason']")" models_unavailable
check "missing models: OCR -> 503" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 503
check "  ... code" "$(jget "d['error']['code']")" models_unavailable
cp -r "$ROOT/models" "$W/models-bad"; printf 'X' | dd of="$W/models-bad/rec.yml" bs=1 seek=100 conv=notrunc 2>/dev/null
start "$W/models-bad"; wait_live; sleep 3
check "altered models: readiness 503" "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health/ready")" 503
check "altered models: OCR -> 503" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 503
docker logs nbai-api-smoke 2>&1 | grep -q 'checksum' && pass "log names the checksum failure" || fail "no checksum message in log"

echo "== 5. no token file: refuses to start (fail closed)"
docker rm -f nbai-api-smoke >/dev/null 2>&1
docker run --rm --read-only --tmpfs /tmp:rw,exec,size=64m --cap-drop ALL -v "$ROOT/models:/models:ro" "$IMAGE" >"$W/notoken.out" 2>&1; check "exit code without a token" "$?" 2

echo "== result"
[ "$FAILS" = 0 ] && echo "RESULT PASS" || echo "RESULT FAIL ($FAILS)"
exit "$FAILS"
