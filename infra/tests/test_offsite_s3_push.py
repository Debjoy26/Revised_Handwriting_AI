"""Tests for infra/offsite_s3_push.py.

SigV4 output is compared byte-for-byte against AWS's official `botocore` signer
(installed in backend/.venv), and uploads/list/sync/CLI are tested against a real
in-process HTTP server speaking S3 REST XML.
"""
import datetime
import http.server
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import offsite_s3_push as mod  # noqa: E402

from botocore.auth import S3SigV4Auth  # noqa: E402
from botocore.awsrequest import AWSRequest  # noqa: E402
from botocore.credentials import Credentials  # noqa: E402

FIXED_DT = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
AK = "AKIAIOSFODNN7EXAMPLE"
SK = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"


def _botocore_headers(method: str, url: str, region: str, body: bytes = b"", token: str | None = None) -> dict:
    real_dt = datetime.datetime
    fixed = FIXED_DT

    class FixedDateTime(real_dt):
        @staticmethod
        def now(tz=None):
            return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)

    with patch("botocore.auth.datetime.datetime", FixedDateTime):
        req = AWSRequest(method=method, url=url, data=body if body else None)
        S3SigV4Auth(Credentials(AK, SK, token), "s3", region).add_auth(req)
        return {k.lower(): v for k, v in req.headers.items()}


class SigV4MatchesBotocoreTest(unittest.TestCase):
    def _check(self, method, url, region, body=b"", token=None):
        expected = _botocore_headers(method, url, region, body, token)
        got = mod.sign_v4_headers(method, url, region, AK, SK, body=body, session_token=token, now=FIXED_DT)
        self.assertEqual(got["Authorization"], expected["authorization"], f"mismatch for {url}")
        self.assertEqual(got["X-Amz-Date"], expected["x-amz-date"])
        self.assertEqual(got["X-Amz-Content-SHA256"], expected["x-amz-content-sha256"])

    def test_put_object_signature(self):
        self._check("PUT", "https://my-bucket.s3.us-east-1.amazonaws.com/nbai-backups/db/pg.dump", "us-east-1", b"binary\x00data")

    def test_key_with_spaces_and_plus(self):
        # Use our client's exact URL builder for keys with spaces/special chars.
        client = mod.S3Client("my-bucket", "us-east-1", AK, SK)
        url = client._url("nbai-backups/media/pages/a b+c(1).png")
        expected = _botocore_headers("PUT", url, "us-east-1", b"img")
        got = mod.sign_v4_headers("PUT", url, "us-east-1", AK, SK, body=b"img", now=FIXED_DT)
        self.assertEqual(got["Authorization"], expected["authorization"])

    def test_get_list_query_and_session_token(self):
        client = mod.S3Client("my-bucket", "auto", AK, SK)
        url = client._url("", [("list-type", "2"), ("prefix", "nbai back/a")])
        expected = _botocore_headers("GET", url, "auto", b"", "SESSIONTOKEN==")
        got = mod.sign_v4_headers("GET", url, "auto", AK, SK, body=b"", session_token="SESSIONTOKEN==", now=FIXED_DT)
        self.assertEqual(got["Authorization"], expected["authorization"])
        self.assertEqual(got["X-Amz-Security-Token"], "SESSIONTOKEN==")

    def test_custom_endpoint_path_style(self):
        client = mod.S3Client("my-bucket", "auto", AK, SK, endpoint="https://acct123.r2.cloudflarestorage.com")
        url = client._url("nbai-backups/db/pg.dump")
        self.assertTrue(url.startswith("https://acct123.r2.cloudflarestorage.com/my-bucket/"))
        expected = _botocore_headers("PUT", url, "auto", b"dump")
        got = mod.sign_v4_headers("PUT", url, "auto", AK, SK, body=b"dump", now=FIXED_DT)
        self.assertEqual(got["Authorization"], expected["authorization"])


class _FakeS3Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _handle(self):
        u = urllib.parse.urlsplit(self.path)
        srv = self.server
        with srv.lock:
            srv.requests.append((self.command, self.path, dict(self.headers)))
            # bucket path: /<bucket>/<key...>
            parts = u.path.lstrip("/").split("/", 1)
            key = parts[1] if len(parts) > 1 else ""
            q = urllib.parse.parse_qs(u.query)
            if self.command == "GET" and q.get("list-type") == ["2"]:
                prefix = q.get("prefix", [""])[0]
                token = q.get("continuation-token", [None])[0]
                all_keys = sorted(k for k in srv.objects if k.startswith(prefix))
                # Force 2-page pagination in tests to verify continuation-token logic.
                page_size = srv.page_size
                start = int(token or 0)
                page = all_keys[start:start + page_size]
                nxt = start + page_size
                truncated = nxt < len(all_keys)
                items = "".join(
                    f"<Contents><Key>{k}</Key><Size>{len(srv.objects[k])}</Size></Contents>" for k in page
                )
                xml = (
                    f'<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                    f"<IsTruncated>{'true' if truncated else 'false'}</IsTruncated>"
                    + (f"<NextContinuationToken>{nxt}</NextContinuationToken>" if truncated else "")
                    + items + "</ListBucketResult>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(xml)))
                self.end_headers()
                self.wfile.write(xml)
                return
            if self.command == "PUT":
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                if srv.fail_put:
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"<Error><Code>InternalError</Code></Error>")
                    return
                srv.objects[key] = body
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(400)
            self.end_headers()

    do_GET = _handle
    do_PUT = _handle


class OffsitePushTest(unittest.TestCase):
    def setUp(self):
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeS3Handler)
        self.httpd.lock = threading.Lock()
        self.httpd.requests = []
        self.httpd.objects = {}
        self.httpd.page_size = 2
        self.httpd.fail_put = False
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.endpoint = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.env_file = self.tmp_path / ".env"
        self.env_file.write_text(
            "NBAI_BACKUP_S3_BUCKET=test-bucket\n"
            f"NBAI_BACKUP_S3_ENDPOINT={self.endpoint}\n"
            "AWS_DEFAULT_REGION=auto\n"
            "AWS_ACCESS_KEY_ID=AK\n"
            "AWS_SECRET_ACCESS_KEY=SK\n"
            'QUOTE_TEST="hello world"\n'
            "export EXPORTED_VAR=ok\n"
            "# comment\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def test_env_parser_handles_quotes_and_export(self):
        env = mod.parse_env_file(str(self.env_file))
        self.assertEqual(env["QUOTE_TEST"], "hello world")
        self.assertEqual(env["EXPORTED_VAR"], "ok")
        self.assertNotIn("#", "".join(env.keys()))

    def test_disabled_without_bucket_is_noop(self):
        empty_env = self.tmp_path / "empty.env"
        empty_env.write_text("FOO=bar\n", encoding="utf-8")
        rc = mod.main(["--env-file", str(empty_env), "--upload", "/nonexistent", "db/pg.dump"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.httpd.requests, [])

    def test_missing_credentials_when_bucket_set_fails_clearly(self):
        bad_env = self.tmp_path / "bad.env"
        bad_env.write_text("NBAI_BACKUP_S3_BUCKET=b\n", encoding="utf-8")
        with patch.dict(os.environ, {}, clear=True):
            rc = mod.main(["--env-file", str(bad_env)])
        self.assertEqual(rc, 2)

    def test_upload_and_incremental_media_sync_never_deletes(self):
        dump = self.tmp_path / "pg.dump"
        dump.write_bytes(b"PGDUMP-V1")
        media = self.tmp_path / "media"
        (media / "pages").mkdir(parents=True)
        (media / "pages" / "a.png").write_bytes(b"IMG_A")
        (media / "pages" / "b.png").write_bytes(b"IMGB")

        # Pre-existing remote object not on local disk must never be deleted.
        self.httpd.objects["nbai-backups/media/old-deleted-locally.png"] = b"KEEP"

        argv = ["--env-file", str(self.env_file), "--upload", str(dump), "db/pg.dump", "--media-dir", str(media)]
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(mod.main(argv), 0)

        self.assertEqual(self.httpd.objects["nbai-backups/db/pg.dump"], b"PGDUMP-V1")
        self.assertEqual(self.httpd.objects["nbai-backups/media/pages/a.png"], b"IMG_A")
        self.assertEqual(self.httpd.objects["nbai-backups/media/old-deleted-locally.png"], b"KEEP")

        # Second run: unchanged media files skipped by size (only pg.dump re-PUT).
        with self.httpd.lock:
            before_puts = sum(1 for r in self.httpd.requests if r[0] == "PUT")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(mod.main(argv), 0)
        with self.httpd.lock:
            after_puts = sum(1 for r in self.httpd.requests if r[0] == "PUT")
        self.assertEqual(after_puts - before_puts, 1, "only changed pg.dump should be re-uploaded")

        # Change a file with a NEW size -> uploaded on third run.
        (media / "pages" / "a.png").write_bytes(b"IMG_A_CHANGED_LONGER")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(mod.main(argv), 0)
        self.assertEqual(self.httpd.objects["nbai-backups/media/pages/a.png"], b"IMG_A_CHANGED_LONGER")

    def test_pagination_lists_all_pages(self):
        for i in range(5):
            self.httpd.objects[f"nbai-backups/media/f{i}.png"] = b"x" * (i + 1)
        client = mod.S3Client("test-bucket", "auto", "AK", "SK", endpoint=self.endpoint)
        listed = client.list_objects("nbai-backups/media/")
        self.assertEqual(len(listed), 5)
        self.assertEqual(listed["nbai-backups/media/f4.png"], 5)

    def test_put_http_failure_returns_nonzero(self):
        dump = self.tmp_path / "pg.dump"
        dump.write_bytes(b"PGDUMP")
        self.httpd.fail_put = True
        with patch.dict(os.environ, {}, clear=True):
            rc = mod.main(["--env-file", str(self.env_file), "--upload", str(dump), "db/pg.dump"])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
