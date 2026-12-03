#!/usr/bin/env bash
# Local verification of the proxied topology WITHOUT Docker Compose: the same containers, networks, mounts and hardening flags as deploy/compose.yaml +
# compose.local.yaml, started with plain `docker run`. This verifies the Caddyfile, the API behind it and the container settings; it does NOT verify
# compose.yaml itself (rendering, depends_on, stop_grace_period): that needs `docker compose` (see RUNBOOK section 8).
# Local only: loopback listener, Caddy's internal CA for "localhost" (a local CA, NOT public DNS or ACME), a throwaway token, public fixtures and
# generated images, a disposable copy of the models for the altered case. Prints PASS/FAIL and measurements; never OCR text or the token.
#   Needs: docker, curl, python3 + Pillow, the images notebook-ai-ocr-api and caddy:2.11.9-alpine.   Env: IMG PORT OUT
set -u
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
IMG=${IMG:-notebook-ai-ocr-api}; PROXY=${PROXY:-caddy:2.11.9-alpine}; PORT=${PORT:-18443}
FX="$ROOT/src/test/resources/fixtures"; N=nbai-chk
W=$(mktemp -d); chmod 700 "$W"; OUT=${OUT:-$W}; mkdir -p "$OUT"
BASE="https://localhost:$PORT"; FAILS=0
TOKEN=$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))'); printf '%s\n' "$TOKEN" > "$W/token"; chmod 444 "$W/token"
read -r -d '' HC <<'EOF' || true
bash -c "exec 3<>/dev/tcp/127.0.0.1/8080 && printf 'GET /health/ready HTTP/1.0\r\n\r\n' >&3 && head -n1 <&3 | grep -q ' 200 '"
EOF
pass() { echo "PASS $1"; }; fail() { echo "FAIL $1"; FAILS=$((FAILS+1)); }
check() { if [ "$2" = "$3" ]; then pass "$1"; else fail "$1 (got $2, want $3)"; fi; }
cleanup() { docker rm -f $N-api $N-proxy $N-x >/dev/null 2>&1; docker network rm $N-backend $N-edge >/dev/null 2>&1; docker volume rm $N-data $N-config >/dev/null 2>&1; rm -rf "$W"; }
trap cleanup EXIT

# ---- the same settings as compose.yaml ----
api_run() { # $1 models dir or "" ; extra docker args after
  local m=(); [ -n "$1" ] && m=(-v "$1:/models:ro"); shift
  docker run -d --name $N-api --network $N-backend --network-alias api --user 10001:10001 --read-only \
    --tmpfs /tmp:rw,exec,nosuid,nodev,size=256m --cap-drop ALL --security-opt no-new-privileges:true \
    --memory "${MEM:-2g}" --memory-swap "${MEM:-2g}" --cpus 2 --pids-limit 256 --stop-timeout 70 \
    --log-driver json-file --log-opt max-size=10m --log-opt max-file=3 \
    --health-cmd "$HC" --health-interval "${HI:-15s}" --health-timeout 5s --health-retries "${HR:-3}" --health-start-period "${HS:-60s}" \
    "${m[@]}" -v "$W/token:/run/secrets/nbai_api_token:ro" "$@" "$IMG" >/dev/null
}
proxy_run() {
  docker run -d --name $N-proxy --network $N-edge -p "127.0.0.1:$PORT:8443" --read-only --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m \
    --cap-drop ALL --cap-add NET_BIND_SERVICE --security-opt no-new-privileges:true --memory 256m --pids-limit 128 -e NBAI_DOMAIN=localhost \
    --log-driver json-file --log-opt max-size=10m --log-opt max-file=3 \
    -v "$ROOT/deploy/caddy:/etc/caddy:ro" -v $N-data:/data -v $N-config:/config "$PROXY" \
    caddy run --config /etc/caddy/Caddyfile.local --adapter caddyfile >/dev/null && docker network connect $N-backend $N-proxy
}
health() { docker inspect --format '{{.State.Health.Status}}' $N-api 2>/dev/null; }
wait_health() { for _ in $(seq 1 180); do [ "$(health)" = "$1" ] && return 0; sleep 1; done; return 1; }
wait_proxy() { for _ in $(seq 1 60); do docker cp $N-proxy:/data/caddy/pki/authorities/local/root.crt "$W/ca.crt" >/dev/null 2>&1 && \
  [ "$(curl -s -o /dev/null -w '%{http_code}' --cacert "$W/ca.crt" "$BASE/")" = 404 ] && return 0; sleep 0.5; done; return 1; }
fresh() { # fresh api + proxy
  docker rm -f $N-api $N-proxy >/dev/null 2>&1; api_run "$ROOT/models"; proxy_run; wait_health healthy && wait_proxy; }
mem() { # $1 container
  local c p; c=$(docker exec "$1" cat /sys/fs/cgroup/memory.current 2>/dev/null); p=$(docker exec "$1" cat /sys/fs/cgroup/memory.peak 2>/dev/null)
  echo "$((c/1048576)) MiB current / $((p/1048576)) MiB peak"; }
auth=(-H "Authorization: Bearer $TOKEN")
C() { curl -s --cacert "$W/ca.crt" "$@"; }
code() { C -o "$W/body" -w '%{http_code}' "$@"; }
jget() { python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(eval(sys.argv[2]))' "$W/body" "$1" 2>/dev/null; }
src() { if python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));assert d["requestId"].startswith("req_")' "$W/body" 2>/dev/null; then echo API; else echo proxy; fi; }
apilines() { docker logs $N-api 2>&1 | grep -c 'POST /v1/ocr'; }

python3 - "$FX/print-900x500.png" "$W" <<'E'
import sys
from PIL import Image
src, w = sys.argv[1], sys.argv[2]
im = Image.open(src).convert("RGB"); c = Image.new("RGB", (1600, 1250), "white"); c.paste(im, (350, 375)); c.save(w + "/near-limit.png")
Image.new("L", (3000, 3000), 255).save(w + "/bomb-3000x3000.png")
b = "XBOUNDARY"
head = ("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"a.png\"\r\nContent-Type: image/png\r\n\r\n" % b).encode()
tail = ("\r\n--%s--\r\n" % b).encode()
open(w + "/huge.multipart", "wb").write(head + b"\0" * (8 * 1024 * 1024) + tail)                 # 8 MiB: over the 6 MiB ceiling of both layers
open(w + "/filetoobig.png", "wb").write(b"\x89PNG\r\n\x1a\n" + b"\0" * int(5.6 * 1024 * 1024))     # 5.6 MiB file: multipart under 6 MiB, file over 5 MiB
E
docker network create --internal $N-backend >/dev/null; docker network create $N-edge >/dev/null
echo "host: $(uname -srm); docker $(docker version --format '{{.Server.Version}}'); cpus $(nproc); load $(cut -d" " -f1-3 /proc/loadavg); other running containers: $(docker ps -q | wc -l); mem available before: $(free -m | awk '/Mem:/{print $7}') MiB"
echo "api image: $(docker image inspect "$IMG" --format '{{.Id}} {{.Os}}/{{.Architecture}}')   proxy image: $(docker image inspect "$PROXY" --format '{{.Id}}')"

echo "== 1. topology and hardening"
fresh && pass "api healthy (readiness health check), proxy serving" || fail "stack did not come up"
I() { docker inspect --format "$1" "$2"; }
check "api user" "$(I '{{.Config.User}}' $N-api)" 10001:10001
check "api read-only root fs" "$(I '{{.HostConfig.ReadonlyRootfs}}' $N-api)" true
check "api cap_drop ALL" "$(I '{{.HostConfig.CapDrop}}' $N-api)" "[ALL]"
check "api no-new-privileges" "$(I '{{.HostConfig.SecurityOpt}}' $N-api)" "[no-new-privileges:true]"
check "api memory limit (2 GiB test config)" "$(I '{{.HostConfig.Memory}}' $N-api)" 2147483648
check "api stop timeout (the value Compose stop_grace_period 70s sets)" "$(I '{{.Config.StopTimeout}}' $N-api)" 70
check "api publishes no host port" "$(docker port $N-api | wc -l)" 0
check "api mounts are read-only (models, token)" "$(I '{{range .Mounts}}{{.Destination}}={{.RW}} {{end}}' $N-api)" "/models=false /run/secrets/nbai_api_token=false "
check "api log rotation" "$(I '{{.HostConfig.LogConfig.Config}}' $N-api)" "map[max-file:3 max-size:10m]"
check "proxy publishes only the loopback listener" "$(docker port $N-proxy)" "8443/tcp -> 127.0.0.1:$PORT"
check "proxy read-only root fs" "$(I '{{.HostConfig.ReadonlyRootfs}}' $N-proxy)" true
check "api process uid inside container" "$(docker exec $N-api id -u)" 10001
APIIP=$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' $N-api | awk '{print $1}')
echo "INFO api container IP $APIIP; reachable from THIS host's network namespace: $(curl -s -m 3 -o /dev/null -w '%{http_code}' "http://$APIIP:8080/health/live")  (host-local only; see RUNBOOK: the proof of 'not reachable' is from OUTSIDE the host)"
docker exec $N-api curl -s -m 4 -o /dev/null https://example.com >/dev/null 2>&1 && fail "api has outbound network" || pass "api has no outbound network (internal network)"
check "api token file readable by uid 10001" "$(docker exec $N-api sh -c 'test -r /run/secrets/nbai_api_token && echo yes')" yes

echo "== 2. through the proxy (HTTPS, Caddy local CA)"
check "GET / (not proxied) -> 404 from proxy" "$(code "$BASE/")" 404; check "  ... source" "$(wc -c < "$W/body")" 0
check "/health/ready is not exposed publicly -> 404" "$(code "$BASE/health/ready")" 404
check "no Server header" "$(C -D - -o /dev/null "$BASE/" | grep -ci '^server:')" 0
check "401 without token" "$(code -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 401; echo "INFO 401 produced by: $(src)"
L0=$(apilines)
check "print fixture through the proxy -> 200" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 200
python3 - "$W/body" "$FX/print-900x500.expected.txt" <<'E' && pass "rawText equals the committed expected text exactly (via proxy)" || fail "rawText differs"
import json, sys
d = json.load(open(sys.argv[1])); exp = open(sys.argv[2], encoding="utf-8").read(); exp = exp[:-1] if exp.endswith("\n") else exp
assert d["outcome"] == "recognized" and d["rawText"] == exp and sorted(d) == ["outcome", "rawText", "requestId"]
E
check "8 MiB multipart, Content-Length declared -> 413" "$(code "${auth[@]}" -H 'Content-Type: multipart/form-data; boundary=XBOUNDARY' --data-binary @"$W/huge.multipart" "$BASE/v1/ocr")" 413; echo "INFO produced by: $(src) (body bytes: $(wc -c < "$W/body"))"
check "8 MiB multipart, chunked (no Content-Length) -> 413" "$(code "${auth[@]}" -X POST -H 'Content-Type: multipart/form-data; boundary=XBOUNDARY' -H 'Transfer-Encoding: chunked' -T - "$BASE/v1/ocr" < "$W/huge.multipart")" 413; echo "INFO produced by: $(src)"
check "5.6 MiB file (multipart under 6 MiB) -> 413" "$(code "${auth[@]}" -F image=@"$W/filetoobig.png" "$BASE/v1/ocr")" 413; echo "INFO produced by: $(src), code=$(jget "d['error']['code']")"
check "3000x3000 PNG (decoded-pixel limit) -> 413" "$(code "${auth[@]}" -F image=@"$W/bomb-3000x3000.png" "$BASE/v1/ocr")" 413; echo "INFO produced by: $(src), code=$(jget "d['error']['code']")"
check "GET /v1/ocr passes through to the API -> 405" "$(code "${auth[@]}" "$BASE/v1/ocr")" 405; echo "INFO produced by: $(src)"
echo "== 3. busy 503 and recovery through the proxy; no proxy retries"
L1=$(apilines)
( curl -s --cacert "$W/ca.crt" -o /dev/null -w '%{http_code}' "${auth[@]}" -F image=@"$W/near-limit.png" "$BASE/v1/ocr" > "$W/first.code" ) &
sleep 0.4
check "overlapping request -> 503" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 503; echo "INFO produced by: $(src), code=$(jget "d['error']['code']")"
wait; check "first request -> 200" "$(cat "$W/first.code")" 200
check "recovery -> 200" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 200
check "API saw exactly one request per client request (no proxy retries)" "$(( $(apilines) - L1 ))" 3
echo "== 4. client disconnect through the proxy does not free the engine slot"
curl -s --cacert "$W/ca.crt" -m 0.3 -o /dev/null "${auth[@]}" -F image=@"$W/near-limit.png" "$BASE/v1/ocr"; sleep 0.1
check "request right after the aborted one -> 503 busy (native call still running)" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 503; check "  ... code" "$(jget "d['error']['code']")" busy
for _ in $(seq 1 40); do [ "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" = 200 ] && break; sleep 0.25; done
check "slot recovers after the native call returns" "$(cat "$W/body" | python3 -c 'import json,sys;print(json.load(sys.stdin)["outcome"])')" recognized
echo "NOT RUN (independently): proxy response/read timeout during native work. Covered deterministically by ocr-api tests (inference_timeout keeps the slot; slow upload released); the proxy timeouts (45 s / 30 s) are deliberately longer than the API's (30 s / 20 s)."

echo "== 5. shutdown and restart (docker stop -t 70)"
( curl -s --cacert "$W/ca.crt" -o /dev/null -w '%{http_code}' "${auth[@]}" -F image=@"$W/near-limit.png" "$BASE/v1/ocr" > "$W/inflight.code" ) &
sleep 0.25; ( T0=$(date +%s.%N); docker stop -t 70 $N-api >/dev/null; python3 -c "import sys,time;print(round(time.time()-float(sys.argv[1]),1))" "$T0" > "$W/stop.secs" ) &
sleep 0.15; during=$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")   # after SIGTERM has been delivered
wait; check "in-flight request completes during shutdown -> 200" "$(cat "$W/inflight.code")" 200
[ "$during" = 503 ] && [ "$(jget "d['error']['code']")" = shutting_down ] && pass "new request during shutdown -> 503 shutting_down (API)" || fail "during shutdown got $during"
echo "INFO docker stop with a request in flight took $(cat "$W/stop.secs") s; exit code $(docker inspect --format '{{.State.ExitCode}}' $N-api) (143 = SIGTERM after the shutdown hook)"
curl -s --cacert "$W/ca.crt" -D "$W/h502" -o "$W/b502" -w '%{http_code}\n' "${auth[@]}" -F "image=@$FX/print-900x500.png;filename=private-name-4242.png" "$BASE/v1/ocr?secret=QQQ123" > "$W/c502"
check "API down -> proxy answers 502" "$(cat "$W/c502")" 502; echo "INFO 502 body is the proxy's own ($(wc -c < "$W/b502") bytes, not the API JSON envelope)"
docker start $N-api >/dev/null; wait_health healthy && pass "API healthy again after restart" || fail "no readiness after restart"
check "exact fixture after restart -> 200" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 200
python3 - "$W/body" "$FX/print-900x500.expected.txt" <<'E' && pass "rawText exact after restart" || fail "rawText differs after restart"
import json, sys
d = json.load(open(sys.argv[1])); exp = open(sys.argv[2], encoding="utf-8").read(); exp = exp[:-1] if exp.endswith("\n") else exp
assert d["rawText"] == exp
E
T0=$(date +%s.%N); docker stop -t 70 $N-api >/dev/null; echo "INFO idle docker stop took $(python3 -c "import sys,time;print(round(time.time()-float(sys.argv[1]),1))" "$T0") s"; docker start $N-api >/dev/null; wait_health healthy
echo "== 6. logs hold no token, client filename or query string"
code "${auth[@]}" -F "image=@$FX/print-900x500.png;filename=private-name-4242.png" "$BASE/v1/ocr?secret=QQQ123" >/dev/null
docker logs $N-api > "$OUT/api.log" 2>&1; docker logs $N-proxy > "$OUT/proxy.log" 2>&1
for f in api proxy; do for s in "$TOKEN" private-name-4242 QQQ123 Bearer; do grep -qF -- "$s" "$OUT/$f.log" && fail "$f log contains a forbidden string" || true; done; done; pass "no forbidden strings in api or proxy logs (token, filename, query, Authorization)"
echo "INFO proxy log lines: $(wc -l < "$OUT/proxy.log")"

echo "== 7. models missing / altered (disposable copy): OCR not served"
cp -r "$ROOT/models" "$W/models-bad"; printf 'X' | dd of="$W/models-bad/rec.yml" bs=1 seek=100 conv=notrunc 2>/dev/null
for variant in missing altered; do
  docker rm -f $N-api >/dev/null 2>&1
  if [ $variant = missing ]; then HI=3s HR=2 HS=3s api_run ""; else HI=3s HR=2 HS=3s api_run "$W/models-bad"; fi
  wait_health unhealthy && pass "$variant models: API reports unhealthy (it keeps running; Compose will NOT restart it)" || fail "$variant: not unhealthy ($(health))"
  check "$variant models: OCR through the proxy -> 503" "$(code "${auth[@]}" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 503; check "  ... code" "$(jget "d['error']['code']")" models_unavailable
  docker logs $N-api 2>&1 | grep -q 'engine initialization failed' && pass "$variant: diagnosis visible in the API log" || fail "$variant: no diagnosis in log"
  check "$variant: container still running (no automatic restart)" "$(docker inspect --format '{{.State.Running}}' $N-api)" true
done
docker rm -f $N-api >/dev/null 2>&1; api_run "$ROOT/models"; wait_health healthy && pass "valid models restore readiness after the operator recreates the API" || fail "no recovery"

echo "== 8. production-shaped checks (nothing is published)"
docker run --rm -e NBAI_DOMAIN=ocr.example.invalid -e ACME_EMAIL=ops@example.invalid -v "$ROOT/deploy/caddy:/etc/caddy:ro" "$PROXY" caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 && pass "production Caddyfile validates" || fail "production Caddyfile invalid"
printf '{\n\tadmin off\n\tskip_install_trust\n}\nhttps://localhost:443 {\n\ttls internal\n\trespond ok\n}\n' > "$W/Caddyfile.443"
docker run -d --name $N-x --read-only --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m --cap-drop ALL --cap-add NET_BIND_SERVICE --security-opt no-new-privileges:true \
  -v "$W/Caddyfile.443:/etc/caddy/Caddyfile:ro" -v $N-data:/data -v $N-config:/config "$PROXY" >/dev/null; sleep 4
docker exec $N-x wget -q -O /dev/null --no-check-certificate https://localhost:443/ 2>/dev/null && pass "proxy binds :443 with only NET_BIND_SERVICE, read-only root fs (not published)" || fail "cannot bind :443 under the hardening flags"
docker rm -f $N-x >/dev/null

echo "== 9. memory and latency (fresh api+proxy per scenario; 2 GiB API cap; cgroup memory.current/peak; latency = curl wall time through the proxy incl. one TLS handshake)"
scenario() { # $1 label $2 file $3 n
  fresh; sleep 5; local before_api before_prx; echo "-- $1"; echo "   idle (5 s after ready): api $(mem $N-api) | proxy $(mem $N-proxy)"
  local t=(); for _ in $(seq 1 "$3"); do t+=("$(C -o /dev/null -w '%{time_total}' "${auth[@]}" -F image=@"$2" "$BASE/v1/ocr")"); done
  python3 - "${t[@]}" <<'P'
import sys, statistics
a = [float(x) * 1000 for x in sys.argv[1:]]; v = sorted(a)
print("   proxy-visible latency ms: first=%.0f min=%.0f median=%.0f max=%.0f (n=%d)" % (a[0], v[0], statistics.median(v), v[-1], len(v)))
P
  echo "   server-side ms (API log): $(docker logs $N-api 2>&1 | grep -o 'status=200 ms=[0-9]*' | sed 's/status=200 ms=//' | tr '\n' ' ')"
  echo "   after: api $(mem $N-api) | proxy $(mem $N-proxy) | host MemAvailable $(free -m | awk '/Mem:/{print $7}') MiB"; }
echo "   host MemAvailable before: $(free -m | awk '/Mem:/{print $7}') MiB (total $(free -m | awk '/Mem:/{print $2}') MiB)"
scenario "print fixture 900x500 (450,000 px) x20" "$FX/print-900x500.png" 20
scenario "generated near-limit image 1600x1250 (2,000,000 px) x5" "$W/near-limit.png" 5

echo "== result"; [ "$FAILS" = 0 ] && echo "RESULT PASS" || echo "RESULT FAIL ($FAILS)"; exit "$FAILS"
