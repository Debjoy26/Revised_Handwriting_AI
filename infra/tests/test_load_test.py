"""Concurrency & behavior tests for infra/load_test.py (pure stdlib, no botocore needed)."""
import http.server
import json
import sys
import threading
import time
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import load_test  # noqa: E402


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, code, obj, cookies=()):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for c in cookies:
            self.send_header("Set-Cookie", c)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        srv = self.server
        if path == "/api/csrf/":
            self._json(200, {"ok": True}, ["csrftoken=tok123; Path=/"])
            return
        with srv.lock:
            srv.get_counts[path] = srv.get_counts.get(path, 0) + 1
        cookie = self.headers.get("Cookie", "")
        if path.startswith("/api/documents") or path == "/api/me/":
            # Strictly verify session cookie is attached on every concurrent request.
            if "sessionid=sess-good" not in cookie:
                self._json(403, {"detail": "Authentication credentials were not provided."})
                return
            if path.startswith("/api/documents"):
                time.sleep(0.015)
                self._json(200, {"count": 0, "results": []})
            else:
                self._json(200, {"username": "loadu"})
            return
        self._json(404, {"detail": "not found"})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        srv = self.server
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        if path == "/api/login/":
            data = json.loads(raw.decode("utf-8") or "{}")
            if data.get("username") == "loadu" and data.get("password") == "good-pass":
                self._json(200, {"username": "loadu"}, [
                    "sessionid=sess-good; Path=/",
                    "csrftoken=tok-after-login; Path=/",
                ])
            else:
                self._json(401, {"detail": "invalid credentials"})
            return
        if path == "/api/logout/":
            with srv.lock:
                srv.logout_count += 1
            self._json(200, {"ok": True}, ["sessionid=; Max-Age=0; Path=/"])
            return
        self._json(404, {})


class LoadTestScriptBehaviorTest(unittest.TestCase):
    def setUp(self):
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.lock = threading.Lock()
        self.httpd.get_counts = {}
        self.httpd.logout_count = 0
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_concurrent_authenticated_run_sends_cookies_and_logs_out(self):
        rc = load_test.main([
            "--base-url", self.base_url,
            "--username", "loadu", "--password", "good-pass",
            "--requests", "40", "--concurrency", "6", "--warmup", "2",
            "--max-p95-ms", "5000",
        ])
        self.assertEqual(rc, 0)
        # 2 warmup + 40 measured = 42 requests on documents endpoint, ALL with session cookie (none 403).
        self.assertEqual(self.httpd.get_counts.get("/api/documents/", 0), 42)  # 2 warmup + 40 measured
        self.assertEqual(self.httpd.get_counts.get("/api/me/", 0), 40)         # 40 measured (warmup on first path only)
        self.assertEqual(self.httpd.logout_count, 1)

    def test_anonymous_run_hits_csrf_only(self):
        rc = load_test.main([
            "--base-url", self.base_url, "--requests", "15", "--concurrency", "3", "--max-p95-ms", "5000",
        ])
        self.assertEqual(rc, 0)
        self.assertNotIn("/api/documents/", self.httpd.get_counts)

    def test_bad_login_exits_2_without_running_load(self):
        rc = load_test.main([
            "--base-url", self.base_url, "--username", "loadu", "--password", "wrong",
            "--requests", "30",
        ])
        self.assertEqual(rc, 2)
        self.assertNotIn("/api/documents/", self.httpd.get_counts, "must never fire load after failed login")


if __name__ == "__main__":
    unittest.main()
