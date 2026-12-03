#!/usr/bin/env bash
# Production configuration checks. Part A only RENDERS Compose configuration with placeholders (nothing is started, no listener is opened, no image is pulled, no DNS or
# ACME). Part B takes the RENDERED api environment of each combination and runs the real API image with it using plain `docker run` (--network none, no published port)
# to show what the API's startup guard does: it refuses (exit 2) every combination that could serve staging credentials in production. Part B is a `docker run`
# demonstration of the guard, not a Compose run. Needs: docker + compose plugin, python3 (PyYAML), curl, the image (default notebook-ai-ocr-api:local).  Env: IMAGE
set -u
ROOT=$(cd "$(dirname "$0")/../.." && pwd); cd "$ROOT/deploy" || exit 2; IMAGE=${IMAGE:-notebook-ai-ocr-api:local}
W=$(mktemp -d); chmod 755 "$W"; FAILS=0; export SOURCE_REV=x SOURCE_DIRTY=x
pass() { echo "PASS $1"; }; fail() { echo "FAIL $1"; FAILS=$((FAILS+1)); }
trap 'docker rm -f nbai-prodchk >/dev/null 2>&1; rm -rf "$W"' EXIT
ENVF=.env.example
DCP="docker compose -p nbai-prodcfg"                                   # all renders use a throwaway project name; nothing is started
base() { env NBAI_TOKEN_FILE=/placeholder/token $DCP -f compose.yaml "$@"; }

echo "== A. render with placeholders only (nothing is started)"
base -f compose.prod.yaml --env-file $ENVF config -q && pass "production (compose.yaml + compose.prod.yaml, .env.example placeholders) renders" || fail "production does not render"
base -f compose.prod.yaml --env-file $ENVF config > "$W/prod.yaml"
python3 - "$W/prod.yaml" <<'E' && pass "production render: jwt-only, no secret, read-only key directory + models, no API port, 80/443 on the proxy, finite key freshness, production marker" || fail "production render has an unexpected shape"
import sys, yaml
c = yaml.safe_load(open(sys.argv[1])); a = c["services"]["api"]; p = c["services"]["proxy"]; e = a["environment"]
assert e["NBAI_AUTH_MODE"] == "jwt" and e["NBAI_PRODUCTION"] == "1" and "NBAI_STAGING" not in e
assert "secrets" not in a and not c.get("secrets"), "a secret is mounted"
assert [(v["target"], v.get("read_only")) for v in a["volumes"]] == [("/models", True), ("/etc/nbai/jwks", True)]
assert "ports" not in a and sorted(x["published"] for x in p["ports"]) == ["443", "80"]
assert int(e["NBAI_JWKS_MAX_AGE_SECONDS"]) > 0 and e["NBAI_JWT_ISSUER"] and e["NBAI_JWT_AUDIENCE"]
assert a["image"].startswith("<registry>/") and p["environment"]["NBAI_DOMAIN"] == "ocr.example.invalid"
E
echo "-- each required production variable, removed separately (Compose must refuse):"
for v in OCR_API_IMAGE NBAI_MODELS_DIR NBAI_JWT_ISSUER NBAI_JWT_AUDIENCE NBAI_JWKS_DIR NBAI_DOMAIN ACME_EMAIL; do
  grep -v "^$v=" $ENVF > "$W/env.minus"; out=$(env -u "$v" NBAI_TOKEN_FILE=/x $DCP -f compose.yaml -f compose.prod.yaml --env-file "$W/env.minus" config -q 2>&1); rc=$?
  { [ $rc -ne 0 ] && echo "$out" | grep -q "$v"; } && pass "missing $v is refused at render time" || fail "missing $v was not refused ($rc)"
done
env NBAI_TOKEN_FILE=/placeholder/token $DCP -f compose.yaml -f compose.staging.yaml --env-file $ENVF config -q && pass "private staging (compose.yaml + compose.staging.yaml) renders" || fail "staging does not render"
out=$($DCP -f compose.yaml -f compose.staging.yaml --env-file $ENVF config -q 2>&1); echo "$out" | grep -q NBAI_TOKEN_FILE && pass "staging without NBAI_TOKEN_FILE is refused" || fail "staging without a token file rendered"
echo "-- local verification still renders (staging-token overlay and jwt overlay):"
mkdir -p "$W/k"; echo '{}' > "$W/k/jwks.json"
env NBAI_MODELS_DIR=/m NBAI_TOKEN_FILE=/t $DCP -f compose.yaml -f compose.local.yaml -f compose.staging-token.yaml config -q && pass "local + staging-token overlay renders" || fail "local staging-token broken"
env NBAI_MODELS_DIR=/m NBAI_JWKS_DIR="$W/k" NBAI_JWT_ISSUER=i NBAI_JWT_AUDIENCE=a $DCP -f compose.yaml -f compose.local.yaml -f compose.jwt.yaml config -q && pass "local + jwt overlay renders" || fail "local jwt broken"

echo "== B. what the API does with the RENDERED environment of each combination (docker run, no network, no published port)"
python3 -c "import secrets;print(secrets.token_urlsafe(32))" > "$W/staging-token"; chmod 444 "$W/staging-token"
"$ROOT/ocr-api/scripts/test-issuer.py" init "$W/idp"; chmod 755 "$W/idp/jwks"; chmod 644 "$W/idp/jwks/jwks.json"
cat > "$W/staging-mode.yaml" <<'E'
services:
  api:
    environment:
      NBAI_AUTH_MODE: staging-token
E
combo() { # $1 label  $2 expectation (ready|refused)  $3... compose -f arguments
  local label=$1 expect=$2; shift 2
  env NBAI_TOKEN_FILE=/placeholder/token $DCP -f compose.yaml "$@" --env-file $ENVF config > "$W/r.yaml" 2>"$W/r.err" || { fail "$label: does not render ($(head -1 "$W/r.err"))"; return; }
  mapfile -t ARGS < <(python3 - "$W/r.yaml" "$W" "$ROOT/models" <<'E'
import sys, yaml
c = yaml.safe_load(open(sys.argv[1])); w, models = sys.argv[2], sys.argv[3]; a = c["services"]["api"]
for k, v in a["environment"].items(): print(f"-e\n{k}={v}")
for v in a.get("volumes", []):
    src = models if v["target"] == "/models" else f"{w}/idp/jwks"
    print(f"-v\n{src}:{v['target']}:ro")
if a.get("secrets"): print(f"-v\n{w}/staging-token:/run/secrets/nbai_api_token:ro")
E
  )
  docker rm -f nbai-prodchk >/dev/null 2>&1
  docker run -d --name nbai-prodchk --network none --read-only --tmpfs /tmp:rw,exec,size=128m --cap-drop ALL "${ARGS[@]}" "$IMAGE" >/dev/null
  local state="" rc=""
  for _ in $(seq 1 90); do
    st=$(docker inspect -f '{{.State.Status}}' nbai-prodchk); [ "$st" = exited ] && { state=refused; rc=$(docker inspect -f '{{.State.ExitCode}}' nbai-prodchk); break; }
    docker exec nbai-prodchk curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/health/ready 2>/dev/null | grep -q 200 && { state=ready; break; }; sleep 1; done
  if [ "$state" = "$expect" ]; then
    if [ "$expect" = refused ]; then
      [ "$rc" = 2 ] && docker logs nbai-prodchk 2>&1 | grep -q FATAL && pass "$label -> API refuses to start (exit 2): $(docker logs nbai-prodchk 2>&1 | grep FATAL | sed 's/.*refusing to start: //')" || fail "$label: refused but not with exit 2 + FATAL (rc=$rc)"
    else pass "$label -> API starts and is ready"; fi
  else fail "$label: expected $expect, got '${state:-timeout}' (rc=$rc)"; fi
}
combo "production alone (supported)" ready -f compose.prod.yaml
# the supported production API serves JWTs only: a valid token works, a staging-style token does not
T=$("$ROOT/ocr-api/scripts/test-issuer.py" token "$W/idp" --iss https://tenant.example.invalid/ --aud notebook-ai-ocr-api --sub prod-check)
code() { docker exec nbai-prodchk curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $1" -F image=@/dev/null http://127.0.0.1:8080/v1/ocr 2>/dev/null; }
[ "$(code "$T")" != 401 ] && pass "production: a valid JWT is accepted by the authenticator (not 401)" || fail "production rejected a valid JWT"
[ "$(code "$(cat "$W/staging-token")")" = 401 ] && pass "production: a staging-style token is rejected (401)" || fail "production accepted a non-JWT"
combo "production + staging-token overlay (secret mounted)" refused -f compose.prod.yaml -f compose.staging-token.yaml
combo "production + staging file (prod last)" refused -f compose.staging.yaml -f compose.prod.yaml
combo "production + staging file (staging last)" refused -f compose.prod.yaml -f compose.staging.yaml
combo "production + a staging-mode override" refused -f compose.prod.yaml -f "$W/staging-mode.yaml"
combo "production + both overlays" refused -f compose.prod.yaml -f compose.staging-token.yaml -f compose.jwt.yaml
combo "production + redundant jwt overlay" ready -f compose.prod.yaml -f compose.jwt.yaml
echo "-- private staging and local staging are unaffected:"
combo "private staging (compose.staging.yaml)" ready -f compose.staging.yaml
echo "== result"; [ "$FAILS" = 0 ] && echo "RESULT PASS" || echo "RESULT FAIL ($FAILS)"; exit "$FAILS"
