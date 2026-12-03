#!/usr/bin/env bash
# Real-container checks for NBAI_AUTH_MODE=jwt, the key-snapshot contract (content-digest reload, freshness) and the per-caller quota, using a LOCAL TEST ISSUER/PUBLISHER
# (scripts/test-issuer.py): throwaway keys, a local snapshot file replaced atomically in a directory mounted READ-ONLY into the container,
# no identity provider, no network needed by the API. The staging token is NOT mounted. Quota values here are small TEST values, not capacity decisions.
# Prints PASS/FAIL; never prints a token or OCR text.   Needs: docker, curl, python3 with PyJWT + cryptography.   Env: IMAGE PORT OUT
set -u
IMAGE=${IMAGE:-notebook-ai-ocr-api}; PORT=${PORT:-18090}
ROOT=$(cd "$(dirname "$0")/../.." && pwd); H="$ROOT/ocr-api/scripts/test-issuer.py"; FX="$ROOT/src/test/resources/fixtures"
W=$(mktemp -d); chmod 755 "$W"; OUT=${OUT:-$W}; mkdir -p "$OUT"; FAILS=0; BASE="http://127.0.0.1:$PORT"
ISS="https://issuer.test.invalid/"; AUD="notebook-ai-ocr-api"
pass() { echo "PASS $1"; }; fail() { echo "FAIL $1"; FAILS=$((FAILS+1)); }
check() { if [ "$2" = "$3" ]; then pass "$1"; else fail "$1 (got $2, want $3)"; fi; }
cleanup() { docker rm -f nbai-jwt >/dev/null 2>&1; rm -rf "$W"; }; trap cleanup EXIT
"$H" init "$W/idp" && chmod 755 "$W/idp/jwks" && chmod 644 "$W/idp/jwks/jwks.json"      # public keys only are mounted into the container
tok() { "$H" token "$W/idp" "$@"; }
run() { # extra env/args after; JWKS directory mounted read-only, NO token file
  docker rm -f nbai-jwt >/dev/null 2>&1
  docker run -d --name nbai-jwt --read-only --tmpfs /tmp:rw,exec,nosuid,nodev,size=256m --cap-drop ALL --security-opt no-new-privileges --memory 2g \
    -p "127.0.0.1:$PORT:8080" -v "$ROOT/models:/models:ro" -v "$W/idp/jwks:/etc/nbai/jwks:ro" \
    -e NBAI_AUTH_MODE=jwt -e NBAI_JWT_ISSUER="$ISS" -e NBAI_JWT_AUDIENCE="$AUD" -e NBAI_JWKS_RELOAD_SECONDS=1 "$@" "$IMAGE" >/dev/null; }
wait_ready() { for _ in $(seq 1 120); do [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health/ready")" = 200 ] && return 0; sleep 0.5; done; return 1; }
code() { curl -s -o "$W/body" -w '%{http_code}' "$@"; }
jget() { python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(eval(sys.argv[2]))' "$W/body" "$1" 2>/dev/null; }
post() { code -H "Authorization: Bearer $1" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr"; }
exact() { python3 - "$W/body" "$FX/print-900x500.expected.txt" <<'E'
import json, sys
d = json.load(open(sys.argv[1])); exp = open(sys.argv[2], encoding="utf-8").read(); exp = exp[:-1] if exp.endswith("\n") else exp
assert d["outcome"] == "recognized" and d["rawText"] == exp and sorted(d) == ["outcome", "rawText", "requestId"]
E
}
python3 - "$FX/print-900x500.png" "$W" <<'E'
import sys
from PIL import Image
im = Image.open(sys.argv[1]).convert("RGB"); c = Image.new("RGB", (1600, 1250), "white"); c.paste(im, (350, 375)); c.save(sys.argv[2] + "/near-limit.png")
E

echo "== 1. fail closed at startup (container exits 2; nothing listens)"
for t in "no issuer:-e NBAI_JWT_ISSUER=" "no audience:-e NBAI_JWT_AUDIENCE=" "unknown mode:-e NBAI_AUTH_MODE=oauth"; do
  docker rm -f nbai-jwt >/dev/null 2>&1; docker run -d --name nbai-jwt --read-only --tmpfs /tmp:rw,exec,size=64m -v "$ROOT/models:/models:ro" -v "$W/idp/jwks:/etc/nbai/jwks:ro" \
    -e NBAI_AUTH_MODE=jwt -e NBAI_JWT_ISSUER="$ISS" -e NBAI_JWT_AUDIENCE="$AUD" ${t#*:} "$IMAGE" >/dev/null; check "${t%%:*}" "$(docker wait nbai-jwt)" 2; done
docker rm -f nbai-jwt >/dev/null 2>&1; docker run -d --name nbai-jwt --read-only --tmpfs /tmp:rw,exec,size=64m -v "$ROOT/models:/models:ro" -e NBAI_AUTH_MODE=jwt -e NBAI_JWT_ISSUER="$ISS" -e NBAI_JWT_AUDIENCE="$AUD" "$IMAGE" >/dev/null
check "no JWKS file" "$(docker wait nbai-jwt)" 2
echo "x" > "$W/fake-token"; chmod 444 "$W/fake-token"; docker rm -f nbai-jwt >/dev/null 2>&1
docker run -d --name nbai-jwt --read-only --tmpfs /tmp:rw,exec,size=64m -v "$ROOT/models:/models:ro" -v "$W/fake-token:/run/secrets/nbai_api_token:ro" -e NBAI_AUTH_MODE=jwt "$IMAGE" >/dev/null
check "jwt mode with only a staging token file mounted: no fallback, refuses to start" "$(docker wait nbai-jwt)" 2
docker logs nbai-jwt 2>&1 | grep -q 'FATAL' && pass "clear startup error is logged" || fail "no startup error"
docker rm -f nbai-jwt >/dev/null 2>&1; docker run -d --name nbai-jwt --read-only --tmpfs /tmp:rw,exec,size=64m -v "$ROOT/models:/models:ro" -v "$W/idp/jwks:/etc/nbai/jwks:ro" \
  -e NBAI_AUTH_MODE=jwt -e NBAI_JWT_ISSUER="$ISS" -e NBAI_JWT_AUDIENCE="$AUD" -e NBAI_JWKS_MAX_AGE_SECONDS=0 "$IMAGE" >/dev/null
check "unlimited key freshness (MAX_AGE=0) is refused at startup" "$(docker wait nbai-jwt)" 2
mkdir -p "$W/plain"; chmod 755 "$W/plain"; python3 -c "import json;d=json.load(open('$W/idp/jwks/jwks.json'));json.dump({'keys':d['keys']},open('$W/plain/jwks.json','w'))"; chmod 644 "$W/plain/jwks.json"
docker rm -f nbai-jwt >/dev/null 2>&1; docker run -d --name nbai-jwt --read-only --tmpfs /tmp:rw,exec,size=64m -v "$ROOT/models:/models:ro" -v "$W/plain:/etc/nbai/jwks:ro" \
  -e NBAI_AUTH_MODE=jwt -e NBAI_JWT_ISSUER="$ISS" -e NBAI_JWT_AUDIENCE="$AUD" "$IMAGE" >/dev/null
check "a plain JWKS without refreshed_at is not a usable snapshot: exit 2" "$(docker wait nbai-jwt)" 2

echo "== 2. token validation in the container (jwt mode, no staging token mounted)"
run -e NBAI_QUOTA_REQUESTS=5 -e NBAI_QUOTA_WINDOW_SECONDS=20; wait_ready && pass "ready" || fail "not ready"
docker logs nbai-jwt 2>&1 | grep -q 'auth mode: jwt' && pass "log states auth mode jwt and the quota (in-memory, single instance)" || fail "no auth mode log"
check "valid RS256 token -> 200" "$(post "$(tok --sub carol)")" 200; exact && pass "exact fixture text (jwt mode)" || fail "text differs"
check "valid ES256 token (kid e1) -> 200" "$(post "$(tok --kid e1 --alg ES256 --sub dave --typ at+jwt)")" 200
check "no Authorization header -> 401" "$(code -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr")" 401
curl -s -D "$W/h" -o /dev/null -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr"; grep -qi '^www-authenticate: bearer' "$W/h" && pass "401 carries a Bearer challenge" || fail "challenge"
check "garbage token -> 401" "$(post garbage)" 401
check "a static staging-style token -> 401" "$(post 'not-a-jwt-just-a-shared-secret-0123456789')" 401
check "expired token -> 401" "$(post "$(tok --exp -300)")" 401
check "wrong audience (ID-token-like) -> 401" "$(post "$(tok --aud mobile-client-id)")" 401
check "wrong issuer -> 401" "$(post "$(tok --iss https://evil.invalid/)")" 401
check "signed by a key not in the JWKS (same kid) -> 401" "$(post "$(tok --kid k1 --key attacker)")" 401
check "unknown kid -> 401" "$(post "$(tok --kid k2)")" 401
check "no kid -> 401" "$(post "$(tok --nokid)")" 401
check "alg none -> 401" "$(post "$(tok --none)")" 401
check "HS256 signed with the public key (algorithm confusion) -> 401" "$(post "$(tok --hs256-confusion)")" 401
check "missing scope -> 403" "$(post "$(tok --scope 'openid profile')")" 403; check "  ... code" "$(jget "d['error']['code']")" insufficient_scope
curl -s -D "$W/h" -o /dev/null -H "Authorization: Bearer $(tok --scope openid)" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr"; grep -qi 'insufficient_scope' "$W/h" && pass "403 carries an insufficient_scope challenge" || fail "403 challenge"

echo "== 3. per-caller quota (test values: 5 requests per 20 s per caller)"
A=$(tok --sub quota-a); B=$(tok --sub quota-b)
for i in 1 2 3 4 5; do c=$(post "$A"); [ "$c" = 200 ] || fail "quota-a request $i -> $c"; done; pass "5 requests as caller A -> 200"
check "6th request as caller A -> 429" "$(post "$A")" 429; check "  ... code" "$(jget "d['error']['code']")" quota_exceeded
curl -s -D "$W/h" -o /dev/null -H "Authorization: Bearer $A" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr"; ra=$(grep -i '^retry-after:' "$W/h" | tr -dc 0-9); [ -n "$ra" ] && [ "$ra" -ge 1 ] && [ "$ra" -le 20 ] && pass "429 carries Retry-After ($ra s)" || fail "Retry-After ($ra)"
check "caller B is unaffected -> 200" "$(post "$B")" 200
echo "INFO waiting for the 20 s window ..."; sleep 21
check "caller A recovers after the window -> 200" "$(post "$A")" 200
C=$(tok --sub quota-c); rm -f "$W"/par.*
for i in $(seq 1 12); do ( curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $C" -F image=@"$FX/print-900x500.png" "$BASE/v1/ocr" > "$W/par.$i" ) & done; wait
n200=$(cat "$W"/par.* | grep -c 200); n429=$(cat "$W"/par.* | grep -c 429); n503=$(cat "$W"/par.* | grep -c 503)
check "12 concurrent requests, one caller: exactly 5 passed quota (200 or busy 503)" "$((n200 + n503))" 5; check "  ... and 7 were limited with 429" "$n429" 7
echo "INFO concurrent outcome: 200=$n200 busy-503=$n503 429=$n429"
docker logs nbai-jwt > "$OUT/jwt-api.log" 2>&1
l429=$(grep -c 'status=429' "$OUT/jwt-api.log"); [ "$l429" -ge 8 ] && pass "429s are logged with code and a pseudonymous caller label only" || fail "429 log lines ($l429)"
grep -E 'status=429' "$OUT/jwt-api.log" | head -1 | grep -qE 'caller=[0-9a-f]{8}$' && pass "log line format: caller=<8 hex>" || fail "caller label format"
echo "INFO engine calls vs requests: 200-responses in log = $(grep -c 'status=200' "$OUT/jwt-api.log")"

echo "== 4. key rotation through the read-only directory mount (reload every 1 s, no restart)"
T2=$(tok --kid k2 --sub rot)
check "token signed by k2 before it is published -> 401 (fail closed)" "$(post "$T2")" 401
"$H" publish "$W/idp" k1,e1,k2; sleep 2.5
check "after publishing k1+e1+k2 (overlap): k2 token -> 200" "$(post "$T2")" 200
check "  old k1 token still valid during the overlap -> 200" "$(post "$(tok --sub rot2)")" 200
RA=$(python3 -c "import json;print(json.load(open('$W/idp/jwks/jwks.json'))['refreshed_at'])")
S1=$(stat -c '%s %Y' "$W/idp/jwks/jwks.json")
"$H" publish "$W/idp" k1,e1,k3 --refreshed-at "$RA" --keep-mtime; S2=$(stat -c '%s %Y' "$W/idp/jwks/jwks.json")
check "test premise: the replacement has the SAME size and SAME mtime (stat size+mtime)" "$S2" "$S1"
sleep 2.5
check "same-mtime/same-size atomic replacement retires k2 within the reload interval -> 401" "$(post "$T2")" 401
check "  the retained k1 key still works -> 200" "$(post "$(tok --sub keep)")" 200
check "  the newly published k3 key works -> 200" "$(post "$(tok --kid k3 --sub new3)")" 200
check "  an attacker-signed token is still rejected -> 401" "$(post "$(tok --kid k3 --key attacker --sub x)")" 401
"$H" publish "$W/idp" k3,e1; sleep 2.5
check "after retiring k1 (a whole new snapshot): k1 token -> 401" "$(post "$(tok --sub rot3)")" 401
check "  k3 token -> 200" "$(post "$(tok --kid k3 --sub rot4)")" 200
printf '{ broken' > "$W/idp/jwks/jwks.json"; sleep 2.5
check "corrupt replacement: the last good snapshot is kept -> 200" "$(post "$(tok --kid k3 --sub rot5)")" 200
check "  and an attacker-signed token is still rejected" "$(post "$(tok --kid k3 --key attacker --sub x)")" 401
docker logs nbai-jwt 2>&1 | grep -q 'jwks replacement rejected' && pass "the rejected replacement is logged (reason only, no key material)" || fail "no rejection log"

echo "== 5. key freshness comes from the snapshot's refreshed_at (limit 20 s for this test), not from the file"
"$H" publish "$W/idp" k1,e1
run -e NBAI_QUOTA_REQUESTS=0 -e NBAI_JWKS_MAX_AGE_SECONDS=20; wait_ready && pass "ready" || fail "not ready"
check "fresh snapshot -> 200" "$(post "$(tok --sub f1)")" 200
cp "$W/idp/jwks/jwks.json" "$W/orig-snapshot.json"                                                                                                       # the valid snapshot, refreshed_at = t0
sleep 8; touch "$W/idp/jwks/jwks.json"; cat "$W/idp/jwks/jwks.json" > "$W/idp/jwks/.copy"; cat "$W/idp/jwks/.copy" > "$W/idp/jwks/jwks.json"; rm -f "$W/idp/jwks/.copy"   # touch + rewrite identical bytes
printf '{ garbage' > "$W/idp/jwks/jwks.json.bad"; mv "$W/idp/jwks/jwks.json.bad" "$W/idp/jwks/jwks.json"                                                            # then an INVALID replacement
sleep 16
check "touching, rewriting identical bytes and an invalid replacement did not renew freshness: 503 after the limit" "$(post "$(tok --sub f2)")" 503; check "  ... code" "$(jget "d['error']['code']")" auth_keys_stale
cp "$W/orig-snapshot.json" "$W/idp/jwks/jwks.json.tmp"; chmod 644 "$W/idp/jwks/jwks.json.tmp"; mv "$W/idp/jwks/jwks.json.tmp" "$W/idp/jwks/jwks.json"                  # the same stale snapshot again
docker restart nbai-jwt >/dev/null; wait_ready && pass "restart against an expired snapshot starts (readiness unaffected)" || fail "no readiness after restart"
check "restart did not reset the snapshot's age: still 503" "$(post "$(tok --sub f3)")" 503
"$H" publish "$W/idp" k1,e1 --refreshed-at "$(( $(date +%s) + 3600 ))"; sleep 2.5
check "a future-dated replacement (beyond the clock-skew allowance) is rejected: still 503" "$(post "$(tok --sub f4)")" 503
docker logs nbai-jwt 2>&1 | grep -q 'in the future' && pass "future-dated snapshot rejection is logged" || fail "no future-dated rejection log"
"$H" publish "$W/idp" k1,e1; sleep 2.5
check "a fresh valid publication restores service -> 200" "$(post "$(tok --sub f5)")" 200
sleep 12; "$H" refresh "$W/idp"; sleep 12
check "successful refresh with UNCHANGED keys renews freshness (would be stale by now without it) -> 200" "$(post "$(tok --sub f6)")" 200

echo "== 6. no network at all is needed for validation (JWKS is a local file)"
docker rm -f nbai-jwt >/dev/null 2>&1
docker run -d --name nbai-jwt --network none --read-only --tmpfs /tmp:rw,exec,nosuid,nodev,size=256m --cap-drop ALL --security-opt no-new-privileges --memory 2g \
  -v "$ROOT/models:/models:ro" -v "$FX:/fx:ro" -v "$W/idp/jwks:/etc/nbai/jwks:ro" -e NBAI_AUTH_MODE=jwt -e NBAI_JWT_ISSUER="$ISS" -e NBAI_JWT_AUDIENCE="$AUD" "$IMAGE" >/dev/null
for _ in $(seq 1 120); do docker exec nbai-jwt curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/health/ready 2>/dev/null | grep -q 200 && break; sleep 0.5; done
T=$(tok --sub offline)
check "--network none: valid token -> 200 (no JWKS fetch, no egress)" "$(docker exec nbai-jwt curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $T" -F image=@/fx/print-900x500.png http://127.0.0.1:8080/v1/ocr)" 200
check "--network none: attacker-signed token -> 401" "$(docker exec nbai-jwt curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $(tok --key attacker)" -F image=@/fx/print-900x500.png http://127.0.0.1:8080/v1/ocr)" 401

echo "== 7. logs hold no token, subject or key id"
docker logs nbai-jwt > "$OUT/jwt-offline.log" 2>&1
for s in "$T" offline quota-a quota-b carol "Bearer" k1 k2; do grep -qF -- "$s" "$OUT/jwt-api.log" "$OUT/jwt-offline.log" && fail "log contains '$s'" || true; done; pass "no token, subject, kid or Authorization text in the API logs"

echo "== result"; [ "$FAILS" = 0 ] && echo "RESULT PASS" || echo "RESULT FAIL ($FAILS)"; exit "$FAILS"
