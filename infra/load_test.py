#!/usr/bin/env python3
"""Safe, read-only HTTP load test measuring real p50 / p95 / p99 latency.

Pure Python 3 standard library. Tests ONLY GET endpoints after at most ONE login,
so it never uploads files, never enqueues OCR jobs, and never trips write/OCR rate limits
(reads are never throttled by WriteThrottle).

Examples:
  # Public unauthenticated smoke check (measures GET /api/csrf/):
  python3 infra/load_test.py --base-url https://handwriting.maxdigitaltechnologies.com

  # Authenticated API check (one login, then GET /api/documents/ and /api/me/):
  python3 infra/load_test.py --base-url https://handwriting.maxdigitaltechnologies.com \
      --username myuser --password 'mypass' --requests 60 --concurrency 5 --max-p95-ms 1500

Exit codes:
  0 = all endpoints met target (no non-2xx errors, p95 <= --max-p95-ms)
  1 = measured traffic succeeded but SLO/error target failed (non-2xx or p95 above target)
  2 = configuration, connection, warmup, or login failure (load test aborted before measuring)
"""
import argparse
import concurrent.futures
import json
import math
import ssl
import sys
import time
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from pathlib import Path


def percentile(sorted_vals: list, p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return round(sorted_vals[int(k)], 2)
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo), 2)


def http_request(base_url: str, path: str, method: str = "GET", headers: dict | None = None,
                 data: bytes | None = None, timeout: float = 20.0):
    url = base_url.rstrip("/") + path
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    ctx = ssl.create_default_context()
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            body = resp.read()
            ms = (time.perf_counter() - t0) * 1000.0
            return resp.status, resp.headers.get_all("Set-Cookie") or [], ms, b""
    except urllib.error.HTTPError as e:
        raw = e.read()[:300]
        ms = (time.perf_counter() - t0) * 1000.0
        return e.code, e.headers.get_all("Set-Cookie") or [], ms, raw
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        ms = (time.perf_counter() - t0) * 1000.0
        return 0, [], ms, str(e).encode("utf-8", errors="replace")


def _cookie_header(jar: dict) -> str:
    return "; ".join(f"{k}={v}" for k, v in jar.items())


def _merge_cookies(jar: dict, set_cookie_list: list) -> None:
    for sc in set_cookie_list or []:
        try:
            c = SimpleCookie()
            c.load(sc)
            for k, morsel in c.items():
                jar[k] = morsel.value
        except Exception:
            continue


def login_session(base_url: str, username: str, password: str, timeout: float) -> tuple:
    jar = {}
    st, sc, _, body = http_request(base_url, "/api/csrf/", headers={"Accept": "application/json"}, timeout=timeout)
    _merge_cookies(jar, sc)
    if st != 200:
        raise RuntimeError(f"GET /api/csrf/ failed (HTTP {st}) — check --base-url: {body[:150]!r}")

    csrf = jar.get("csrftoken", "")
    payload = json.dumps({"username": username, "password": password, "remember": True}).encode("utf-8")
    hdrs = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-CSRFToken": csrf,
        "Cookie": _cookie_header(jar),
        "Origin": base_url.rstrip("/"),
        "Referer": base_url.rstrip("/") + "/",
    }
    st, sc, _, body = http_request(base_url, "/api/login/", method="POST", headers=hdrs, data=payload, timeout=timeout)
    _merge_cookies(jar, sc)
    if not (200 <= st < 300):
        raise RuntimeError(f"login failed (HTTP {st}) — check --username/--password: {body[:150]!r}")
    return jar, jar.get("csrftoken", csrf)


def measure_path(base_url: str, path: str, cookie_hdr: str, count: int, concurrency: int,
                 timeout: float, max_p95_ms: float) -> dict:
    hdrs = {"Accept": "application/json", "Connection": "close"}
    if cookie_hdr:
        hdrs["Cookie"] = cookie_hdr

    def one(_):
        st, _, ms, body = http_request(base_url, path, headers=hdrs, timeout=timeout)
        err = "" if 200 <= st < 300 else f"HTTP {st}: {body[:120].decode('utf-8', errors='replace')}"
        return st, ms, err

    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(one, range(count)))
    elapsed = max(time.perf_counter() - t0, 1e-6)

    vals = sorted(r[1] for r in results)
    status_counts = {}
    errors = []
    for st, _, err in results:
        status_counts[str(st)] = status_counts.get(str(st), 0) + 1
        if err and len(errors) < 5:
            errors.append(err)

    p95 = percentile(vals, 0.95)
    non2xx = sum(v for k, v in status_counts.items() if not (200 <= int(k) < 300))
    ok = (non2xx == 0) and p95 <= max_p95_ms

    return {
        "path": path,
        "count": count,
        "concurrency": concurrency,
        "duration_s": round(elapsed, 3),
        "rps": round(count / elapsed, 1),
        "status_counts": status_counts,
        "non2xx_count": non2xx,
        "p50_ms": percentile(vals, 0.50),
        "p95_ms": p95,
        "p99_ms": percentile(vals, 0.99),
        "max_ms": round(max(vals), 2) if vals else 0.0,
        "target_p95_ms": max_p95_ms,
        "ok": ok,
        "sample_errors": errors,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Read-only p50/p95/p99 HTTP load test (safe on production GETs)")
    ap.add_argument("--base-url", default="https://handwriting.maxdigitaltechnologies.com")
    ap.add_argument("--username", default="")
    ap.add_argument("--password", default="")
    ap.add_argument("--requests", type=int, default=60, help="measured requests per endpoint (default 60)")
    ap.add_argument("--concurrency", type=int, default=5, help="concurrent client threads (default 5)")
    ap.add_argument("--max-p95-ms", type=float, default=1500.0, help="maximum acceptable p95 in ms (default 1500)")
    ap.add_argument("--timeout", type=float, default=20.0, help="per-request timeout in seconds (default 20)")
    ap.add_argument("--warmup", type=int, default=5, help="warmup GET requests before measuring (default 5)")
    ap.add_argument("--paths", default="", help="optional comma-separated GET paths to test (must start with /)")
    ap.add_argument("--json-out", default="", help="optional file path to save JSON report")
    args = ap.parse_args(argv)

    if args.requests < 1 or args.concurrency < 1 or args.concurrency > 100:
        print("ERROR: --requests must be >=1 and --concurrency between 1 and 100", file=sys.stderr)
        return 2

    base_url = args.base_url.rstrip("/")
    if not (base_url.startswith("https://") or base_url.startswith("http://")):
        print("ERROR: --base-url must start with http:// or https://", file=sys.stderr)
        return 2

    jar = {}
    csrf = ""
    try:
        if args.username or args.password:
            if not (args.username and args.password):
                print("ERROR: pass both --username and --password (or neither)", file=sys.stderr)
                return 2
            jar, csrf = login_session(base_url, args.username, args.password, args.timeout)
            paths = [p.strip() for p in args.paths.split(",") if p.strip()] or ["/api/documents/?page=1", "/api/me/"]
        else:
            paths = [p.strip() for p in args.paths.split(",") if p.strip()] or ["/api/csrf/"]

        for p in paths:
            if not p.startswith("/"):
                print(f"ERROR: path must start with '/': {p}", file=sys.stderr)
                return 2

        cookie_hdr = _cookie_header(jar)
        # Warmup on first path; any non-2xx here means wrong URL/auth before load measurement.
        for _ in range(max(0, args.warmup)):
            st, _, _, body = http_request(base_url, paths[0], headers={"Cookie": cookie_hdr}, timeout=args.timeout)
            if not (200 <= st < 300):
                raise RuntimeError(f"warmup GET {paths[0]} failed (HTTP {st}): {body[:120]!r}")

        reports = []
        for p in paths:
            reports.append(measure_path(base_url, p, cookie_hdr, args.requests, args.concurrency, args.timeout, args.max_p95_ms))
    except Exception as e:
        print(f"ERROR: load test aborted: {e}", file=sys.stderr)
        return 2
    finally:
        if args.username and jar:
            try:
                hdrs = {
                    "X-CSRFToken": jar.get("csrftoken", csrf),
                    "Cookie": _cookie_header(jar),
                    "Origin": base_url,
                    "Referer": base_url + "/",
                    "Content-Length": "0",
                }
                http_request(base_url, "/api/logout/", method="POST", headers=hdrs, data=b"", timeout=args.timeout)
            except Exception:
                pass

    all_ok = all(r["ok"] for r in reports)
    out = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_url": base_url,
        "authenticated": bool(args.username),
        "max_p95_ms_target": args.max_p95_ms,
        "ok": all_ok,
        "endpoints": reports,
    }
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(out, indent=2), encoding="utf-8")

    print(f"Load test @ {out['ts']} -> {base_url} (concurrency={args.concurrency}, target p95 <= {args.max_p95_ms}ms)")
    for r in reports:
        status_str = "PASS" if r["ok"] else "FAIL"
        print(
            f"  [{status_str}] {r['path']}: n={r['count']} rps={r['rps']} "
            f"p50={r['p50_ms']}ms p95={r['p95_ms']}ms p99={r['p99_ms']}ms "
            f"statuses={r['status_counts']}"
        )
        for err in r["sample_errors"][:2]:
            print(f"         sample error: {err}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
