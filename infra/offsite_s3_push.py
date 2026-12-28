#!/usr/bin/env python3
"""Push DB dumps and uploaded media to an S3-compatible bucket (off-VPS backup).

Pure Python 3 standard library (no pip packages needed on the VPS).
Supports AWS S3, Cloudflare R2, Backblaze B2, and MinIO via Signature Version 4.

Enable by setting these in the VPS `.env`:
  NBAI_BACKUP_S3_BUCKET=your-private-backup-bucket
  AWS_DEFAULT_REGION=us-east-1              # use `auto` for Cloudflare R2
  AWS_ACCESS_KEY_ID=...
  AWS_SECRET_ACCESS_KEY=...
  # Optional custom S3 endpoint (R2: https://<accountid>.r2.cloudflarestorage.com,
  # Backblaze B2: https://s3.<region>.backblazeb2.com). When set, path-style URLs are used.
  NBAI_BACKUP_S3_ENDPOINT=
  NBAI_BACKUP_S3_PREFIX=nbai-backups

If NBAI_BACKUP_S3_BUCKET is empty, this script is a safe no-op (exit 0).
Never deletes remote objects and never uploads `.env` or secrets.
"""
import argparse
import datetime
import hashlib
import hmac
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path


def parse_env_file(path: str) -> dict:
    """Read simple KEY=VALUE dotenv lines without executing shell code."""
    out = {}
    p = Path(path)
    if not p.is_file():
        return out
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            out[k] = v
    return out


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _quote(s: str) -> str:
    return urllib.parse.quote(s, safe="-_.~")


def _quote_key(key: str) -> str:
    return "/".join(_quote(part) for part in key.split("/"))


def _canonical_query(query: str) -> str:
    """Canonical query string matching AWS botocore (preserves encoded tokens verbatim)."""
    if not query:
        return ""
    key_val_pairs = []
    for pair in query.split("&"):
        k, _, v = pair.partition("=")
        key_val_pairs.append((k, v))
    key_val_pairs.sort()
    return "&".join(f"{k}={v}" for k, v in key_val_pairs)


def sign_v4_headers(
    method: str,
    url: str,
    region: str,
    access_key: str,
    secret_key: str,
    body: bytes = b"",
    session_token: str | None = None,
    now: datetime.datetime | None = None,
    service: str = "s3",
) -> dict:
    """Compute SigV4 headers compatible with AWS botocore (host;x-amz-date signing)."""
    u = urllib.parse.urlsplit(url)
    host = u.netloc
    now = now or datetime.datetime.now(datetime.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    payload_hash = hashlib.sha256(body or b"").hexdigest()
    to_sign = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    out_headers = {"X-Amz-Date": amz_date, "X-Amz-Content-SHA256": payload_hash}
    if session_token:
        to_sign["x-amz-security-token"] = session_token
        out_headers["X-Amz-Security-Token"] = session_token

    names = sorted(to_sign)
    canonical_headers = "".join(f"{k}:{to_sign[k].strip()}\n" for k in names)
    signed_headers = ";".join(names)
    canonical_uri = u.path or "/"
    canonical_request = "\n".join([
        method.upper(), canonical_uri, _canonical_query(u.query),
        canonical_headers, signed_headers, payload_hash,
    ])

    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256", amz_date, scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])
    k_date = _hmac(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, service)
    k_signing = _hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out_headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return out_headers


class S3Error(RuntimeError):
    pass


class S3Client:
    def __init__(
        self, bucket: str, region: str, access_key: str, secret_key: str,
        endpoint: str | None = None, session_token: str | None = None, timeout: float = 60.0,
    ):
        self.bucket = bucket
        self.region = region or "us-east-1"
        self.access_key = access_key
        self.secret_key = secret_key
        self.endpoint = endpoint.rstrip("/") if endpoint else None
        self.session_token = session_token
        self.timeout = timeout

    def _url(self, key: str = "", pairs: list | None = None) -> str:
        if self.endpoint:
            base = f"{self.endpoint}/{_quote_key(self.bucket)}"
        else:
            base = f"https://{_quote_key(self.bucket)}.s3.{self.region}.amazonaws.com"
        url = f"{base}/{_quote_key(key)}"
        if pairs:
            qs = "&".join(f"{_quote(str(k))}={_quote(str(v))}" for k, v in pairs)
            url = f"{url}?{qs}"
        return url

    def _request(self, method: str, url: str, body: bytes = b"") -> bytes:
        headers = sign_v4_headers(
            method, url, self.region, self.access_key, self.secret_key,
            body=body, session_token=self.session_token,
        )
        req = urllib.request.Request(url, data=body if method != "GET" else None, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            detail = e.read()[:400].decode("utf-8", errors="replace")
            raise S3Error(f"S3 {method} failed HTTP {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            raise S3Error(f"S3 {method} connection error: {e.reason}") from e

    def put_object(self, key: str, data: bytes) -> None:
        self._request("PUT", self._url(key), body=data)

    def list_objects(self, prefix: str) -> dict:
        found = {}
        token = None
        while True:
            pairs = [("list-type", "2"), ("prefix", prefix)]
            if token:
                pairs.append(("continuation-token", token))
            raw = self._request("GET", self._url("", pairs))
            root = ET.fromstring(raw)
            for elem in root.iter():
                tag = elem.tag.split("}")[-1]
                if tag == "Contents":
                    ck = csize = None
                    for child in elem:
                        ctag = child.tag.split("}")[-1]
                        if ctag == "Key":
                            ck = child.text or ""
                        elif ctag == "Size":
                            csize = int(child.text or "0")
                    if ck is not None:
                        found[ck] = csize or 0
            is_trunc = any(
                (e.text or "").strip().lower() == "true"
                for e in root.iter() if e.tag.split("}")[-1] == "IsTruncated"
            )
            if not is_trunc:
                break
            token = next(
                (e.text for e in root.iter() if e.tag.split("}")[-1] == "NextContinuationToken"),
                None,
            )
            if not token:
                break
        return found

    def sync_dir(self, local_dir: str, remote_prefix: str) -> tuple:
        """Upload new/changed files by size; never delete remote objects.

        Returns (uploaded_count, skipped_count, errors_list).
        """
        rp = remote_prefix.strip("/")
        remote = self.list_objects(f"{rp}/" if rp else "")
        root_dir = Path(local_dir)
        uploaded = skipped = 0
        errors = []
        files = sorted(p for p in root_dir.rglob("*") if p.is_file())
        for p in files:
            rel = p.relative_to(root_dir).as_posix()
            key = f"{rp}/{rel}" if rp else rel
            try:
                size = p.stat().st_size
                if remote.get(key) == size:
                    skipped += 1
                    continue
                self.put_object(key, p.read_bytes())
                uploaded += 1
            except Exception as e:
                errors.append(f"{key}: {e}")
        return uploaded, skipped, errors


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Off-VPS S3 backup push (stdlib only)")
    ap.add_argument("--env-file", default="/opt/nbai/.env")
    ap.add_argument("--prefix", default=None)
    ap.add_argument("--upload", action="append", nargs=2, default=[], metavar=("LOCAL_FILE", "KEY"))
    ap.add_argument("--media-dir", action="append", default=[])
    args = ap.parse_args(argv)

    cfg = parse_env_file(args.env_file)
    for k in (
        "NBAI_BACKUP_S3_BUCKET", "NBAI_BACKUP_S3_PREFIX", "NBAI_BACKUP_S3_ENDPOINT",
        "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
    ):
        if k in os.environ:
            cfg[k] = os.environ[k]

    bucket = (cfg.get("NBAI_BACKUP_S3_BUCKET") or "").strip()
    if not bucket:
        print("off-VPS S3 push disabled (NBAI_BACKUP_S3_BUCKET not set)")
        return 0

    access_key = (cfg.get("AWS_ACCESS_KEY_ID") or "").strip()
    secret_key = (cfg.get("AWS_SECRET_ACCESS_KEY") or "").strip()
    if not access_key or not secret_key:
        print("ERROR: NBAI_BACKUP_S3_BUCKET is set but AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY missing", file=sys.stderr)
        return 2

    region = (cfg.get("AWS_DEFAULT_REGION") or "").strip() or "us-east-1"
    endpoint = (cfg.get("NBAI_BACKUP_S3_ENDPOINT") or "").strip() or None
    token = (cfg.get("AWS_SESSION_TOKEN") or "").strip() or None
    prefix = (args.prefix if args.prefix is not None else cfg.get("NBAI_BACKUP_S3_PREFIX", "nbai-backups")).strip("/")

    client = S3Client(bucket, region, access_key, secret_key, endpoint=endpoint, session_token=token)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    errors = []
    up_total = skip_total = 0

    for local_file, rel_key in args.upload:
        key = f"{prefix}/{rel_key.strip('/')}" if prefix else rel_key.strip("/")
        try:
            data = Path(local_file).read_bytes()
            client.put_object(key, data)
            up_total += 1
            print(f"off-VPS pushed {key} ({len(data)} bytes) @ {ts}")
        except Exception as e:
            errors.append(f"{key}: {e}")

    for mdir in args.media_dir:
        if not Path(mdir).is_dir():
            continue
        target = f"{prefix}/media" if prefix else "media"
        up, sk, errs = client.sync_dir(mdir, target)
        up_total += up
        skip_total += sk
        errors.extend(errs)
        print(f"off-VPS media sync {mdir}: uploaded={up} unchanged={sk} errors={len(errs)} @ {ts}")

    if errors:
        for err in errors[:20]:
            print(f"OFF-VPS PUSH ERROR: {err}", file=sys.stderr)
        return 1
    print(f"off-VPS push OK (uploaded={up_total}, unchanged_skipped={skip_total}) @ {ts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
