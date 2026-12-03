#!/usr/bin/env python3
"""LOCAL TEST ISSUER for the OCR API's jwt mode: throwaway keys and tokens only. It is not an identity provider and never talks to one.
  test-issuer.py init DIR                  -> DIR/private/*.pem, DIR/jwks/jwks.json (public keys k1 RSA + e1 EC); k2, k3 (RSA) are generated but NOT published
  test-issuer.py token DIR [options]       -> prints a signed token
  test-issuer.py publish DIR k1,k2 [--refreshed-at EPOCH] [--keep-mtime]
                                           -> writes the SNAPSHOT atomically (temp file + rename in the same directory): {"keys":[...], "refreshed_at": EPOCH}
  test-issuer.py refresh DIR [--refreshed-at EPOCH]
                                           -> republishes the CURRENT keys with a new refreshed_at (what a successful provider refresh with unchanged keys looks like)

LOCAL TEST PUBLISHER for the snapshot file contract that the production publisher must follow (it is NOT that publisher and talks to no provider):
  * ONE file, jwks.json: a JWK Set (public keys only) plus the top-level integer member "refreshed_at" = Unix seconds of the last SUCCESSFUL fetch AND validation of the
    provider's key set. Keys and freshness are therefore one consistent snapshot.
  * Replace it atomically (write a temp file in the same directory, then rename over it). Rewriting or touching without a new refreshed_at does NOT renew freshness.
"""
import argparse, json, os, sys, time, base64
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa, ec

def b64u(n: int) -> str:
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()

def jwk_of(key, kid):
    pub = key.public_key()
    if isinstance(pub, rsa.RSAPublicKey):
        n = pub.public_numbers()
        return {"kty": "RSA", "kid": kid, "use": "sig", "alg": "RS256", "n": b64u(n.n), "e": b64u(n.e)}
    n = pub.public_numbers()
    return {"kty": "EC", "kid": kid, "use": "sig", "alg": "ES256", "crv": "P-256", "x": b64u(n.x).rjust(43, "A"), "y": b64u(n.y).rjust(43, "A")}

def snapshot_bytes(keys, refreshed_at):
    return json.dumps({"keys": keys, "refreshed_at": refreshed_at}, separators=(",", ":")).encode()

def write_snapshot(d, keys, refreshed_at, keep_mtime=False):
    path = f"{d}/jwks/jwks.json"; tmp = f"{d}/jwks/.jwks.tmp"
    old = os.stat(path).st_mtime_ns if keep_mtime and os.path.exists(path) else None
    open(tmp, "wb").write(snapshot_bytes(keys, refreshed_at)); os.chmod(tmp, 0o644)
    if old is not None: os.utime(tmp, ns=(old, old))      # replacement carrying the SAME mtime as the file it replaces
    os.replace(tmp, path)                                  # atomic rename inside the mounted directory

def load(d, name):
    return serialization.load_pem_private_key(open(f"{d}/private/{name}.pem", "rb").read(), None)

def main():
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("init").add_argument("dir")
    p = sub.add_parser("publish"); p.add_argument("dir"); p.add_argument("kids"); p.add_argument("--refreshed-at", type=int, default=None); p.add_argument("--keep-mtime", action="store_true")
    r = sub.add_parser("refresh"); r.add_argument("dir"); r.add_argument("--refreshed-at", type=int, default=None)
    t = sub.add_parser("token"); t.add_argument("dir")
    t.add_argument("--kid", default="k1"); t.add_argument("--key", default=None, help="private key file name (default: same as --kid; use 'attacker' for a wrong key)")
    t.add_argument("--alg", default="RS256"); t.add_argument("--sub", default="alice"); t.add_argument("--exp", type=int, default=300)
    t.add_argument("--iss", default="https://issuer.test.invalid/"); t.add_argument("--aud", default="notebook-ai-ocr-api")
    t.add_argument("--scope", default="openid ocr:recognize"); t.add_argument("--nokid", action="store_true"); t.add_argument("--typ", default=None)
    t.add_argument("--none", action="store_true", help="unsigned (alg none)"); t.add_argument("--hs256-confusion", action="store_true")
    a = ap.parse_args()
    if a.cmd == "init":
        os.makedirs(f"{a.dir}/private", exist_ok=True); os.makedirs(f"{a.dir}/jwks", exist_ok=True)
        keys = {"k1": rsa.generate_private_key(65537, 2048), "k2": rsa.generate_private_key(65537, 2048), "k3": rsa.generate_private_key(65537, 2048), "attacker": rsa.generate_private_key(65537, 2048), "e1": ec.generate_private_key(ec.SECP256R1())}
        for k, v in keys.items():
            open(f"{a.dir}/private/{k}.pem", "wb").write(v.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        write_snapshot(a.dir, [jwk_of(keys["k1"], "k1"), jwk_of(keys["e1"], "e1")], int(time.time()))
    elif a.cmd == "publish":
        ks = [jwk_of(load(a.dir, k), k) for k in a.kids.split(",")]
        write_snapshot(a.dir, ks, a.refreshed_at if a.refreshed_at is not None else int(time.time()), a.keep_mtime)
    elif a.cmd == "refresh":
        cur = json.load(open(f"{a.dir}/jwks/jwks.json"))
        write_snapshot(a.dir, cur["keys"], a.refreshed_at if a.refreshed_at is not None else int(time.time()))
    elif a.cmd == "token":
        now = int(time.time())
        claims = {"iss": a.iss, "aud": a.aud, "sub": a.sub, "iat": now, "exp": now + a.exp, "scope": a.scope}
        if a.none:
            print(jwt.encode(claims, None, algorithm="none", headers={"kid": a.kid}))
        elif a.hs256_confusion:
            pub = load(a.dir, a.kid).public_key().public_numbers().n.to_bytes(256, "big")[:32]
            print(jwt.encode(claims, pub, algorithm="HS256", headers={"kid": a.kid}))
        else:
            headers = {} if a.nokid else {"kid": a.kid}
            if a.typ: headers["typ"] = a.typ
            print(jwt.encode(claims, load(a.dir, a.key or a.kid), algorithm=a.alg, headers=headers))
    else:
        ap.print_help(); sys.exit(2)

main()
