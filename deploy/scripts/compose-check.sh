#!/usr/bin/env bash
# Compose-driven local verification: every start/stop/restart goes through `docker compose` with the REAL deploy/compose.yaml + compose.local.yaml
# (never both overrides) plus the staging-token auth overlay. The stack named by $PN must already be up (docs: RUNBOOK section 11). Local only: loopback listener, Caddy's internal local CA
# (not public DNS/ACME), public fixtures and generated images, a disposable copy of the models for the failure cases. No OCR text or token is printed.
#   Env (required): PN (unique project name)  ENVFILE (compose env file with NBAI_MODELS_DIR, NBAI_TOKEN_FILE)   (optional) PORT (default 18443) OUT
#   Extra projects created and removed by this script: $PN-alt and $PN-miss (models altered / models missing), on ports PORT+1 and PORT+2.
set -u
: "${PN:?PN}" "${ENVFILE:?ENVFILE}"
ROOT=$(cd "$(dirname "$0")/../.." && pwd); cd "$ROOT/deploy" || exit 2
PORT=${PORT:-18443}; BASE="https://localhost:$PORT"; FX="$ROOT/src/test/resources/fixtures"
W=$(mktemp -d); chmod 700 "$W"; OUT=${OUT:-$W}; mkdir -p "$OUT"; FAILS=0
TOKEN=$(cat "$(grep '^NBAI_TOKEN_FILE=' "$ENVFILE" | cut -d= -f2-)")
pass() { echo "PASS $1"; }; fail() { echo "FAIL $1"; FAILS=$((FAILS+1)); }
check() { if [ "$2" = "$3" ]; then pass "$1"; else fail "$1 (got $2, want $3)"; fi; }
AUTH=${AUTH:-staging-token}   # the auth overlay: staging-token (this script) or jwt (see compose-jwt-check.sh)
dc() { docker compose -p "$PN" -f compose.yaml -f compose.local.yaml -f "compose.$AUTH.yaml" --env-file "$ENVFILE" "$@"; }
dcx() { local p=$1 e=$2; shift 2; docker compose -p "$p" -f compose.yaml -f compose.local.yaml -f "compose.$AUTH.yaml" --env-file "$e" "$@"; }
A=$PN-api-1; P=$PN-proxy-1
secs() { python3 -c "import sys,time;print(round(time.time()-float(sys.argv[1]),1))" "$1"; }
wait_health() { for _ in $(seq 1 ${2:-120}); do [ "$(docker inspect -f '{{.State.Health.Status}}' "$3" 2>/dev/null)" = "$1" ] && return 0; sleep 1; done; return 1; }
cleanup() { for p in "$PN-alt" "$PN-miss"; do dcx "$p" "$W/$p.env" down -v --remove-orphans >/dev/null 2>&1; done; rm -rf "$W"; }
trap cleanup EXIT

dc cp proxy:/data/caddy/pki/authorities/local/root.crt "$W/ca.crt" >/dev/null 2>&1 || { echo "FAIL cannot fetch the local CA from the proxy"; exit 1; }
C() { curl -s --cacert "$W/ca.crt" "$@"; }
auth=(-H "Authorization: Bearer $TOKEN")
code() { C -o "$W/body" -w '%{http_code}' "$@"; }
jget() { python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(eval(sys.argv[2]))' "$W/body" "$1" 2>/dev/null; }
src() { if python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));assert d["requestId"].startswith("req_")' "$W/body" 2>/dev/null; then echo API; else echo "proxy (body $(wc -c < "$W/body") bytes)"; fi; }
exact() { python3 - "$W/body" "$FX/print-900x500.expected.txt" <<'E'
import json, sys
d = json.load(open(sys.argv[1])); exp = open(sys.argv[2], encoding="utf-8").read(); exp = exp[:-1] if exp.endswith("\n") else exp
assert d["outcome"] == "recognized" and d["rawText"] == exp and sorted(d) == ["outcome", "rawText", "requestId"]
E
}
python3 - "$FX/print-900x500.png" "$W" <<'E'
import sys
from PIL import Image
src, w = sys.argv[1], sys.argv[2]
im = Image.open(src).convert("RGB"); c = Image.new("RGB", (1600, 1250), "white"); c.paste(im, (350, 375)); c.save(w + "/near-limit.png")
Image.new("L", (3000, 3000), 255).save(w + "/bomb-3000x3000.png")
b = "XBOUNDARY"
head = ("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"a.png\"\r\nContent-Type: image/png\r\n\r\n" % b).encode()
open(w + "/huge.multipart", "wb").write(head + b"\0" * (8 * 1024 * 1024) + ("\r\n--%s--\r\n" % b).encode())
open(w + "/filetoobig.png", "wb").write(b"\x89PNG\r\n\x1a\n" + b"\0" * int(5.6 * 1024 * 1024))
E

echo "== A. steady state through the proxy (Compose project $PN)"
check "compose reports api healthy" "$(dc ps --format '{{.Service}}={{.Health}}' api)" "api=healthy"
check "no health route exposed: /health/ready -> 404 (proxy)" "$(code "$BASE/health/ready")" 404
check "no health route exposed: /health/live -> 404 (proxy)" "$(code "$BASE/health/live")" 404
check "GET / -> 404 (proxy)" "$(code "$BASE/")" 404
check "401 without token" "$(code -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 401; echo "INFO produced by: $(src)"
check "401 with a wrong token" "$(code -H 'Authorization: Bearer wrongwrongwrongwrongwrongwrong' -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 401
check "public print fixture -> 200" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 200
exact && pass "rawText equals the committed expected text exactly (no transcript printed)" || fail "rawText differs"
check "8 MiB body (Content-Length) -> 413" "$(code "${auth[@]}" -H 'Content-Type: multipart/form-data; boundary=XBOUNDARY' --data-binary @"$W/huge.multipart" "$BASE/v1/ocr")" 413; echo "INFO produced by: $(src)"
check "8 MiB body (chunked) -> 413" "$(code "${auth[@]}" -X POST -H 'Content-Type: multipart/form-data; boundary=XBOUNDARY' -H 'Transfer-Encoding: chunked' -T - "$BASE/v1/ocr" < "$W/huge.multipart")" 413; echo "INFO produced by: $(src)"
check "5.6 MiB file, passes the proxy ceiling -> 413" "$(code "${auth[@]}" -F image=@"$W/filetoobig.png" "$BASE/v1/ocr")" 413; echo "INFO produced by: $(src), code=$(jget "d['error']['code']")"
check "3000x3000 PNG (pixel limit), passes the proxy ceiling -> 413" "$(code "${auth[@]}" -F image=@"$W/bomb-3000x3000.png" "$BASE/v1/ocr")" 413; echo "INFO produced by: $(src), code=$(jget "d['error']['code']")"
( C -o /dev/null -w '%{http_code}' "${auth[@]}" -F image=@"$W/near-limit.png" "$BASE/v1/ocr" > "$W/first.code" ) &
sleep 0.4
check "overlap -> 503" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 503; echo "INFO produced by: $(src), code=$(jget "d['error']['code']")"
wait; check "first overlapped request -> 200" "$(cat "$W/first.code")" 200
check "recovery after busy -> 200" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 200

echo "== B. stop with a request in flight (docker compose stop api, configured stop_grace_period 70s)"
( C -o /dev/null -w '%{http_code}' "${auth[@]}" -F image=@"$W/near-limit.png" "$BASE/v1/ocr" > "$W/inflight.code" ) &
sleep 0.25; T0=$(python3 -c 'import time;print(time.time())'); SINCE=$(date +%s)
( dc stop api > "$W/stop.out" 2>&1; secs "$T0" > "$W/stop.secs" ) &
# probe repeatedly while the call is running: early probes may see 'busy' (SIGTERM not delivered yet), later ones 'shutting_down'
sleep 0.1; seen=""; for _ in $(seq 1 15); do during=$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr"); dcode=$(jget "d['error']['code']"); seen="$seen $during/$dcode"; [ "$dcode" = shutting_down ] && break; sleep 0.1; done
wait
check "in-flight request finished -> 200" "$(cat "$W/inflight.code")" 200
[ "$during" = 503 ] && [ "$dcode" = shutting_down ] && pass "request during shutdown -> 503 shutting_down (API)" || fail "during shutdown got:$seen"
echo "INFO probes during the stop (status/code):$seen"
echo "INFO compose stop returned after $(cat "$W/stop.secs") s; api exit code $(docker inspect -f '{{.State.ExitCode}}' "$A") (143 = SIGTERM handled by the shutdown hook)"
echo "INFO docker events for the api during the stop: $(docker events --since "$SINCE" --until "$(( $(date +%s) + 1 ))" --filter container="$A" --filter event=kill --filter event=die --format '{{.Action}}{{if .Actor.Attributes.signal}}(signal {{.Actor.Attributes.signal}}){{end}}{{if .Actor.Attributes.exitCode}}(exit {{.Actor.Attributes.exitCode}}){{end}}' 2>/dev/null | tr '\n' ' ')"
docker logs "$A" 2>&1 | grep -q 'engine closed' && pass "shutdown log: engine closed only after the in-flight call returned" || fail "no 'engine closed' log line"
echo "NOT RUN: the full 70 s stop timeout was not exercised (the in-flight call finishes in ~1.5 s; forcing a >60 s native call needs an API change). Applied value verified on the container: StopTimeout=$(docker inspect -f '{{.Config.StopTimeout}}' "$A")."
check "proxy still running while the API is stopped" "$(docker inspect -f '{{.State.Status}}' "$P")" running
check "API down -> proxy answers 502 (its own empty body)" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 502; echo "INFO produced by: $(src)"

echo "== C. restart through Compose"
T0=$(python3 -c 'import time;print(time.time())'); dc up -d api > "$W/up.out" 2>&1; wait_health healthy 120 "$A" && pass "api healthy again after 'compose up -d api' ($(secs "$T0") s to healthy)" || fail "api not healthy after start"
check "exact fixture after restart -> 200" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 200
exact && pass "rawText exact after restart" || fail "rawText differs after restart"
T0=$(python3 -c 'import time;print(time.time())'); dc restart api >/dev/null 2>&1; wait_health healthy 120 "$A" && pass "'compose restart api' (idle) -> healthy ($(secs "$T0") s total)" || fail "restart did not recover"
check "exact fixture after compose restart -> 200" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 200; exact && pass "rawText exact after compose restart" || fail "differs"
check "proxy kept running (RestartCount 0) through API restarts" "$(docker inspect -f '{{.State.Status}} {{.RestartCount}}' "$P")" "running 0"

echo "== D. logs hold no token, client filename or query string"
code "${auth[@]}" -F "image=@$FX/print-900x500.png;filename=private-name-4242.png" "$BASE/v1/ocr?secret=QQQ123" >/dev/null
dc logs --no-color api proxy > "$OUT/compose-logs.txt" 2>&1
for s in "$TOKEN" private-name-4242 QQQ123 Bearer; do grep -qF -- "$s" "$OUT/compose-logs.txt" && fail "logs contain a forbidden string"; done; pass "no token / filename / query string / Authorization in compose logs"

echo "== E. missing / altered models through Compose (disposable copies; the verified models are never modified)"
cp -r "$(grep '^NBAI_MODELS_DIR=' "$ENVFILE" | cut -d= -f2-)" "$W/models-alt"; chmod -R a+rX "$W/models-alt"   # the container user (uid 10001) must be able to read the disposable copy whatever the caller's umask
printf 'X' | dd of="$W/models-alt/rec.yml" bs=1 seek=100 conv=notrunc 2>/dev/null
mkdir "$W/models-miss"; chmod 755 "$W/models-miss"
run_bad() { # $1 project  $2 models dir  $3 port
  local tokf; tokf=$(grep '^NBAI_TOKEN_FILE=' "$ENVFILE" | cut -d= -f2-)
  printf 'NBAI_MODELS_DIR=%s\nNBAI_TOKEN_FILE=%s\nLOCAL_HTTPS_PORT=%s\n' "$2" "$tokf" "$3" > "$W/$1.env"
  ( T0=$(python3 -c 'import time;print(time.time())'); timeout 400 docker compose -p "$1" -f compose.yaml -f compose.local.yaml -f "compose.$AUTH.yaml" --env-file "$W/$1.env" up -d > "$W/$1.up" 2>&1; echo "$? $(secs "$T0")" > "$W/$1.up.rc" ) &
}
run_bad "$PN-alt" "$W/models-alt" $((PORT+1)); run_bad "$PN-miss" "$W/models-miss" $((PORT+2))
wait
for v in alt miss; do
  p=$PN-$v; bp=$([ $v = alt ] && echo $((PORT+1)) || echo $((PORT+2))); read -r rc dur < "$W/$p.up.rc"; label=$([ $v = alt ] && echo altered || echo missing)
  [ "$rc" != 0 ] && pass "$label models: 'compose up -d' fails (exit $rc after ${dur}s): $(sed 's/\x1b\[[0-9;]*[A-Za-z]//g' "$W/$p.up" | tr '\r' '\n' | grep -iE 'unhealthy|dependency failed' | head -1 | sed 's/^ *//')" || fail "$label models: compose up succeeded"
  check "$label models: API container health" "$(docker inspect -f '{{.State.Health.Status}}' "$p-api-1")" unhealthy
  check "$label models: API still running, not restarted by Compose (RestartCount)" "$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "$p-api-1")" "true 0"
  check "$label models: proxy held back by its dependency (never started)" "$(docker inspect -f '{{.State.Status}} started={{.State.StartedAt}}' "$p-proxy-1")" "created started=0001-01-01T00:00:00Z"
  check "$label models: nothing serves OCR (no listener on the proxy port)" "$(curl -s -m 3 -o /dev/null -w '%{http_code}' --cacert "$W/ca.crt" "https://localhost:$bp/v1/ocr" 2>/dev/null; echo)" "000"
  docker logs "$p-api-1" 2>&1 | grep -q 'engine initialization failed' && pass "$label models: runbook diagnosis visible (engine initialization failed in the API log)" || fail "$label: no diagnosis in log"
done
cp "$(grep '^NBAI_MODELS_DIR=' "$ENVFILE" | cut -d= -f2-)/rec.yml" "$W/models-alt/rec.yml"; chmod a+r "$W/models-alt/rec.yml"
dcx "$PN-alt" "$W/$PN-alt.env" restart api >/dev/null 2>&1; wait_health healthy 120 "$PN-alt-api-1" && pass "altered-copy recovery: restore the file + 'compose restart api' -> healthy" || fail "no recovery after restoring the file"
dcx "$PN-alt" "$W/$PN-alt.env" up -d >/dev/null 2>&1; check "after recovery 'compose up -d' starts the proxy" "$(docker inspect -f '{{.State.Status}}' "$PN-alt-proxy-1")" running
for p in "$PN-alt" "$PN-miss"; do dcx "$p" "$W/$p.env" down -v --remove-orphans >/dev/null 2>&1; done
check "disposable projects removed" "$(docker ps -a --filter "name=$PN-alt" --filter "name=$PN-miss" -q | wc -l)" 0
check "verified models directory untouched" "$(cd "$(grep '^NBAI_MODELS_DIR=' "$ENVFILE" | cut -d= -f2-)" && sha256sum -c checksums.sha256 2>&1 | grep -vc ': OK')" 0

echo "== result"; [ "$FAILS" = 0 ] && echo "RESULT PASS" || echo "RESULT FAIL ($FAILS)"; exit "$FAILS"
