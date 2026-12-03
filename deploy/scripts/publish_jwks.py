"""Publish a validated OIDC key snapshot for the offline OCR API."""

import base64
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib import error, parse, request


MAX_BYTES = 256 * 1024
P256_PRIME = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, response, code, msg, headers, new_url):
        return None


def require_https(url):
    if not isinstance(url, str) or any(char.isspace() or ord(char) < 32 for char in url):
        raise ValueError("expected an HTTPS URL")
    parts = parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or "#" in url:
        raise ValueError("expected an HTTPS URL without credentials or fragment")
    return parts


def unique_object(pairs):
    result = {}
    for field, value in pairs:
        if field in result:
            raise ValueError("duplicate JSON member in provider response")
        result[field] = value
    return result


def fetch_json(url):
    require_https(url)
    opener = request.build_opener(NoRedirect())
    query = request.Request(url, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
    try:
        with opener.open(query, timeout=15) as response:
            if response.status != 200:
                raise ValueError("expected HTTP 200 from provider")
            body = response.read(MAX_BYTES + 1)
    except error.HTTPError as exc:
        raise ValueError(f"provider returned HTTP {exc.code}") from exc
    except (OSError, HTTPException) as exc:
        raise ValueError("provider HTTPS request failed") from exc
    if len(body) > MAX_BYTES:
        raise ValueError("provider response exceeds the size limit")
    try:
        document = json.loads(body, object_pairs_hook=unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid provider JSON") from exc
    if not isinstance(document, dict):
        raise ValueError("expected a provider JSON object")
    return document


def key_bytes(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,1366}", value):
        raise ValueError("invalid public key encoding")
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except ValueError as exc:
        raise ValueError("invalid public key encoding") from exc
    if base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=") != value:
        raise ValueError("noncanonical public key encoding")
    return decoded


def public_signing_keys(document):
    entries = document.get("keys")
    if not isinstance(entries, list):
        raise ValueError("provider JWKS has no keys array")
    keys = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("invalid provider JWK")
        if entry.get("use", "sig") != "sig":
            continue
        if "key_ops" in entry:
            operations = entry["key_ops"]
            if not isinstance(operations, list):
                raise ValueError("invalid key_ops in provider JWK")
            if "verify" not in operations:
                continue
        kind = entry.get("kty")
        if kind == "RSA" and entry.get("alg", "RS256") == "RS256":
            modulus = int.from_bytes(key_bytes(entry.get("n")), "big")
            exponent = int.from_bytes(key_bytes(entry.get("e")), "big")
            if not (2048 <= modulus.bit_length() <= 8192 and modulus % 2 and 3 <= exponent <= 0xFFFFFFFF and exponent % 2):
                raise ValueError("invalid RSA public key")
            fields, algorithm = ("n", "e"), "RS256"
        elif kind == "EC" and entry.get("crv") == "P-256" and entry.get("alg", "ES256") == "ES256":
            x_bytes = key_bytes(entry.get("x"))
            y_bytes = key_bytes(entry.get("y"))
            x_coord = int.from_bytes(x_bytes, "big")
            y_coord = int.from_bytes(y_bytes, "big")
            if (len(x_bytes) != 32 or len(y_bytes) != 32 or max(x_coord, y_coord) >= P256_PRIME
                    or (y_coord**2 - x_coord**3 + 3 * x_coord - P256_B) % P256_PRIME):
                raise ValueError("invalid P-256 public key")
            fields, algorithm = ("crv", "x", "y"), "ES256"
        else:
            continue
        kid = entry.get("kid")
        if not isinstance(kid, str) or not kid.strip() or len(kid) > 256 or kid in keys:
            raise ValueError("missing, invalid or duplicate signing key ID")
        keys[kid] = {"kty": kind, "kid": kid, "alg": algorithm, "use": "sig",
                     **{field: entry[field] for field in fields}}
    if not keys:
        raise ValueError("no usable RS256 or ES256 public signing keys")
    return list(keys.values())


def publish_snapshot(issuer, directory):
    if require_https(issuer).query or "?" in issuer:
        raise ValueError("issuer URL cannot contain a query")
    metadata = fetch_json(issuer.rstrip("/") + "/.well-known/openid-configuration")
    if metadata.get("issuer") != issuer:
        raise ValueError("discovery issuer does not match the configured issuer")
    jwks_uri = metadata.get("jwks_uri")
    require_https(jwks_uri)
    keys = public_signing_keys(fetch_json(jwks_uri))
    snapshot = json.dumps({"keys": keys, "refreshed_at": int(time.time())}, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(snapshot) > MAX_BYTES:
        raise ValueError("snapshot exceeds the API size limit")

    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".jwks-", delete=False) as stream:
            temp_path = Path(stream.name)
            stream.write(snapshot)
            stream.flush()
            temp_path.chmod(0o644)
            os.fsync(stream.fileno())
        temp_path.replace(directory / "jwks.json")
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return len(keys)


def main():
    issuer = os.environ.get("NBAI_JWT_ISSUER")
    directory = os.environ.get("NBAI_JWKS_DIR")
    if not issuer or not directory:
        print("Set NBAI_JWT_ISSUER and NBAI_JWKS_DIR before publishing", file=sys.stderr)
        return 2
    try:
        count = publish_snapshot(issuer, Path(directory))
    except (ValueError, OSError) as exc:
        print(f"JWKS refresh failed; existing snapshot unchanged: {exc}", file=sys.stderr)
        return 1
    print(f"Published JWKS snapshot with {count} signing key(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
