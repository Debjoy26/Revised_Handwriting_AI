"""Documents tests. OCR HTTP is mocked; no ocr-service needed.

Covers: per-file skip, prep validation + turn-clears-crop + 409 flow,
Restore Raw, re-extract, export labels/no-BOM/formula guard, move/delete,
recognize proxies, identity proxy, upload throttle, per-user OCR quota.
"""
import io
import time
from unittest.mock import patch

import django.core.files as django_files
from django.contrib.auth.models import User
from django.test import TestCase, override_settings

PRINT = r"D:\Projects1\handwritting_AI-1\src\test\resources\fixtures\print-900x500.png"


class FakeResp:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body if body is not None else {}
        self.ok = 200 <= status_code < 300

    def json(self):
        return self._body

    @property
    def content(self):
        return b"{}"

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code}")


OCR_OK = {
    "outcome": "recognized",
    "rawText": "Hello world 123",
    "regions": [{
        "polygon": [[0, 0], [10, 0], [10, 10], [0, 10]],
        "box": [0, 0, 10, 10], "text": "Hello world 123",
        "detScore": 0.9, "recScore": 0.99,
    }],
}


def mock_ocr_ok(*a, **k):
    return FakeResp(200, OCR_OK)


def mock_reread_ok(*a, **k):
    return FakeResp(200, {"text": "Hello world 123?", "source": "llm"})


class RegionRereadTest(TestCase):
    """End-to-end PageRegionReread: real image, real render/crop, mocked HTTP."""

    def setUp(self):
        from documents.models import Document, Page

        self.user = User.objects.create_user(username="rr", password="correct-horse-12")
        self.client.force_login(self.user)
        with open(PRINT, "rb") as f:
            doc = Document.objects.create(owner=self.user, filename="p.png", kind="image")
            page = Page.objects.create(
                document=doc, page_no=1, status="recognized",
                regions=[{
                    "polygon": [[0, 0], [900, 0], [900, 500], [0, 500]],
                    "box": [0, 0, 900, 500], "text": "Hello world 123",
                    "detScore": 0.9, "recScore": 0.99,
                }],
            )
            page.image.save("page.png", django_files.File(f), save=True)
        self.page = page

    def _submit_and_run(self, url, http_response=None, side_effect=None):
        from documents.worker import run_jobs_once

        r = self.client.post(url)
        self.assertEqual(r.status_code, 202, r.content[:400])
        job_id = r.json()["job_id"]
        with patch("documents.worker.requests.post", return_value=http_response, side_effect=side_effect) as post:
            run_jobs_once()
        jr = self.client.get(f"/api/jobs/{job_id}/")
        self.assertEqual(jr.status_code, 200)
        return jr.json(), post

    def test_reread_stores_opinion_async_job(self):
        body, _ = self._submit_and_run(f"/api/pages/{self.page.id}/regions/0/reread/", http_response=FakeResp(200, {"text": "Hello world 123?", "source": "llm"}))
        self.assertEqual(body["status"], "done", body)
        self.assertEqual(body["result"]["region"]["llmText"], "Hello world 123?")
        self.assertEqual(body["position"], 0)
        self.page.refresh_from_db()
        self.assertEqual(self.page.regions[0]["llmText"], "Hello world 123?")
        self.assertEqual(self.page.regions[0]["text"], "Hello world 123")  # raw region text unchanged

    def test_reread_web_post_does_no_model_work_inline(self):
        with patch("documents.worker.requests.post") as post:
            r = self.client.post(f"/api/pages/{self.page.id}/regions/0/reread/")
        self.assertEqual(r.status_code, 202)
        post.assert_not_called()  # HTTP request returns instantly; worker does compute

    def test_reread_all_single_request_and_batch_poll_isolated(self):
        from documents.models import Job
        from documents.worker import run_jobs_once

        self.page.regions = [
            {"polygon": [[0, 0], [50, 0], [50, 20], [0, 20]], "text": "first line", "box": [0, 0, 50, 20]},
            {"polygon": [[0, 30], [50, 30], [50, 50], [0, 50]], "text": "ok", "box": [0, 30, 50, 50]},  # <3 skipped
            {"polygon": [[0, 60], [50, 60], [50, 80], [0, 80]], "text": "third line", "box": [0, 60, 50, 80]},
        ]
        self.page.save(update_fields=["regions"])
        with patch("documents.worker.requests.post") as post:
            r = self.client.post(f"/api/pages/{self.page.id}/reread-all/")
            self.assertEqual(r.status_code, 202, r.content[:400])
            post.assert_not_called()
        body = r.json()
        self.assertEqual(body["count"], 2)  # 2 meaningful regions, 1 HTTP call (1 quota unit)
        ids = [j["job_id"] for j in body["jobs"]]

        # Batch status: returns caller's jobs only (foreign job id excluded).
        other = User.objects.create_user(username="other_bs", password="correct-horse-12")
        from documents.jobs import enqueue_job
        foreign, _ = enqueue_job(kind="region_reread", lane="llm", owner=other, page=self.page, dedupe=False)
        bs = self.client.post(
            "/api/jobs/status/", {"job_ids": ids + [str(foreign.id)]}, content_type="application/json"
        )
        self.assertEqual(bs.status_code, 200)
        returned_ids = {j["id"] for j in bs.json()["jobs"]}
        self.assertEqual(returned_ids, set(ids))

        with patch("documents.worker.requests.post", return_value=FakeResp(200, {"text": "re-read", "source": "llm"})):
            run_jobs_once(lanes=["llm"])
        bs2 = self.client.post("/api/jobs/status/", {"job_ids": ids}, content_type="application/json").json()
        self.assertTrue(all(j["status"] == "done" for j in bs2["jobs"]))
        # Region 1 ("ok", unrequested) untouched.
        self.page.refresh_from_db()
        self.assertNotIn("llmText", self.page.regions[1])
        self.assertEqual(self.page.regions[0]["llmText"], "re-read")
        # Logged in as `other`, batch status only returns their own job, never ours.
        self.client.force_login(other)
        other_bs = self.client.post(
            "/api/jobs/status/", {"job_ids": ids + [str(foreign.id)]}, content_type="application/json"
        ).json()
        self.assertEqual({j["id"] for j in other_bs["jobs"]}, {str(foreign.id)})

    def test_reread_with_no_regions_404(self):
        self.page.regions = []
        self.page.save(update_fields=["regions"])
        r = self.client.post(f"/api/pages/{self.page.id}/regions/0/reread/")
        self.assertEqual(r.status_code, 404)

    def test_reread_only_changes_requested_region(self):
        self.page.regions = [
            {"polygon": [[0, 0], [50, 0], [50, 20], [0, 20]], "text": "the first line"},
            {"polygon": [[0, 30], [50, 30], [50, 50], [0, 50]], "text": "the second line"},
            {"polygon": [[0, 60], [50, 60], [50, 80], [0, 80]], "text": "the third line", "llmText": "keep me"},
        ]
        self.page.save(update_fields=["regions"])
        body, post = self._submit_and_run(
            f"/api/pages/{self.page.id}/regions/1/reread/",
            http_response=FakeResp(200, {"text": "the SECOND line", "source": "llm"}),
        )
        self.assertEqual(body["status"], "done")
        _, kw = post.call_args
        self.assertEqual(kw["data"]["before"], "the first line")
        self.assertEqual(kw["data"]["after"], "the third line")
        self.page.refresh_from_db()
        regs = self.page.regions
        self.assertNotIn("llmText", regs[0])  # untouched region 0 got no opinion
        self.assertEqual(regs[1]["llmText"], "the SECOND line")
        self.assertEqual(regs[2]["llmText"], "keep me")

    def test_store_region_llm_never_clobbers_other_regions(self):
        from documents.worker import store_region_llm

        self.page.regions = [
            {"polygon": [[0, 0], [10, 0], [10, 10], [0, 10]], "text": "a", "llmText": "manual opinion"},
            {"polygon": [[0, 20], [10, 20], [10, 30], [0, 30]], "text": "b"},
        ]
        self.page.save(update_fields=["regions"])
        # Background pass (only_if_missing=True) must NOT overwrite manual opinion.
        store_region_llm(self.page.id, 0, "bg opinion", "llm", only_if_missing=True)
        self.page.refresh_from_db()
        self.assertEqual(self.page.regions[0]["llmText"], "manual opinion")
        # Background fills missing region 1 without touching region 0.
        store_region_llm(self.page.id, 1, "bg region one", "llm", only_if_missing=True)
        self.page.refresh_from_db()
        self.assertEqual(self.page.regions[0]["llmText"], "manual opinion")
        self.assertEqual(self.page.regions[1]["llmText"], "bg region one")
        # Simulate another writer updating region 0 after we read the page (manual overwrite).
        store_region_llm(self.page.id, 0, "opinion zero", "llm")
        out = store_region_llm(self.page.id, 1, "opinion one", "llm")
        self.assertEqual(out["llmText"], "opinion one")
        self.page.refresh_from_db()
        self.assertEqual(self.page.regions[0]["llmText"], "opinion zero")
        self.assertEqual(self.page.regions[0]["text"], "a")
        self.assertEqual(self.page.regions[1]["llmText"], "opinion one")
        self.assertIsNone(store_region_llm(self.page.id, 5, "x", "llm"))

    def test_auto_llm_jobs_enqueued_low_priority_and_manual_upgrades(self):
        import os
        from documents import worker

        self.page.regions = [
            {"polygon": [[0, 0], [50, 0], [50, 20], [0, 20]], "text": "short"},
            {"polygon": [[0, 30], [50, 30], [50, 50], [0, 50]], "text": "has opinion", "llmText": "keep"},
            {"polygon": [[0, 60], [50, 60], [50, 80], [0, 80]], "text": "x"},
        ]
        self.page.save(update_fields=["regions"])
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NBAI_AUTO_LLM_PASS", None)
            jobs = worker.enqueue_auto_llm_jobs(self.page)
            self.assertEqual(len(jobs), 1)  # only meaningful region without llmText
            self.assertEqual(jobs[0].lane, "llm")
            self.assertEqual(jobs[0].priority, 0)
            self.assertTrue(jobs[0].payload["auto"])
            self.assertEqual(jobs[0].payload["idx"], 0)

            # Manual click upgrades the existing queued auto job (no duplicate).
            r = self.client.post(f"/api/pages/{self.page.id}/regions/0/reread/")
            self.assertEqual(r.status_code, 202)
            self.assertEqual(r.json()["job_id"], str(jobs[0].id))
            jobs[0].refresh_from_db()
            self.assertEqual(jobs[0].priority, 10)
            self.assertFalse(jobs[0].payload["auto"])

            os.environ["NBAI_AUTO_LLM_PASS"] = "0"
            self.assertEqual(worker.enqueue_auto_llm_jobs(self.page), [])

    def _set_three_lines(self):
        self.page.regions = [
            {"polygon": [[0, 0], [200, 0], [200, 20], [0, 20]], "box": [0, 0, 200, 20], "text": "Can ave"},
            {"polygon": [[0, 40], [200, 40], [200, 60], [0, 60]], "box": [0, 40, 200, 60], "text": "do something"},
            {"polygon": [[0, 80], [200, 80], [200, 100], [0, 100]], "box": [0, 80, 200, 100], "text": "Can you"},
        ]
        self.page.raw_text = "Can ave\ndo something\nCan you"
        self.page.edited_text = self.page.raw_text
        self.page.save(update_fields=["regions", "raw_text", "edited_text"])

    def _submit_add_and_run(self, payload, resp=None, side_effect=None):
        from documents.worker import run_jobs_once

        r = self.client.post(f"/api/pages/{self.page.id}/regions/add/", payload, content_type="application/json")
        self.assertEqual(r.status_code, 202, r.content[:400])
        job_id = r.json()["job_id"]
        with patch("documents.worker.requests.post", return_value=resp, side_effect=side_effect) as post:
            run_jobs_once(lanes=["rec"])
        jr = self.client.get(f"/api/jobs/{job_id}/")
        self.assertEqual(jr.status_code, 200)
        self.assertEqual(jr.json()["status"], "done", jr.json())
        return jr.json()["result"], post

    def test_add_missed_line_keeps_rest_of_page_and_is_full_region(self):
        self._set_three_lines()
        body, post = self._submit_add_and_run(
            {"rect": [0, 22, 200, 38], "kind": "line"},
            resp=FakeResp(200, {"rawText": "missed middle", "score": 0.91, "outcome": "recognized"}),
        )
        self.assertTrue(post.call_args.args[0].endswith("/ocr-line"))  # recognizer-only, no detector
        self.assertEqual(body["index"], 1)
        self.assertEqual(body["count"], 1)
        self.assertEqual(len(body["regions"]), 4)
        self.assertEqual(body["edited_text"], "Can ave\nmissed middle\ndo something\nCan you")
        self.page.refresh_from_db()
        self.assertEqual(self.page.raw_text, "Can ave\ndo something\nCan you")  # raw OCR immutable
        self.assertTrue(self.page.regions[1]["manual"])
        self.assertEqual(self.page.regions[1]["text"], "missed middle")
        self.assertEqual(self.page.regions[0]["text"], "Can ave")
        self.assertEqual(self.page.regions[2]["text"], "do something")
        self.assertEqual(self.page.regions[3]["text"], "Can you")

        # Added region supports thumbnail crop AND async LLM re-read like any detected region.
        rc = self.client.get(f"/api/pages/{self.page.id}/regions/1/crop/")
        self.assertEqual(rc.status_code, 200)
        llm_body, _ = self._submit_and_run(
            f"/api/pages/{self.page.id}/regions/1/reread/",
            http_response=FakeResp(200, {"text": "missed line", "source": "llm"}),
        )
        self.assertEqual(llm_body["status"], "done", llm_body)
        self.assertEqual(llm_body["result"]["region"]["llmText"], "missed line")

    def test_add_on_no_text_page_builds_transcript(self):
        self.page.regions = []
        self.page.raw_text = ""
        self.page.edited_text = ""
        self.page.status = "no_text"
        self.page.save(update_fields=["regions", "raw_text", "edited_text", "status"])
        body, _ = self._submit_add_and_run(
            {"rect": [10, 10, 500, 60], "kind": "line"},
            resp=FakeResp(200, {"rawText": "First handwritten line", "score": 0.85}),
        )
        self.assertEqual(body["edited_text"], "First handwritten line")
        self.assertEqual(len(body["regions"]), 1)

    def test_selection_falls_back_to_recognizer_when_detector_misses(self):
        self._set_three_lines()

        def route_post(url, *a, **k):
            if url.endswith("/ocr"):
                return FakeResp(200, {"outcome": "no_text", "rawText": "", "regions": []})
            return FakeResp(200, {"rawText": "Debjoy", "score": 0.184, "outcome": "recognized"})

        body, _ = self._submit_add_and_run({"rect": [0, 105, 200, 140], "kind": "selection"}, side_effect=route_post)
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["regions"][-1]["text"], "Debjoy")
        self.assertAlmostEqual(body["regions"][-1]["recScore"], 0.184)
        self.assertEqual(body["edited_text"], "Can ave\ndo something\nCan you\nDebjoy")


class UploadTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="up", password="correct-horse-12")
        self.client.force_login(self.user)
        # Inline worker + mocked OCR HTTP: the real background thread cannot
        # share the TestCase transaction (SQLite would deadlock).
        from documents import worker as _worker
        self._enqueue = patch("documents.views.enqueue_document", side_effect=_worker._run_locked)
        self._enqueue.start()
        self.addCleanup(self._enqueue.stop)
        self._http = patch("documents.worker.requests.post", side_effect=mock_ocr_ok)
        self._http.start()
        self.addCleanup(self._http.stop)
        # Synthetic corrupt fixture, generated per test run (no committed binary):
        # valid PNG header bytes then garbage so magic-sniffing/skips stay honest.
        import struct
        buf = io.BytesIO()
        buf.write(b"\x89PNG\r\n\x1a\n")  # signature
        buf.write(struct.pack(">I", 0))  # bogus chunk length
        buf.write(b"XXXX\x00\x00\x00\x00")  # bogus chunk type + CRC
        buf.write(b"not-a-real-image-body")
        self.bad_png = buf.getvalue()

    def test_failed_file_save_rolls_back_document_and_pages(self):
        from documents.models import Document, Page

        image_storage = Page._meta.get_field("image").storage
        with (
            open(PRINT, "rb") as first,
            open(PRINT, "rb") as second,
            patch.object(image_storage, "save", side_effect=["pages/first.png", OSError("media unavailable")]),
            self.assertRaisesRegex(OSError, "media unavailable"),
        ):
            self.client.post("/api/documents/", {"files": [first, second]})

        self.assertFalse(Document.objects.filter(owner=self.user).exists())
        self.assertFalse(Page.objects.filter(document__owner=self.user).exists())

    def test_skip_bad_files(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        bad = SimpleUploadedFile("corrupt.png", self.bad_png, content_type="image/png")
        with open(PRINT, "rb") as good:
            r = self.client.post("/api/documents/", {"files": [good, bad]})
        self.assertEqual(r.status_code, 201, r.content[:300])
        body = r.json()
        self.assertEqual(len(body["pages"]), 1)
        self.assertEqual(len(body.get("skipped", [])), 1)
        self.assertIn("corrupt", body["skipped"][0]["name"])

    def test_all_bad_400(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        bad = SimpleUploadedFile("corrupt.png", self.bad_png, content_type="image/png")
        r = self.client.post("/api/documents/", {"files": [bad]})
        self.assertEqual(r.status_code, 400)

    def test_huge_photo_normalized_not_rejected(self):
        # 9000x7000 = 63 MP passes validation, then stored at working size.
        import io

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image as PilImage

        buf = io.BytesIO()
        PilImage.new("RGB", (9000, 7000), "white").save(buf, format="JPEG", quality=20)
        big = SimpleUploadedFile("huge.jpg", buf.getvalue(), content_type="image/jpeg")
        with open(PRINT, "rb") as good:
            r = self.client.post("/api/documents/", {"files": [good, big]})
        self.assertEqual(r.status_code, 201, r.content[:300])
        body = r.json()
        self.assertEqual(len(body["pages"]), 2, body.get("skipped"))
        from documents.models import Page
        pg = Page.objects.get(pk=body["pages"][1]["id"])
        with pg.image.open("rb") as f:
            im = PilImage.open(io.BytesIO(f.read()))
            im.load()
        self.assertLessEqual(max(im.size), 4096, im.size)
        self.assertTrue(pg.image.name.endswith(".jpg"))

    def test_oversized_rejected(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        big = SimpleUploadedFile("big.jpg", b"x" * (16 * 1024 * 1024), content_type="image/jpeg")
        with open(PRINT, "rb") as good:
            r = self.client.post("/api/documents/", {"files": [good, big]})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(len(r.json()["pages"]), 1)
        self.assertTrue(any("15 MiB" in s["reason"] for s in r.json()["skipped"]))

    def test_heic_converted_to_jpeg(self):
        try:
            import io
            from PIL import Image as PilImage
            from pillow_heif import register_heif_opener
            register_heif_opener()
            buf = io.BytesIO()
            PilImage.open(PRINT).resize((90, 50)).save(buf, format="HEIF")
            heic = buf.getvalue()
        except Exception as e:
            self.skipTest(f"HEIC encoder unavailable: {e}")
        from django.core.files.uploadedfile import SimpleUploadedFile
        f = SimpleUploadedFile("phone.heic", heic, content_type="image/heic")
        r = self.client.post("/api/documents/", {"files": f})
        self.assertEqual(r.status_code, 201, r.content[:300])
        self.assertTrue(r.json()["pages"][0]["image"].endswith(".jpg"), r.json()["pages"][0]["image"])


class WorkerFlowTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="wf", password="correct-horse-12")
        self.client.force_login(self.user)
        # Run the worker inline (same thread): SQLite test DBs can't be
        # shared with the background threads used in production.
        from documents import worker as _worker
        self._enqueue = patch("documents.views.enqueue_document", side_effect=_worker._run_locked)
        self._enqueue.start()
        self.addCleanup(self._enqueue.stop)

    def _upload(self):
        with open(PRINT, "rb") as f:
            r = self.client.post("/api/documents/", {"files": f})
        self.assertEqual(r.status_code, 201, r.content[:300])
        return r.json()["id"]

    def _wait(self, doc_id, timeout=60):
        for _ in range(timeout // 2):
            time.sleep(2)
            body = self.client.get(f"/api/documents/{doc_id}/").json()
            if body["status"] in ("ready", "failed"):
                from documents.models import Page
                if not Page.objects.filter(document_id=doc_id, status="processing").exists():
                    return body
        raise AssertionError("timed out waiting for ready")

    @patch("documents.worker.requests.post", side_effect=mock_ocr_ok)
    def test_upload_ready_regions(self, _):
        doc_id = self._upload()
        body = self._wait(doc_id)
        self.assertEqual(body["status"], "ready")
        pg = body["pages"][0]
        self.assertEqual(pg["raw_text"], "Hello world 123")
        self.assertEqual(len(pg["regions"]), 1)
        self.assertEqual(pg["regions"][0]["detScore"], 0.9)
        # Fresh recognition fills the editable transcript with a raw copy (desktop parity).
        self.assertEqual(pg["edited_text"], "Hello world 123")

    @patch("documents.worker.requests.post", side_effect=mock_ocr_ok)
    def test_prep_flow(self, _):
        doc_id = self._upload()
        body = self._wait(doc_id)
        pg = body["pages"][0]
        # invalid prep rejected
        r = self.client.patch(f"/api/pages/{pg['id']}/prep/", {"crop": [5, 5, 5, 5]}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
        # crop then turn: turn clears the crop
        r = self.client.patch(f"/api/pages/{pg['id']}/prep/", {"crop": [0, 0, 100, 100]}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["prep"]["crop"], [0, 0, 100, 100])
        r = self.client.patch(f"/api/pages/{pg['id']}/prep/", {"quarterTurnsCw": 1}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["prep"]["crop"])
        body = self._wait(doc_id)
        self.assertEqual(body["status"], "ready")
        self.assertEqual(body["pages"][0]["prep"]["quarterTurnsCw"], 1)

    @patch("documents.worker.requests.post", side_effect=mock_ocr_ok)
    def test_prep_409_and_restore(self, _):
        doc_id = self._upload()
        body = self._wait(doc_id)
        pg = body["pages"][0]
        self.client.patch(f"/api/pages/{pg['id']}/", {"edited_text": "mine"}, content_type="application/json")
        r = self.client.patch(f"/api/pages/{pg['id']}/prep/", {"fineDegrees": 2}, content_type="application/json")
        self.assertEqual(r.status_code, 409)
        r = self.client.patch(f"/api/pages/{pg['id']}/prep/", {"fineDegrees": 2, "confirm": True}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["edited_text"], "mine")  # edits preserved
        body = self._wait(doc_id)
        self.assertEqual(body["status"], "ready")
        # restore raw
        r = self.client.patch(f"/api/pages/{pg['id']}/restore/", {}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["edited_text"], "Hello world 123")

    @patch("documents.worker.requests.post", side_effect=mock_ocr_ok)
    def test_reextract(self, _):
        doc_id = self._upload()
        body = self._wait(doc_id)
        pg = body["pages"][0]
        self.client.patch(f"/api/pages/{pg['id']}/", {"edited_text": "mine"}, content_type="application/json")
        self.assertEqual(self.client.patch(f"/api/pages/{pg['id']}/reextract/", {}, content_type="application/json").status_code, 409)
        r = self.client.patch(f"/api/pages/{pg['id']}/reextract/", {"confirm": True}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        body = self._wait(doc_id)
        self.assertEqual(body["status"], "ready")
        self.assertEqual(body["pages"][0]["edited_text"], "mine")

    @patch("documents.worker.requests.post", side_effect=mock_ocr_ok)
    def test_export_move_delete(self, _):
        doc_id = self._upload()
        body = self._wait(doc_id)
        # txt with labels, no BOM
        r = self.client.get(f"/api/documents/{doc_id}/export/?as=txt&labels=1")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"--- Page 1 ---"))
        self.assertFalse(r.content.startswith(b"\xef\xbb\xbf"))
        # formula guard in csv
        pg = body["pages"][0]
        self.client.patch(f"/api/pages/{pg['id']}/", {"edited_text": "=2+2"}, content_type="application/json")
        r = self.client.get(f"/api/documents/{doc_id}/export/?as=csv")
        self.assertIn("'=2+2", r.content.decode())
        # move on single page is a no-op error
        r = self.client.patch(f"/api/documents/{doc_id}/move/", {"page_id": pg["id"], "direction": "up"}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
        # delete page, then document is gone-empty but still exists
        self.assertEqual(self.client.delete(f"/api/pages/{pg['id']}/delete/").status_code, 204)
        self.assertEqual(self.client.get(f"/api/documents/{doc_id}/").json()["pages"], [])

    def test_recognize_and_identity(self):
        with patch("documents.worker.requests.post", side_effect=mock_ocr_ok):
            doc_id = self._upload()
            body = self._wait(doc_id)
        pg = body["pages"][0]
        box = pg["regions"][0]["box"]
        abc = FakeResp(200, {"outcome": "recognized", "rawText": "abc", "regions": []})
        with patch("documents.worker.requests.post", return_value=abc):
            from documents.worker import run_jobs_once

            r = self.client.post(f"/api/pages/{pg['id']}/recognize/", {"kind": "selection", "rect": box}, content_type="application/json")
            self.assertEqual(r.status_code, 202)
            run_jobs_once(lanes=["rec"])
            jr = self.client.get(f"/api/jobs/{r.json()['job_id']}/")
            self.assertEqual(jr.json()["status"], "done")
            self.assertEqual(jr.json()["result"]["text"], "abc")
            r = self.client.post(f"/api/pages/{pg['id']}/recognize/", {"kind": "line", "rect": box}, content_type="application/json")
            self.assertEqual(r.status_code, 202)
        with patch("requests.get") as get:
            get.return_value = FakeResp(200, {"identity": "engine-test"})
            self.assertEqual(self.client.get("/api/identity/").json()["identity"], "engine-test")


class EvalTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="ev", password="correct-horse-12")
        self.client.force_login(self.user)
        from documents import worker as _worker
        self._enqueue = patch("documents.views.enqueue_document", side_effect=_worker._run_locked)
        self._enqueue.start()
        self.addCleanup(self._enqueue.stop)
        self._http = patch("documents.worker.requests.post", side_effect=mock_ocr_ok)
        self._http.start()
        self.addCleanup(self._http.stop)

    def test_eval_math_and_endpoint(self):
        from documents.eval import cer, wer
        self.assertEqual(cer("abc", "abc")["value"], 0.0)
        self.assertEqual(cer("", "")["value"], 0.0)
        self.assertAlmostEqual(cer("kitten", "sitting")["value"], 3 / 6)
        self.assertEqual(wer("a b c", "a b c")["value"], 0.0)
        with open(PRINT, "rb") as f:
            r = self.client.post("/api/documents/", {"files": f})
        self.assertEqual(r.status_code, 201)
        doc_id = r.json()["id"]
        pg = self.client.get(f"/api/documents/{doc_id}/").json()["pages"][0]
        # no reference yet -> unscored
        body = self.client.get(f"/api/documents/{doc_id}/eval/").json()
        self.assertEqual(body["pages"], [{"page_no": 1, "scored": False}])
        self.assertEqual(body["aggregate"]["pages_scored"], 0)
        # exact reference -> CER/WER 0
        self.client.patch(f"/api/pages/{pg['id']}/", {"expected_text": "Hello world 123"}, content_type="application/json")
        body = self.client.get(f"/api/documents/{doc_id}/eval/").json()
        self.assertEqual(body["pages"][0]["cer"], 0.0)
        self.assertEqual(body["aggregate"]["cer"], 0.0)
        # one-char error
        self.client.patch(f"/api/pages/{pg['id']}/", {"expected_text": "Hello world 124"}, content_type="application/json")
        body = self.client.get(f"/api/documents/{doc_id}/eval/").json()
        self.assertEqual(body["pages"][0]["cer_edits"], 1)
        self.assertEqual(body["worst_page"], 1)
    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # throttle history is keyed by reused user PKs; isolate per test
        self.user = User.objects.create_user(username="th", password="correct-horse-12")
        self.client.force_login(self.user)
        from documents import worker as _worker
        self._enqueue = patch("documents.views.enqueue_document", side_effect=_worker._run_locked)
        self._enqueue.start()
        self.addCleanup(self._enqueue.stop)
        self._http = patch("documents.worker.requests.post", side_effect=mock_ocr_ok)
        self._http.start()
        self.addCleanup(self._http.stop)

    @override_settings(REST_FRAMEWORK={
        "DEFAULT_THROTTLE_CLASSES": ["config.throttling.WriteThrottle"],
        "DEFAULT_THROTTLE_RATES": {"auth": "10/min", "uploads": "1/min"},
    })
    def test_upload_quota(self):
        with open(PRINT, "rb") as f:
            self.assertEqual(self.client.post("/api/documents/", {"files": f}).status_code, 201)
        with open(PRINT, "rb") as f:
            r = self.client.post("/api/documents/", {"files": f})
        self.assertEqual(r.status_code, 429)


class OcrQuotaTest(TestCase):
    """Per-user OCR quota: uploads + recognize share one sliding-window budget.

    429 carries Retry-After; GETs (polling) are never throttled.
    """

    RATES = {
        "DEFAULT_THROTTLE_CLASSES": ["config.throttling.WriteThrottle"],
        "DEFAULT_THROTTLE_RATES": {"auth": "100/min", "uploads": "1000/hour", "ocr": "2/10s"},
    }

    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # throttle history is keyed by reused user PKs; isolate per test
        self.user = User.objects.create_user(username="q", password="correct-horse-12")
        self.client.force_login(self.user)
        from documents import worker as _worker
        self._enqueue = patch("documents.views.enqueue_document", side_effect=_worker._run_locked)
        self._enqueue.start()
        self.addCleanup(self._enqueue.stop)
        self._http = patch("documents.worker.requests.post", side_effect=mock_ocr_ok)
        self._http.start()
        self.addCleanup(self._http.stop)

    def _upload(self):
        with open(PRINT, "rb") as f:
            r = self.client.post("/api/documents/", {"files": f})
        self.assertEqual(r.status_code, 201, r.content[:300])
        return r.json()["id"]

    def _page_box(self, doc_id):
        from documents.models import Page
        pg = Page.objects.filter(document_id=doc_id).order_by("page_no").first()
        self.assertIsNotNone(pg)
        return pg.pk, pg.regions[0]["box"]

    @override_settings(REST_FRAMEWORK=RATES)
    def test_shared_budget_and_retry_after(self):
        doc_id = self._upload()  # OCR op 1
        pg_id, box = self._page_box(doc_id)
        r = self.client.post(f"/api/pages/{pg_id}/recognize/", {"kind": "selection", "rect": box}, content_type="application/json")
        self.assertEqual(r.status_code, 202)  # OCR op 2: budget spent at enqueue
        with patch("requests.post", return_value=FakeResp(200, {"outcome": "recognized", "rawText": "abc", "regions": []})):
            r = self.client.post(f"/api/pages/{pg_id}/recognize/", {"kind": "line", "rect": box}, content_type="application/json")
        self.assertEqual(r.status_code, 429)
        self.assertIn("Retry-After", r)
        self.assertGreaterEqual(int(r["Retry-After"]), 1)
        self.assertIn("throttl", r.json()["detail"].lower())

    @override_settings(REST_FRAMEWORK=RATES)
    def test_upload_counts_toward_quota(self):
        with open(PRINT, "rb") as f:
            self.assertEqual(self.client.post("/api/documents/", {"files": f}).status_code, 201)
        with open(PRINT, "rb") as f:
            self.assertEqual(self.client.post("/api/documents/", {"files": f}).status_code, 201)
        with open(PRINT, "rb") as f:
            r = self.client.post("/api/documents/", {"files": f})
        self.assertEqual(r.status_code, 429)
        self.assertIn("Retry-After", r)

    @override_settings(REST_FRAMEWORK=RATES)
    def test_quota_is_per_user(self):
        with open(PRINT, "rb") as f:
            self.assertEqual(self.client.post("/api/documents/", {"files": f}).status_code, 201)
        with open(PRINT, "rb") as f:
            self.assertEqual(self.client.post("/api/documents/", {"files": f}).status_code, 201)
        # budget (2) spent for user "q"; a different user is unaffected
        from django.test import Client
        other = Client()
        other_user = User.objects.create_user(username="q2", password="correct-horse-12")
        other.force_login(other_user)
        with open(PRINT, "rb") as f:
            r = other.post("/api/documents/", {"files": f})
        self.assertEqual(r.status_code, 201, r.content[:300])

    @override_settings(REST_FRAMEWORK={
        "DEFAULT_THROTTLE_CLASSES": ["config.throttling.WriteThrottle"],
        "DEFAULT_THROTTLE_RATES": {"auth": "100/min", "uploads": "1000/hour", "ocr": "1/2s"},
    })
    def test_quota_recovers_after_window(self):
        with open(PRINT, "rb") as f:
            self.assertEqual(self.client.post("/api/documents/", {"files": f}).status_code, 201)
        with open(PRINT, "rb") as f:
            self.assertEqual(self.client.post("/api/documents/", {"files": f}).status_code, 429)
        import time as _time
        _time.sleep(2.5)
        with open(PRINT, "rb") as f:
            self.assertEqual(self.client.post("/api/documents/", {"files": f}).status_code, 201)

    @override_settings(REST_FRAMEWORK=RATES)
    def test_reads_never_throttled(self):
        doc_id = self._upload()
        pg_id, box = self._page_box(doc_id)
        r = self.client.post(f"/api/pages/{pg_id}/recognize/", {"kind": "selection", "rect": box}, content_type="application/json")
        self.assertEqual(r.status_code, 202)
        job_id = r.json()["job_id"]
        # budget spent (upload + recognize); reads still pass: polling must stay cheap
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}/").status_code, 200)
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}/").status_code, 200)
        self.assertEqual(self.client.get(f"/api/documents/{doc_id}/").status_code, 200)
        self.assertEqual(self.client.get(f"/api/documents/{doc_id}/eval/").status_code, 200)
        self.assertEqual(self.client.get("/api/identity/").status_code, 200)


class JobQueueFairnessTest(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        from documents.models import Document, Page

        self.alice = User.objects.create_user(username="alice_q", password="correct-horse-12")
        self.bob = User.objects.create_user(username="bob_q", password="correct-horse-12")
        self.doc_a = Document.objects.create(owner=self.alice, filename="a.png", kind="image", status="processing")
        self.page_a = Page.objects.create(document=self.doc_a, page_no=1, status="queued")
        self.doc_b = Document.objects.create(owner=self.bob, filename="b.png", kind="image", status="processing")
        self.page_b = Page.objects.create(document=self.doc_b, page_no=1, status="queued")
        with open(PRINT, "rb") as f:
            self.page_a.image.save("a.png", django_files.File(f), save=True)
        with open(PRINT, "rb") as f:
            self.page_b.image.save("b.png", django_files.File(f), save=True)

    def _q(self, owner, lane="ocr", kind="ocr_page", prio=0, page=None):
        from documents.jobs import enqueue_job

        j, _ = enqueue_job(kind=kind, lane=lane, owner=owner, page=page, priority=prio, dedupe=False)
        return j

    def test_round_robin_one_user_batch_never_blocks_other_user(self):
        from documents.jobs import claim_next_job

        for _ in range(6):
            self._q(self.alice)
        b_job = self._q(self.bob)

        c1 = claim_next_job(["ocr"])
        c2 = claim_next_job(["ocr"])
        self.assertEqual(c1.owner_id, self.alice.pk)
        self.assertEqual(c2.pk, b_job.pk)  # Bob's job runs 2nd, NOT 7th!

    def test_soft_cap_and_work_conserving_when_alone(self):
        from documents.jobs import cap_for_lane, claim_next_job
        from documents.models import Job

        cap = cap_for_lane("ocr")
        for _ in range(cap + 3):
            self._q(self.alice)
        claimed = [claim_next_job(["ocr"]) for _ in range(cap)]
        self.assertTrue(all(c is not None for c in claimed))

        b_job = self._q(self.bob)
        cb = claim_next_job(["ocr"])
        self.assertEqual(cb.pk, b_job.pk)

        Job.objects.filter(pk=cb.pk).update(status="done")
        extra = claim_next_job(["ocr"])
        self.assertIsNotNone(extra)
        self.assertEqual(extra.owner_id, self.alice.pk)  # work-conserving when nobody else waits

    def test_sweep_reschedules_stranded_pages_once(self):
        from documents import worker
        from documents.models import Job

        # Page is queued/processing with ocr_rev != prep_rev and zero Job rows.
        self.assertEqual(Job.objects.filter(page=self.page_a).count(), 0)
        n1 = worker.sweep_unscheduled_pages()
        n2 = worker.sweep_unscheduled_pages()
        self.assertEqual(n1, 2)  # both page_a and page_b in setUp were unscheduled
        self.assertEqual(n2, 0)
        self.assertEqual(Job.objects.filter(page=self.page_a, lane="ocr").count(), 1)
        self.assertEqual(Job.objects.filter(page=self.page_b, lane="ocr").count(), 1)

    def test_fairness_even_behind_350_job_backlog(self):
        from documents.jobs import claim_next_job

        for _ in range(350):
            self._q(self.alice)
        b_job = self._q(self.bob)  # created last, index 351 (> 300 window)
        claim_next_job(["ocr"])
        second = claim_next_job(["ocr"])
        self.assertIsNotNone(second)
        self.assertEqual(second.pk, b_job.pk)

    def test_manual_priority_beats_background_auto(self):
        from documents.jobs import claim_next_job

        auto = self._q(self.alice, lane="llm", kind="region_reread", prio=0)
        manual = self._q(self.bob, lane="llm", kind="region_reread", prio=10)
        first = claim_next_job(["llm"])
        self.assertEqual(first.pk, manual.pk)
        self.assertNotEqual(first.pk, auto.pk)

    def test_stale_lease_reclaimed_and_exhausted_fails(self):
        import datetime
        from django.utils import timezone
        from documents.jobs import LEASE_SECONDS, MAX_ATTEMPTS, requeue_stale
        from documents.models import Job

        j1 = self._q(self.alice)
        Job.objects.filter(pk=j1.pk).update(
            status="running", attempts=1, started_at=timezone.now() - datetime.timedelta(seconds=LEASE_SECONDS + 10)
        )
        j2 = self._q(self.bob)
        Job.objects.filter(pk=j2.pk).update(
            status="running", attempts=MAX_ATTEMPTS, started_at=timezone.now() - datetime.timedelta(seconds=LEASE_SECONDS + 10)
        )
        requeue_stale(["ocr"])
        j1.refresh_from_db()
        j2.refresh_from_db()
        self.assertEqual(j1.status, "queued")
        self.assertIsNone(j1.started_at)
        self.assertEqual(j2.status, "failed")
        self.assertIsNotNone(j2.finished_at)

    def test_job_status_owner_scoped(self):
        self.client.force_login(self.alice)
        j = self._q(self.alice)
        self.assertEqual(self.client.get(f"/api/jobs/{j.id}/").status_code, 200)
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(f"/api/jobs/{j.id}/").status_code, 404)

    def test_enqueue_document_threadfree_dedupe_and_run(self):
        from documents import worker
        from documents.models import Job

        with patch("threading.Thread") as th:
            jobs1 = worker.enqueue_document(self.doc_a.pk)
            jobs2 = worker.enqueue_document(self.doc_a.pk)
        th.assert_not_called()
        self.assertEqual(len(jobs1), 1)
        self.assertEqual(len(jobs2), 1)
        self.assertEqual(jobs1[0].pk, jobs2[0].pk)
        self.assertEqual(Job.objects.filter(lane="ocr").count(), 1)

        with patch("documents.worker.requests.post", side_effect=mock_ocr_ok):
            worker.run_jobs_once(lanes=["ocr"])
        self.doc_a.refresh_from_db()
        self.page_a.refresh_from_db()
        self.assertEqual(self.doc_a.status, "ready")
        self.assertEqual(self.page_a.status, "recognized")
        self.assertEqual(self.page_a.raw_text, "Hello world 123")

    def test_ocr_transient_retry_and_exhaustion_never_stuck(self):
        import requests as req_lib
        from django.utils import timezone
        from datetime import timedelta
        from documents import worker, jobs as jobs_mod
        from documents.models import Job

        worker.enqueue_document(self.doc_a.pk)
        with patch("documents.worker.requests.post", side_effect=[req_lib.ConnectionError("boom"), FakeResp(200, OCR_OK)]):
            worker.run_jobs_once(lanes=["ocr"])
            # After attempt 1 failure, retry is queued WITH backoff (not fired instantly).
            j = Job.objects.filter(lane="ocr", page=self.page_a).first()
            self.assertEqual(j.status, "queued")
            self.assertIsNotNone(j.not_before)
            self.assertGreater(j.not_before, timezone.now())
            # Simulate backoff elapsing, then retry succeeds.
            Job.objects.filter(pk=j.pk).update(not_before=timezone.now() - timedelta(seconds=1))
            worker.run_jobs_once(lanes=["ocr"])
        self.page_a.refresh_from_db()
        self.assertEqual(self.page_a.status, "recognized")
        j.refresh_from_db()
        self.assertEqual(j.status, "done")
        self.assertEqual(j.attempts, 2)

        worker.enqueue_document(self.doc_b.pk)
        with patch("documents.worker.requests.post", side_effect=req_lib.ConnectionError("down")):
            for _ in range(jobs_mod.MAX_ATTEMPTS):
                worker.run_jobs_once(lanes=["ocr"])
                Job.objects.filter(page=self.page_b).exclude(status="failed").update(
                    not_before=timezone.now() - timedelta(seconds=1)
                )
        self.page_b.refresh_from_db()
        self.doc_b.refresh_from_db()
        self.assertEqual(self.page_b.status, "failed")
        self.assertEqual(self.doc_b.status, "failed")
        self.assertIn("Recognition failed", self.doc_b.error)
        self.assertIn("down", self.doc_b.error)
        self.assertFalse(Job.objects.filter(page=self.page_b, status__in=("queued", "running")).exists())

    def test_ocr_4xx_and_5xx_error_details_recorded_and_not_retried_on_4xx(self):
        from django.utils import timezone
        from datetime import timedelta
        from documents import worker, jobs as jobs_mod
        from documents.models import Job

        # 5xx: error detail from ocr-service body preserved in Job.error and Document.error.
        worker.enqueue_document(self.doc_a.pk)
        with patch("documents.worker.requests.post", return_value=FakeResp(500, {"detail": "recognition_failed: MemoryError"})):
            for _ in range(jobs_mod.MAX_ATTEMPTS):
                worker.run_jobs_once(lanes=["ocr"])
                Job.objects.filter(page=self.page_a).exclude(status="failed").update(
                    not_before=timezone.now() - timedelta(seconds=1)
                )
        self.doc_a.refresh_from_db()
        j = Job.objects.filter(page=self.page_a).first()
        self.assertEqual(j.status, "failed")
        self.assertIn("MemoryError", j.error)
        self.assertIn("MemoryError", self.doc_a.error)

        # 4xx: rejected permanently on attempt 1 (no retries) with exact upstream detail.
        worker.enqueue_document(self.doc_b.pk)
        with patch("documents.worker.requests.post", return_value=FakeResp(413, {"detail": "image_pixels_exceeded"})) as post:
            worker.run_jobs_once(lanes=["ocr"])
            self.assertEqual(post.call_count, 1)
        jb = Job.objects.filter(page=self.page_b).first()
        self.assertEqual(jb.status, "failed")
        self.assertEqual(jb.attempts, 1)
        self.assertIn("image_pixels_exceeded", jb.error)
        self.page_b.refresh_from_db()
        self.assertEqual(self.page_b.status, "failed")

    def test_auto_llm_prioritizes_low_confidence_regions_first(self):
        import os
        from documents import worker
        self.page_a.regions = [
            {"polygon": [[0, 0], [50, 0], [50, 20], [0, 20]], "text": "clear handwriting here", "recScore": 0.99, "lowConfidence": False},
            {"polygon": [[0, 30], [50, 30], [50, 50], [0, 50]], "text": "blurry word", "recScore": 0.30, "lowConfidence": True},
        ]
        self.page_a.save(update_fields=["regions"])
        with patch.dict(os.environ, {"NBAI_AUTO_LLM_PASS": "1", "NBAI_LLM_MAX_LINES": "24"}, clear=False):
            jobs = worker.enqueue_auto_llm_jobs(self.page_a)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].payload["idx"], 1, "low-confidence line should get auto LLM first")

    def test_runworker_command_once(self):
        from django.core.management import call_command

        self._q(self.alice, lane="rec", kind="recognize_rect", prio=20)
        out = io.StringIO()
        call_command("runworker", lanes="rec", once=True, stdout=out)
        self.assertIn("processed", out.getvalue())

    def test_rollback_export_excludes_phase1_tables(self):
        import json
        import tempfile
        from django.core.management import call_command
        from documents.models import Job, LaneTurn

        job_label = Job._meta.label_lower
        turn_label = LaneTurn._meta.label_lower
        import os
        self._q(self.alice)
        tmpdir = os.path.abspath(tempfile.mkdtemp())
        path = os.path.join(tmpdir, "rollback_export.json")
        try:
            call_command(
                "dumpdata", "--exclude", job_label, "--exclude", turn_label,
                "--exclude", "contenttypes", "--exclude", "auth.permission", "--exclude", "sessions.session",
                format="json", output=path,
            )
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            models_present = {row["model"] for row in data}
            self.assertIn("documents.page", models_present)
            self.assertNotIn(job_label, models_present)
            self.assertNotIn(turn_label, models_present)
            # Prove the rollback fixture actually loaddata's cleanly (FK-safe).
            call_command("loaddata", path, verbosity=0)
        finally:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)

