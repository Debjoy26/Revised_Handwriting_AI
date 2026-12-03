#!/usr/bin/env bash
# Compose-driven verification of the JWT overlay (compose.yaml + compose.local.yaml + compose.jwt.yaml) with a LOCAL TEST ISSUER (ocr-api/scripts/test-issuer.py).
# The stack named by $PN must already be up. Env file must define NBAI_MODELS_DIR, NBAI_JWKS_DIR (public keys only), NBAI_JWT_ISSUER, NBAI_JWT_AUDIENCE and the
# small TEST quota NBAI_QUOTA_REQUESTS=3, NBAI_QUOTA_WINDOW_SECONDS=20, NBAI_JWKS_RELOAD_SECONDS=1. Needs the issuer directory $IDP (test-issuer.py init).
#   Env: PN ENVFILE IDP  (optional) PORT (default 18443)
set -u
: "${PN:?}" "${ENVFILE:?}" "${IDP:?}"
ROOT=$(cd "$(dirname "$0")/../.." && pwd); cd "$ROOT/deploy" || exit 2; H="$ROOT/ocr-api/scripts/test-issuer.py"; FX="$ROOT/src/test/resources/fixtures"
PORT=${PORT:-18443}; BASE="https://localhost:$PORT"; W=$(mktemp -d); chmod 700 "$W"; FAILS=0; trap 'rm -rf "$W"' EXIT
pass() { echo "PASS $1"; }; fail() { echo "FAIL $1"; FAILS=$((FAILS+1)); }
check() { if [ "$2" = "$3" ]; then pass "$1"; else fail "$1 (got $2, want $3)"; fi; }
dc() { docker compose -p "$PN" -f compose.yaml -f compose.local.yaml -f compose.jwt.yaml --env-file "$ENVFILE" "$@"; }
A=$PN-api-1; tok() { "$H" token "$IDP" "$@"; }
dc cp proxy:/data/caddy/pki/authorities/local/root.crt "$W/ca.crt" >/dev/null 2>&1 || { echo "FAIL cannot fetch the local CA"; exit 1; }
code() { curl -s --cacert "$W/ca.crt" -o "$W/body" -w '%{http_code}' "$@"; }
post() { code -H "Authorization: Bearer $1" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr"; }
jget() { python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(eval(sys.argv[2]))' "$W/body" "$1" 2>/dev/null; }
echo "== A. Compose wiring (jwt overlay)"
check "api healthy" "$(dc ps --format '{{.Service}}={{.Health}}' api)" "api=healthy"
check "no secret in the project and none mounted into the api" "$(docker exec $A sh -c 'ls /run/secrets 2>/dev/null | wc -l')" 0
check "api auth mode" "$(docker exec $A printenv NBAI_AUTH_MODE)" jwt
check "api mounts (models, jwks directory) read-only" "$(docker inspect -f '{{range .Mounts}}{{.Destination}}={{.RW}} {{end}}' $A)" "/models=false /etc/nbai/jwks=false "
check "api has no published port; only the proxy loopback listener" "$(docker port $A | wc -l) / $(docker port $PN-proxy-1)" "0 / 8443/tcp -> 127.0.0.1:$PORT"
check "api has no outbound network" "$(docker exec $A curl -s -m 4 -o /dev/null https://example.com >/dev/null 2>&1 && echo reachable || echo blocked)" blocked
echo "== B. through the proxy"
check "no token -> 401" "$(code -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 401
check "a static shared-secret style token -> 401" "$(post 'shared-staging-token-0123456789abcdefgh')" 401
check "expired token -> 401" "$(post "$(tok --exp -300)")" 401
check "missing scope -> 403" "$(post "$(tok --scope openid)")" 403
check "valid token -> 200" "$(post "$(tok --sub compose-1)")" 200
python3 - "$W/body" "$FX/print-900x500.expected.txt" <<'P' && pass "exact fixture text through the proxy (jwt mode)" || fail "text differs"
import json, sys
d = json.load(open(sys.argv[1])); exp = open(sys.argv[2], encoding="utf-8").read(); exp = exp[:-1] if exp.endswith("\n") else exp
assert d["outcome"] == "recognized" and d["rawText"] == exp
P
check "/health/ready not exposed -> 404 (proxy)" "$(code "$BASE/health/ready")" 404
A1=$(tok --sub q-a); B1=$(tok --sub q-b)
for i in 1 2 3; do post "$A1" >/dev/null; done
check "4th request of one caller (quota 3 per 20 s, TEST value) -> 429 from the API" "$(post "$A1")" 429; check "  ... code" "$(jget "d['error']['code']")" quota_exceeded
check "another caller -> 200" "$(post "$B1")" 200
sleep 21; check "quota recovered after the window -> 200" "$(post "$A1")" 200
echo "== C. key rotation through the read-only directory mount (no restart)"
check "k2 token before publication -> 401" "$(post "$(tok --kid k2 --sub rot)")" 401
"$H" publish "$IDP" k1,e1,k2; sleep 3
check "after publishing k2 -> 200" "$(post "$(tok --kid k2 --sub rot2)")" 200
RA=$(python3 -c "import json;print(json.load(open('$IDP/jwks/jwks.json'))['refreshed_at'])"); S1=$(stat -c '%s %Y' "$IDP/jwks/jwks.json")
"$H" publish "$IDP" k1,e1,k3 --refreshed-at "$RA" --keep-mtime; check "test premise: replacement has the SAME size and mtime" "$(stat -c '%s %Y' "$IDP/jwks/jwks.json")" "$S1"
sleep 3
check "same-mtime/same-size replacement retires k2 -> 401" "$(post "$(tok --kid k2 --sub rot3)")" 401
check "  retained k1 still works -> 200" "$(post "$(tok --sub rot4)")" 200
check "  k3 works -> 200" "$(post "$(tok --kid k3 --sub rot5)")" 200
"$H" publish "$IDP" k3,e1; sleep 3
check "k1 retired by a whole new snapshot -> 401" "$(post "$(tok --sub rot6)")" 401
echo "== D. logs"
dc logs --no-color api proxy > "$W/logs.txt" 2>&1
for s in compose-1 q-a q-b rot2 Bearer; do grep -qF -- "$s" "$W/logs.txt" && fail "logs contain '$s'"; done; pass "no token, subject or Authorization text in compose logs"
grep -q 'status=429' "$W/logs.txt" && pass "429 events logged (code + caller label only)" || fail "no 429 log"
echo "== result"; [ "$FAILS" = 0 ] && echo "RESULT PASS" || echo "RESULT FAIL ($FAILS)"; exit "$FAILS"
