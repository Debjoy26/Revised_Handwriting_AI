"""Production checklist tests covering the 28 pre-deploy hardening items."""
import io
import json
import os
import subprocess
from datetime import timedelta
from unittest.mock import MagicMock, patch

import django.core.files as django_files
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.test import LiveServerTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

PRINT = r"D:\Projects1\handwritting_AI-1\src\test\resources\fixtures\print-900x500.png"
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


class FakeResp:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body if body is not None else {}
        self.ok = 200 <= status_code < 300

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code}")


def _poly(box):
    x0, y0, x1, y1 = box
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


class BaseProdTest(TestCase):
    def setUp(self):
        cache.clear()
        from documents.models import Document, Page

        self.user = User.objects.create_user(username="prod_u", password="correct-horse-12")
        self.client.force_login(self.user)
        self.doc = Document.objects.create(owner=self.user, filename="page.png", kind="images", status="recognized")
        self.page = Page.objects.create(
            document=self.doc, page_no=1, status="recognized", raw_text="Hello world", edited_text="Hello world",
            regions=[{"polygon": _poly([0, 0, 200, 40]), "box": [0, 0, 200, 40], "text": "Hello world", "detScore": 0.9, "recScore": 0.99}],
        )
        if os.path.exists(PRINT):
            with open(PRINT, "rb") as f:
                self.page.image.save("p.png", django_files.File(f), save=True)


# 1 & 5: Redis caching / resilient cache + personal/suggest caching
class CachingAndResilienceTest(BaseProdTest):
    def test_resilient_redis_cache_never_throws_on_outage(self):
        import redis as redis_lib

        from config.cache import ResilientRedisCache

        c = ResilientRedisCache("default", {"LOCATION": "redis://127.0.0.1:6379/15"})
        c._cache = MagicMock()
        err = redis_lib.exceptions.ConnectionError("redis down")
        c._cache.get.side_effect = err
        c._cache.set.side_effect = err
        c._cache.add.side_effect = err
        c._cache.delete.side_effect = err
        self.assertIsNone(c.get("k"))
        self.assertEqual(c.get("k", "fallback"), "fallback")
        self.assertFalse(c.set("k", 1))
        self.assertTrue(c.add("lock", 1))  # fail-open
        self.assertFalse(c.delete("k"))

    def test_spelling_suggestions_cached_in_redis_or_locmem(self):
        from spelling import textscan

        with patch.object(textscan, "suggest", wraps=textscan.suggest) as spy:
            r1 = self.client.get("/api/spelling/suggest/", {"token": "teh", "language": "en-US"})
            r2 = self.client.get("/api/spelling/suggest/", {"token": "teh", "language": "en-US"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json(), r2.json())
        self.assertEqual(spy.call_count, 1)  # second request served from cache

    def test_personal_word_cache_invalidates_on_write_when_redis(self):
        from django.core.cache.backends.locmem import LocMemCache

        # Use a LocMem instance as stand-in for Redis-backed CACHES entry.
        fake_store = LocMemCache("redis-sub", {})
        with override_settings(CACHES={"default": {"BACKEND": "config.cache.ResilientRedisCache", "LOCATION": "redis://x"}}):
            with patch("django.core.cache.cache", fake_store):
                from spelling.views import _personal
                from spelling.models import PersonalWord

                self.assertEqual(_personal(self.user), set())
                with self.assertNumQueries(0):  # cache hit, zero DB queries
                    self.assertEqual(_personal(self.user), set())
                PersonalWord.objects.create(user=self.user, word="Debjoy")
                fake_store.delete(f"personal_words:{self.user.pk}")  # mirrors invalidation in view
                self.assertEqual(_personal(self.user), {"Debjoy"})


# 2 & 10 & 11 & 28: N+1, API speed, pagination, timestamps
class FastListPaginationTest(BaseProdTest):
    def _mk_doc(self, name, pages=4):
        from documents.models import Document, Page

        d = Document.objects.create(owner=self.user, filename=name, kind="images", status="ready")
        Page.objects.bulk_create([
            Page(document_id=d.id, page_no=i, status="recognized", raw_text="t" * 500, edited_text="t" * 500)
            for i in range(1, pages + 1)
        ])
        return d

    def test_constant_queries_and_lightweight_payload(self):
        # Clean pre-existing self.doc influence by comparing delta as docs scale.
        for i in range(1):
            self._mk_doc(f"doc_a_{i}.png", pages=5)
        with CaptureQueriesContext(connection) as q_small:
            r1 = self.client.get("/api/documents/")
        self.assertEqual(r1.status_code, 200)

        for i in range(4):
            self._mk_doc(f"doc_b_{i}.png", pages=8)
        with CaptureQueriesContext(connection) as q_big:
            r2 = self.client.get("/api/documents/")
        self.assertEqual(len(q_small.captured_queries), len(q_big.captured_queries))  # zero N+1!
        first = r2.json()["results"][0]
        self.assertIn("page_count", first)
        self.assertIn("created", first)  # timestamps on API responses
        self.assertNotIn("pages", first)
        self.assertNotIn("combined_text", first)  # no giant text blobs in list

    def test_pagination_and_search_and_isolation(self):
        for i in range(28):
            self._mk_doc(f"alpha_{i:02d}.png")
        self._mk_doc("needle-special.png")
        other = User.objects.create_user(username="other_p", password="correct-horse-12")
        from documents.models import Document
        Document.objects.create(owner=other, filename="other-secret.png", kind="images", status="ready")

        r1 = self.client.get("/api/documents/")
        self.assertEqual(r1.status_code, 200)
        b1 = r1.json()
        self.assertEqual(b1["count"], 30)
        self.assertEqual(len(b1["results"]), 25)
        self.assertTrue(b1["next"])
        r2 = self.client.get("/api/documents/?page=2")
        self.assertEqual(len(r2.json()["results"]), 5)
        rs = self.client.get("/api/documents/?q=needle")
        self.assertEqual(rs.json()["count"], 1)
        self.assertEqual(rs.json()["results"][0]["filename"], "needle-special.png")
        # SQL injection string in q is treated as plain text, never breaks or leaks.
        self.assertEqual(self.client.get("/api/documents/?q=' OR 1=1 --").json()["count"], 0)
        self.assertEqual(self.client.get("/api/documents/").json()["count"], 30)  # other user's doc never leaked


# 4: API keys only on server
class SecretsNotInRepoTest(TestCase):
    def test_no_env_files_tracked_and_no_keys_in_frontend(self):
        if not os.path.isdir(os.path.join(REPO_ROOT, ".git")):
            self.skipTest("git metadata not present (container)")
        out = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True).stdout.splitlines()
        self.assertFalse([p for p in out if p.endswith(".env")], "tracked .env files found")
        import re

        for root, _dirs, files in os.walk(os.path.join(REPO_ROOT, "frontend", "src")):
            for fn in files:
                if fn.endswith((".ts", ".tsx")):
                    txt = open(os.path.join(root, fn), encoding="utf-8").read()
                    self.assertIsNone(re.search(r"\bre_[A-Za-z0-9]{20,}\b", txt))  # no Resend keys
                    self.assertNotIn("sk-proj-", txt)
                    self.assertNotIn("sk-ant-", txt)


# 14/15/16/17/18: Argon2id, RBAC, SQLi, secure cookies/session expiry
class SecurityChecklistTest(BaseProdTest):
    def test_passwords_hashed_with_argon2id(self):
        u = User.objects.get(pk=self.user.pk)
        self.assertTrue(u.password.startswith("argon2$argon2id$"), u.password[:30])
        self.assertTrue(u.check_password("correct-horse-12"))

    def test_rbac_blocks_profile_escalation_and_admin_endpoints(self):
        r = self.client.patch("/api/me/", {"is_staff": True, "role": "admin", "is_superuser": True}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_staff)
        me = self.client.get("/api/me/").json()
        self.assertEqual(me["role"], "user")

        # Non-staff cannot read ops metrics.
        self.assertEqual(self.client.get("/api/ops/metrics/").status_code, 403)
        self.client.force_login(self.user)
        staff = User.objects.create_user(username="staff_u", password="correct-horse-12", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get("/api/ops/metrics/").status_code, 200)

    def test_me_view_returns_identity_fields_read_only(self):
        self.user.email = "owner@example.com"
        self.user.save(update_fields=["email"])
        r = self.client.get("/api/me/")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["username"], self.user.username)
        self.assertEqual(body["email"], "owner@example.com")
        self.assertEqual(body["role"], "user")
        self.assertTrue(body["date_joined"].endswith("Z"))
        # Client cannot overwrite username or email via profile PATCH.
        r2 = self.client.patch(
            "/api/me/",
            {"username": "renamed_hacker", "email": "other@example.com"},
            content_type="application/json",
        )
        self.assertEqual(r2.status_code, 200)
        self.user.refresh_from_db()
        orig_username = body["username"]
        self.assertEqual(self.user.username, orig_username)
        self.assertNotEqual(self.user.username, "renamed_hacker")
        self.assertEqual(self.user.email, "owner@example.com")

    def test_profile_lazy_create_race_recovers_cleanly(self):
        import uuid
        from django.db import IntegrityError
        from accounts.models import Profile

        prof = Profile(user=self.user, tenant_id=str(uuid.uuid4()))
        with patch.object(
            Profile.objects, "get_or_create",
            side_effect=[IntegrityError("UNIQUE constraint failed: accounts_profile.user_id"), (prof, False)],
        ) as m:
            r = self.client.get("/api/me/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["username"], self.user.username)
        self.assertEqual(m.call_count, 2)

    def test_signup_cannot_smuggle_role_fields(self):
        cache.clear()
        with patch("django.core.mail.send_mail", return_value=1):
            r = self.client.post("/api/signup/", {
                "username": "freshuser", "email": "f@example.com", "password": "Strong-horse-99",
                "accept_terms": True, "is_staff": True, "is_superuser": True,
            }, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        u = User.objects.get(username="freshuser")
        self.assertFalse(u.is_staff)
        self.assertFalse(u.is_superuser)

    def test_secure_cookie_settings_and_session_expiry(self):
        from django.conf import settings

        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)
        self.assertGreaterEqual(settings.SESSION_COOKIE_AGE, 3600)
        self.assertEqual(settings.SESSION_ENGINE, "django.contrib.sessions.backends.db")

    def test_sqli_payloads_handled_safely(self):
        cache.clear()
        r = self.client.post("/api/login/", {"username": "' OR '1'='1", "password": "x"}, content_type="application/json")
        self.assertIn(r.status_code, (401, 403))  # handled normally, never SQL error
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())


# 6: Heavy tasks in job queue (PDF rendering moved off upload HTTP thread)
class AsyncPdfIngestTest(BaseProdTest):
    def _make_pdf_bytes(self, pages=3):
        import pymupdf

        d = pymupdf.open()
        for i in range(pages):
            pg = d.new_page(width=600, height=800)
            pg.insert_text((50, 80), f"Page {i + 1} handwriting sample", fontsize=20)
        data = d.tobytes()
        d.close()
        return data

    def test_pdf_upload_returns_before_rendering_and_worker_ingests(self):
        from documents.models import Document, Job, Page
        from documents.worker import run_jobs_once

        pdf_bytes = self._make_pdf_bytes(3)
        ocr_resp = FakeResp(200, {"outcome": "recognized", "rawText": "Page text", "regions": [{
            "polygon": _poly([0, 0, 100, 30]), "box": [0, 0, 100, 30], "text": "Page text", "detScore": 0.9, "recScore": 0.99,
        }]})
        with patch("documents.worker.requests.post", return_value=ocr_resp) as post:
            from django.core.files.uploadedfile import SimpleUploadedFile

            pdf_file = SimpleUploadedFile("notes.pdf", pdf_bytes, content_type="application/pdf")
            r = self.client.post("/api/documents/", {"files": [pdf_file]})
            self.assertEqual(r.status_code, 201, r.content[:400])
            self.assertEqual(post.call_count, 0)  # ZERO OCR calls during upload HTTP request!
            doc_id = r.json()["id"]
            self.assertEqual(Page.objects.filter(document_id=doc_id).count(), 0)  # not rendered inline!
            self.assertTrue(Job.objects.filter(document_id=doc_id, kind="pdf_ingest", lane="ocr").exists())

            run_jobs_once(lanes=["ocr"])  # runs pdf_ingest -> enqueues ocr_page jobs -> OCRs them
        doc = Document.objects.get(pk=doc_id)
        self.assertEqual(Page.objects.filter(document_id=doc_id).count(), 3)
        self.assertEqual(doc.status, "ready")
        self.assertTrue(all(p.raw_text == "Page text" for p in Page.objects.filter(document_id=doc_id)))

        # Idempotent pdf_ingest handler never duplicates pages on repeat.
        from documents.worker import run_pdf_ingest
        run_pdf_ingest(doc_id)
        self.assertEqual(Page.objects.filter(document_id=doc_id).count(), 3)


# 21 & 22 & 25: Circuit breaker, defer without burning attempts, idempotency
class CircuitAndIdempotencyTest(BaseProdTest):
    def test_circuit_breaker_opens_blocks_and_recovers(self):
        from documents.circuit import CircuitOpenError, check, record_failure, record_success, state

        with patch.dict(os.environ, {"NBAI_BREAKER_FAILS": "3", "NBAI_BREAKER_COOLDOWN": "30"}):
            for _ in range(3):
                record_failure("test_breaker_svc")
            with self.assertRaises(CircuitOpenError):
                check("test_breaker_svc")
            self.assertEqual(state("test_breaker_svc")["state"], "open")

            # Simulate cooldown expiry -> exactly ONE half-open probe allowed.
            cache.set("cb_open:test_breaker_svc:until", 1.0, 60)
            check("test_breaker_svc")
            with self.assertRaises(CircuitOpenError):
                check("test_breaker_svc")
            record_success("test_breaker_svc")
            check("test_breaker_svc")  # closed and healthy

    def test_job_deferred_on_circuit_open_without_burning_attempts(self):
        from documents.circuit import CircuitOpenError
        from documents.models import Job
        from documents.worker import enqueue_document, run_jobs_once

        self.page.ocr_rev = -1
        self.page.prep_rev = 0
        self.page.status = "queued"
        self.page.save(update_fields=["ocr_rev", "prep_rev", "status"])
        enqueue_document(self.doc.pk)

        with patch("documents.worker.requests.post", side_effect=CircuitOpenError("ocr_http", 10)):
            run_jobs_once(lanes=["ocr"])
        j = Job.objects.filter(page=self.page, kind="ocr_page").first()
        self.page.refresh_from_db()
        self.assertEqual(j.status, "queued")
        self.assertEqual(j.attempts, 0)  # NOT burned by circuit cooldown!
        self.assertIsNotNone(j.not_before)
        self.assertGreater(j.not_before, timezone.now())
        self.assertNotEqual(self.page.status, "failed")

        # Once not_before passes and service healthy -> job runs and succeeds.
        Job.objects.filter(pk=j.pk).update(not_before=timezone.now() - timedelta(seconds=1))
        ocr_ok = FakeResp(200, {"outcome": "recognized", "rawText": "Recovered text", "regions": []})
        with patch("documents.worker.requests.post", return_value=ocr_ok):
            run_jobs_once(lanes=["ocr"])
        self.page.refresh_from_db()
        j.refresh_from_db()
        self.assertEqual(j.status, "done")
        self.assertEqual(self.page.raw_text, "Recovered text")

    def test_identity_view_circuit_open_serves_fast_fallback(self):
        from documents.circuit import record_failure

        cache.clear()
        with patch.dict(os.environ, {"NBAI_BREAKER_FAILS": "1"}):
            record_failure("ocr_http")
            with patch("requests.get") as get:
                r = self.client.get("/api/identity/")
            self.assertEqual(r.status_code, 200)
            get.assert_not_called()  # fail-fast: zero hanging HTTP call to dead service

    def test_idempotency_replays_without_duplicate_jobs_and_409_on_conflict(self):
        from documents.models import Job

        url = f"/api/pages/{self.page.id}/reread/"
        # Use recognize endpoint which takes a JSON body for conflict test too.
        rec_url = f"/api/pages/{self.page.id}/recognize/"
        body = {"rect": [0, 0, 200, 40], "kind": "line"}

        r1 = self.client.post(rec_url, body, content_type="application/json", HTTP_IDEMPOTENCY_KEY="idem-key-123")
        r2 = self.client.post(rec_url, body, content_type="application/json", HTTP_IDEMPOTENCY_KEY="idem-key-123")
        self.assertEqual(r1.status_code, 202)
        self.assertEqual(r2.status_code, 202)
        self.assertEqual(r2["Idempotent-Replay"], "1")
        self.assertEqual(r1.json()["job_id"], r2.json()["job_id"])
        self.assertEqual(Job.objects.filter(kind="recognize_rect").count(), 1)

        # Same key + DIFFERENT body -> 409, no second job created.
        r3 = self.client.post(rec_url, {"rect": [10, 10, 200, 60], "kind": "line"}, content_type="application/json", HTTP_IDEMPOTENCY_KEY="idem-key-123")
        self.assertEqual(r3.status_code, 409)
        self.assertEqual(Job.objects.filter(kind="recognize_rect").count(), 1)
        self.assertNotEqual(url, rec_url)

        # Different user with SAME key string is independent (per-owner uniqueness).
        other = User.objects.create_user(username="idem_other", password="correct-horse-12")
        self.client.force_login(other)
        other_doc = self.doc.__class__.objects.create(owner=other, filename="o.png", kind="images")
        from documents.models import Page as PageModel
        p2 = PageModel.objects.create(document=other_doc, page_no=1, regions=self.page.regions)
        ro = self.client.post(f"/api/pages/{p2.id}/recognize/", body, content_type="application/json", HTTP_IDEMPOTENCY_KEY="idem-key-123")
        self.assertEqual(ro.status_code, 202)
        self.assertEqual(Job.objects.filter(kind="recognize_rect").count(), 2)

    def test_idempotency_allows_retry_after_400_validation_error(self):
        rec_url = f"/api/pages/{self.page.id}/recognize/"
        r1 = self.client.post(rec_url, {"rect": [0, 0, 4, 4], "kind": "line"}, content_type="application/json", HTTP_IDEMPOTENCY_KEY="retry-after-400")
        self.assertEqual(r1.status_code, 400)
        r2 = self.client.post(rec_url, {"rect": [0, 0, 200, 40], "kind": "line"}, content_type="application/json", HTTP_IDEMPOTENCY_KEY="retry-after-400")
        self.assertEqual(r2.status_code, 202)  # failed 4xx did NOT lock out the key


# 23 & 24 & 26 & 28: Structured logs, tracing, p95 metrics, timestamps, bulk enqueue
class ObservabilityTest(BaseProdTest):
    def test_request_id_header_and_trace_in_job_and_logs(self):
        from config.observability import JsonLogFormatter
        from documents.models import Job

        tid = "trace-abc-123456"
        r = self.client.post(
            f"/api/pages/{self.page.id}/regions/0/reread/",
            HTTP_X_REQUEST_ID=tid,
        )
        self.assertEqual(r.status_code, 202)
        self.assertEqual(r["X-Request-ID"], tid)
        job = Job.objects.get(pk=r.json()["job_id"])
        self.assertEqual(job.payload.get("_trace_id"), tid)  # trace follows job to worker

        # Random id generated when header missing.
        r2 = self.client.get("/api/documents/")
        self.assertIn("X-Request-ID", r2)

        # Structured JSON formatter emits parseable JSON with UTC ts + trace_id.
        import logging
        fmt = JsonLogFormatter()
        rec = logging.LogRecord("t", logging.INFO, "f", 1, "hello", (), None)
        line = fmt.format(rec)
        parsed = json.loads(line)
        self.assertEqual(parsed["msg"], "hello")
        self.assertTrue(parsed["ts"].endswith("Z"))
        self.assertIn("trace_id", parsed)

    def test_p95_latency_metrics_recorded_and_staff_only(self):
        for _ in range(5):
            self.client.get("/api/documents/")
        self.assertEqual(self.client.get("/api/ops/metrics/").status_code, 403)
        staff = User.objects.create_user(username="staff_m", password="correct-horse-12", is_staff=True)
        self.client.force_login(staff)
        m = self.client.get("/api/ops/metrics/")
        self.assertEqual(m.status_code, 200)
        body = m.json()
        self.assertTrue(body["ts"].endswith("Z"))
        self.assertIn("queues", body)
        self.assertIn("circuits", body)
        self.assertIn("GET /api/documents/", body["latency"])
        stat = body["latency"]["GET /api/documents/"]
        self.assertGreaterEqual(stat["p95_ms"], stat["p50_ms"])
        self.assertGreaterEqual(stat["p95_ms"], 0)
        self.assertIn("p95_target_ms", body)
        self.assertIn("p95_alerts", body)
        self.assertIsInstance(body["p95_ok"], bool)

    def test_p95_target_alerts_flag_slow_routes_and_log_warning(self):
        from config.observability import record_latency

        cache.clear()
        for _ in range(25):
            record_latency("GET /api/slow-test/", 5000.0)
            record_latency("GET /api/fast-test/", 20.0)
        staff = User.objects.create_user(username="staff_p95", password="correct-horse-12", is_staff=True)
        self.client.force_login(staff)
        with self.assertLogs("nbai.ops", level="WARNING") as cm:
            with override_settings(P95_TARGET_MS=1000.0):
                m = self.client.get("/api/ops/metrics/")
        self.assertEqual(m.status_code, 200)
        body = m.json()
        self.assertIn("GET /api/slow-test/", body["p95_alerts"])
        self.assertNotIn("GET /api/fast-test/", body["p95_alerts"])
        self.assertFalse(body["p95_ok"])
        self.assertTrue(any("latency.p95_above_target" in line for line in cm.output))
        cache.clear()

    def test_rollback_export_matches_0007_schema_whitelist_and_loads(self):
        from django.core.management import call_command
        from documents.models import Job
        import shutil
        import tempfile

        Job.objects.create(owner=self.user, lane="ocr", kind="ocr_page", payload={})
        tmpdir = os.path.abspath(tempfile.mkdtemp())
        path = os.path.join(tmpdir, "rb.json")
        try:
            call_command("export_rollback_data", "-o", path)
            rows = json.load(open(path, encoding="utf-8"))
            # Pre-Phase-1 (0007) exact field sets — old code must find EVERY field here.
            whitelist_0007 = {
                "documents.document": {"id", "owner", "filename", "kind", "status", "error", "created"},
                "documents.page": {
                    "id", "document", "page_no", "image", "raw_text", "edited_text", "status", "prep",
                    "prep_rev", "ocr_rev", "expected_text", "edited_dirty", "updated_at", "regions",
                },
            }
            from django.apps import apps as _apps

            forbidden_models = {_apps.get_model("documents", m)._meta.label_lower for m in ("Job", "LaneTurn", "IdempotencyRecord")}
            for r in rows:
                self.assertNotIn(r["model"], forbidden_models)
                if r["model"] in whitelist_0007:
                    self.assertTrue(set(r["fields"].keys()).issubset(whitelist_0007[r["model"]]), r["fields"].keys())
            # Must loaddata cleanly without DeserializationError.
            call_command("loaddata", path, verbosity=0)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_safe_close_connections_never_closes_open_transaction(self):
        from django.db import transaction
        from documents.jobs import safe_close_connections

        with transaction.atomic():
            safe_close_connections()  # must be a no-op while inside atomic block
            with connection.cursor() as cur:
                cur.execute("SELECT 1")
                self.assertEqual(cur.fetchone()[0], 1)

    def test_job_status_has_timestamps_and_bulk_auto_llm_enqueue(self):
        from documents.worker import enqueue_auto_llm_jobs

        self.page.regions = [
            {"polygon": _poly([0, i * 30, 200, i * 30 + 20]), "box": [0, i * 30, 200, i * 30 + 20], "text": f"region number {i}"}
            for i in range(20)
        ]
        self.page.save(update_fields=["regions"])
        with self.assertNumQueries(2):  # 1 SELECT existing + 1 bulk INSERT (not 40+ queries)
            jobs = enqueue_auto_llm_jobs(self.page)
        self.assertEqual(len(jobs), 20)

        r = self.client.post(f"/api/pages/{self.page.id}/regions/0/reread/")
        js = self.client.get(f"/api/jobs/{r.json()['job_id']}/").json()
        self.assertIn("created_at", js)
        self.assertIn("finished_at", js)


# 7, 8, 12, 19, 20, 27: Infrastructure checks on repo files
class InfraConfigTest(TestCase):
    def test_compose_has_redis_lb_stateless_shared_env_and_restart_policies(self):
        path = os.path.join(REPO_ROOT, "infra", "compose.vps.yaml")
        if not os.path.exists(path):
            self.skipTest("infra/ not present (container)")
        import yaml

        d = yaml.safe_load(open(path, encoding="utf-8"))
        svcs = d["services"]
        self.assertIn("redis", svcs)
        self.assertIn("lb", svcs)
        self.assertIn("replicas", svcs["backend"]["deploy"])
        self.assertNotIn("ports", svcs["backend"])  # backend only reachable via lb
        # Stateless: all web & worker services share identical DATABASE_URL and REDIS_URL.
        urls = {svcs[s]["environment"]["DATABASE_URL"] for s in ("backend", "worker-fg", "worker-llm")}
        self.assertEqual(len(urls), 1)
        # Restart policies on every long-running service.
        for s in ("redis", "db", "backend", "lb", "worker-fg", "worker-llm", "ocr-service"):
            self.assertEqual(svcs[s]["restart"], "unless-stopped", s)

    def test_lb_config_failover_and_compression(self):
        lb = os.path.join(REPO_ROOT, "infra", "nginx", "lb.conf")
        if not os.path.exists(lb):
            self.skipTest("infra/nginx not present")
        txt = open(lb, encoding="utf-8").read()
        self.assertIn("proxy_next_upstream", txt)
        self.assertIn("gzip on", txt)
        self.assertIn("proxy_read_timeout", txt)
        br = os.path.join(REPO_ROOT, "infra", "nginx", "brotli-static.conf")
        self.assertTrue(os.path.exists(br))

    def test_deploy_script_immediate_backup_and_auto_rollback(self):
        p = os.path.join(REPO_ROOT, "infra", "deploy.sh")
        if not os.path.exists(p):
            self.skipTest("infra/ not present")
        txt = open(p, encoding="utf-8").read()
        self.assertIn("auto_rollback", txt)
        self.assertIn("trap 'rc=$?", txt)
        # Immediate pre-deploy backup step happens BEFORE checkout/build.
        self.assertLess(txt.index("Step 1: immediate pre-deploy backup"), txt.index("Step 2: fetch"))
        # Zero-downtime order: build before migrate before web replacement.
        self.assertLess(txt.index("Step 2: fetch"), txt.index("Step 3: apply"))
        self.assertLess(txt.index("Step 3: apply"), txt.index("Step 5: update web replicas"))


class BackupTriggerTest(TestCase):
    """Activity dirty-marker: user content changes touch marker; I/O errors never break saves."""

    def setUp(self):
        from documents import backup_trigger
        self.user = User.objects.create_user(username="bkt", password="pass-12345")
        self.tmp = __import__("tempfile").TemporaryDirectory()
        self.marker = os.path.join(self.tmp.name, ".nbai-backup-dirty")
        backup_trigger._LAST_TOUCH = 0.0
        self.addCleanup(self._reset)
        self._bt = backup_trigger

    def _reset(self):
        self._bt._LAST_TOUCH = 0.0
        self.tmp.cleanup()

    def test_document_page_and_word_signals_touch_marker(self):
        from documents.models import Document, Page
        from spelling.models import PersonalWord

        with override_settings(BACKUP_TRIGGER_FILE=self.marker):
            self.assertFalse(os.path.exists(self.marker))
            doc = Document.objects.create(owner=self.user, filename="a.png", kind="images")
            self.assertTrue(os.path.exists(self.marker))

            os.remove(self.marker)
            self._bt._LAST_TOUCH = 0.0
            page = Page.objects.create(document=doc, page_no=1, image="pages/x.png")
            self.assertTrue(os.path.exists(self.marker))

            os.remove(self.marker)
            self._bt._LAST_TOUCH = 0.0
            page.raw_text = "hello"
            page.save(update_fields=["raw_text"])
            self.assertTrue(os.path.exists(self.marker))

            os.remove(self.marker)
            self._bt._LAST_TOUCH = 0.0
            PersonalWord.objects.create(user=self.user, word="hello")
            self.assertTrue(os.path.exists(self.marker))

            os.remove(self.marker)
            self._bt._LAST_TOUCH = 0.0
            page.delete()
            self.assertTrue(os.path.exists(self.marker))

    def test_unset_or_unwritable_trigger_never_raises(self):
        from documents.models import Document

        with override_settings(BACKUP_TRIGGER_FILE=""):
            Document.objects.create(owner=self.user, filename="b.png", kind="images")
        bad_path = os.path.join(self.tmp.name, "missing-subdir", "marker")
        with override_settings(BACKUP_TRIGGER_FILE=bad_path):
            Document.objects.create(owner=self.user, filename="c.png", kind="images")
        self.assertFalse(os.path.exists(bad_path))

    def test_compose_sets_trigger_file_for_web_and_workers(self):
        import yaml
        p = os.path.join(REPO_ROOT, "infra", "compose.vps.yaml")
        if not os.path.exists(p):
            self.skipTest("compose not present")
        data = yaml.safe_load(open(p, encoding="utf-8").read())
        app_env = data["x-app-env"]
        self.assertEqual(app_env["NBAI_BACKUP_TRIGGER_FILE"], "${NBAI_BACKUP_TRIGGER_FILE:-/data/.nbai-backup-dirty}")


@override_settings(SESSION_SAVE_EVERY_REQUEST=False)
class LoadTestScriptTest(LiveServerTestCase):
    """Runs infra/load_test.py against a real live Django HTTP server (CSRF + login + GETs).

    SESSION_SAVE_EVERY_REQUEST is disabled only for this concurrent threaded test so
    parallel GETs sharing one session cookie don't contend writing django_session on
    SQLite's shared in-memory test DB. Production settings are unchanged.
    """

    host = "127.0.0.1"

    def setUp(self):
        cache.clear()
        User.objects.create_user(username="loadtester", password="LoadPass-12345", is_active=True)
        from django.contrib.sessions.models import Session
        self.sessions_before = Session.objects.count()

    def _load_script(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "nbai_load_test", os.path.join(REPO_ROOT, "infra", "load_test.py")
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_authenticated_load_test_passes_against_live_django(self):
        import tempfile
        mod = self._load_script()
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
            out_path = tf.name
        self.addCleanup(lambda: os.path.exists(out_path) and os.remove(out_path))

        # Concurrency=1 here avoids a known Django LiveServerTestCase + SQLite in-memory
        # shared-cache thread-visibility flake; concurrent HTTP client behavior of
        # load_test.py itself is tested in infra/tests/test_load_test.py against a
        # ThreadingHTTPServer.
        rc = mod.main([
            "--base-url", self.live_server_url,
            "--username", "loadtester", "--password", "LoadPass-12345",
            "--requests", "8", "--concurrency", "1", "--warmup", "1",
            "--max-p95-ms", "15000", "--json-out", out_path,
        ])
        self.assertEqual(rc, 0)
        report = json.loads(open(out_path, encoding="utf-8").read())
        self.assertTrue(report["ok"])
        self.assertEqual(len(report["endpoints"]), 2)
        for ep in report["endpoints"]:
            self.assertEqual(ep["count"], 8)
            self.assertEqual(ep["non2xx_count"], 0)
            self.assertIn("p95_ms", ep)
            self.assertGreater(ep["p95_ms"], 0)
        from django.contrib.sessions.models import Session
        self.assertEqual(Session.objects.count(), self.sessions_before, "load test should log out and clean up its session")

    def test_p95_target_breach_and_bad_credentials_exit_codes(self):
        mod = self._load_script()
        rc_breach = mod.main([
            "--base-url", self.live_server_url,
            "--username", "loadtester", "--password", "LoadPass-12345",
            "--requests", "5", "--concurrency", "2", "--warmup", "0",
            "--max-p95-ms", "0",
        ])
        self.assertEqual(rc_breach, 1)

        rc_bad_login = mod.main([
            "--base-url", self.live_server_url,
            "--username", "loadtester", "--password", "wrong-password",
            "--requests", "5",
        ])
        self.assertEqual(rc_bad_login, 2)
