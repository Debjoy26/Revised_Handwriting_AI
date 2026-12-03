#!/usr/bin/env bash
# Baseline measurements of the API container (Phase 2). Each scenario uses a FRESH container so the cgroup peak is comparable (the peak is cumulative
# over a container's lifetime). Numbers are local single samples, not a validated VPS sizing. Needs docker, curl, python3+Pillow, the built image.
#   Env: IMAGE (notebook-ai-ocr-api)  PORT (18081)  MEM (2g)  N_PRINT (20)  N_BIG (5)
set -u
IMAGE=${IMAGE:-notebook-ai-ocr-api}; PORT=${PORT:-18081}; MEM=${MEM:-2g}; N_PRINT=${N_PRINT:-20}; N_BIG=${N_BIG:-5}
ROOT=$(cd "$(dirname "$0")/../.." && pwd); W=$(mktemp -d); chmod 700 "$W"; BASE="http://127.0.0.1:$PORT"
TOKEN=$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))'); printf '%s\n' "$TOKEN" > "$W/token"; chmod 444 "$W/token"
trap 'docker rm -f nbai-api-measure >/dev/null 2>&1; rm -rf "$W"' EXIT
python3 - "$ROOT/src/test/resources/fixtures/print-900x500.png" "$W" <<'P'
import sys
from PIL import Image
im = Image.open(sys.argv[1]).convert("RGB"); c = Image.new("RGB", (1600, 1250), "white"); c.paste(im, (350, 375)); c.save(sys.argv[2] + "/near-limit.png")
P
start() { docker rm -f nbai-api-measure >/dev/null 2>&1
  docker run -d --name nbai-api-measure --read-only --tmpfs /tmp:rw,exec,size=256m --cap-drop ALL --security-opt no-new-privileges --memory "$MEM" \
    -p "127.0.0.1:$PORT:8080" -v "$ROOT/models:/models:ro" -v "$W/token:/run/secrets/nbai_api_token:ro" "$IMAGE" >/dev/null
  for _ in $(seq 1 120); do [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health/ready")" = 200 ] && return 0; sleep 0.5; done; echo "NOT READY"; return 1; }
mem() { local c p; c=$(docker exec nbai-api-measure cat /sys/fs/cgroup/memory.current); p=$(docker exec nbai-api-measure cat /sys/fs/cgroup/memory.peak)
  echo "  cgroup memory.current=$((c/1048576)) MiB  memory.peak=$((p/1048576)) MiB  (limit $MEM)"; }
run() { # $1=label $2=file $3=count
  start || return; echo "== $1 (fresh container, $3 sequential requests, same container)"; sleep 3; echo "  after ready+3s idle:"; mem
  local t=() ; for i in $(seq 1 "$3"); do
    t+=("$(curl -s -o /dev/null -w '%{time_total}' -H "Authorization: Bearer $TOKEN" -F "image=@$2" "$BASE/v1/ocr")"); done
  python3 - "${t[@]}" <<'P'
import sys, statistics
v = sorted(float(x) * 1000 for x in sys.argv[1:]); a = [float(x) * 1000 for x in sys.argv[1:]]
print("  client wall ms: first=%.0f  min=%.0f  median=%.0f  max=%.0f  (n=%d)" % (a[0], v[0], statistics.median(v), v[-1], len(v)))
P
  echo "  server-side ms per request (from the access log): $(docker logs nbai-api-measure 2>&1 | grep -o 'status=200 ms=[0-9]*' | sed 's/status=200 ms=//' | tr '\n' ' ')"; mem; }
echo "image: $(docker image inspect "$IMAGE" --format '{{.Id}}')  host cpus: $(nproc)"
start && { echo "== idle (fresh container)"; sleep 10; mem; docker stats --no-stream --format '  docker stats: mem={{.MemUsage}} cpu={{.CPUPerc}}' nbai-api-measure; }
run "print fixture 900x500 (450,000 px)" "$ROOT/src/test/resources/fixtures/print-900x500.png" "$N_PRINT"
run "near-limit generated image 1600x1250 (2,000,000 px, PNG $(stat -c %s "$W/near-limit.png") bytes)" "$W/near-limit.png" "$N_BIG"
