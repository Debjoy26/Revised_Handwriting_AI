"""Tests for region Ignore/Restore and /admin production lockdown."""
from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings

from documents.models import Document, Page
from documents.region_ignore import apply_region_ignored, page_transcript_text


def _reg(text, x0):
    return {
        "polygon": [[x0, 0], [x0 + 40, 0], [x0 + 40, 20], [x0, 20]],
        "box": [x0, 0, x0 + 40, 20],
        "text": text,
        "detScore": 0.9,
        "recScore": 0.9,
    }


class RegionIgnorePureLogicTest(SimpleTestCase):
    def test_repeated_words_round_trip_exact(self):
        regs = [_reg("the cat", 0), _reg("noise", 50), _reg("the cat", 100)]
        text = "the cat noise the cat"

        regs, text = apply_region_ignored(regs, text, 1, True)
        self.assertEqual(text, "the cat the cat")

        # Now ignore first region too (only remaining non-ignored should stay).
        regs, text = apply_region_ignored(regs, text, 0, True)
        self.assertEqual(text, "the cat")

        # Restore in non-sequential order (idx 1 then idx 0) -> exact original string restored.
        regs, text = apply_region_ignored(regs, text, 1, False)
        self.assertEqual(text, "noise the cat")
        regs, text = apply_region_ignored(regs, text, 0, False)
        self.assertEqual(text, "the cat noise the cat")
        self.assertFalse(any(r.get("ignored") for r in regs))

    def test_full_line_ignore_and_restore_preserves_newline_separator(self):
        regs = [_reg("line one", 0), _reg("false box", 50), _reg("line two", 100)]
        text = "line one\nfalse box\nline two"
        regs, text = apply_region_ignored(regs, text, 1, True)
        self.assertEqual(text, "line one\nline two")
        regs, text = apply_region_ignored(regs, text, 1, False)
        self.assertEqual(text, "line one\nfalse box\nline two")

    def test_idempotent_and_already_edited_text_safe(self):
        regs = [_reg("alpha beta", 0), _reg("gamma", 50)]
        text = "alpha beta gamma"
        r1, t1 = apply_region_ignored(regs, text, 1, True)
        r2, t2 = apply_region_ignored(r1, t1, 1, True)
        self.assertEqual((r2, t2), (r1, t1))

        # User edited away region text already -> ignore flag set, nothing else deleted.
        r3, t3 = apply_region_ignored(regs, "totally different words", 1, True)
        self.assertTrue(r3[1]["ignored"])
        self.assertEqual(t3, "totally different words")


class RegionIgnoreAPITest(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice_r", password="pass-12345")
        self.bob = User.objects.create_user(username="bob_r", password="pass-12345")
        self.client.force_login(self.alice)
        self.doc = Document.objects.create(owner=self.alice, filename="sample.png", kind="images", status="ready")
        self.page = Page.objects.create(
            document=self.doc, page_no=1, status="recognized", image="pages/x.png",
            raw_text="alpha false beta", edited_text="alpha false beta", prep={},
            regions=[_reg("alpha", 0), _reg("false", 50), _reg("beta", 100)],
        )

    def _url(self, idx):
        return f"/api/pages/{self.page.id}/regions/{idx}/ignore/"

    def test_ignore_unignore_raw_immutable_export_and_owner_scope(self):
        self.client.force_login(self.bob)
        self.assertEqual(self.client.post(self._url(1), {"ignore": True}, content_type="application/json").status_code, 404)
        self.client.force_login(self.alice)

        r = self.client.post(self._url(1), {"ignore": True}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["edited_text"], "alpha beta")
        self.assertEqual(body["raw_text"], "alpha false beta", "raw OCR must stay immutable!")
        self.assertTrue(body["regions"][1]["ignored"])

        d = self.client.get(f"/api/documents/{self.doc.id}/").json()
        self.assertEqual(d["combined_text"], "alpha beta")
        txt = self.client.get(f"/api/documents/{self.doc.id}/export/?as=txt")
        self.assertEqual(txt.content.decode(), "alpha beta")
        js = self.client.get(f"/api/documents/{self.doc.id}/export/?as=json").json()
        self.assertEqual(js["pages"][0]["text"], "alpha beta")
        pdf = self.client.get(f"/api/documents/{self.doc.id}/export/?as=pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))

        # Re-read ALL and auto LLM skip ignored region index 1.
        rr = self.client.post(f"/api/pages/{self.page.id}/reread-all/")
        self.assertEqual(rr.status_code, 202)
        self.assertEqual({it["index"] for it in rr.json()["jobs"]}, {0, 2})
        from documents.worker import enqueue_auto_llm_jobs
        self.page.refresh_from_db()
        auto_jobs = enqueue_auto_llm_jobs(self.page)
        self.assertNotIn(1, {j.payload["idx"] for j in auto_jobs})

        # Ignore remaining regions -> transcript empty, exports stay empty (not raw fallback).
        self.client.post(self._url(0), {"ignore": True}, content_type="application/json")
        self.client.post(self._url(2), {"ignore": True}, content_type="application/json")
        self.page.refresh_from_db()
        self.assertEqual(page_text(self.page), "")
        d = self.client.get(f"/api/documents/{self.doc.id}/").json()
        self.assertEqual(d["combined_text"], "")
        txt = self.client.get(f"/api/documents/{self.doc.id}/export/?as=txt")
        self.assertEqual(txt.content.decode(), "")

        # Restore raw -> clears ignored flags and restores full raw_text.
        restored = self.client.patch(f"/api/pages/{self.page.id}/restore/")
        self.assertEqual(restored.status_code, 200)
        rb = restored.json()
        self.assertEqual(rb["edited_text"], "alpha false beta")
        self.assertFalse(any(r.get("ignored") for r in rb["regions"]))


def page_text(p):
    return page_transcript_text(p)


class AdminLockdownTest(TestCase):
    def setUp(self):
        self.normal = User.objects.create_user(username="norm_u", password="UserPass-12345")
        self.staff = User.objects.create_user(
            username="staff_u", password="StaffPass-12345", is_staff=True, is_superuser=True
        )

    @override_settings(ADMIN_LOCKDOWN=False)
    def test_lockdown_off_keeps_standard_admin_redirect(self):
        r = self.client.get("/admin/")
        self.assertEqual(r.status_code, 302)

    @override_settings(ADMIN_LOCKDOWN=True)
    def test_lockdown_on_hides_admin_from_public_and_non_staff(self):
        self.assertEqual(self.client.get("/admin/").status_code, 404)
        self.assertEqual(self.client.get("/admin", follow=True).status_code, 404)
        self.assertEqual(self.client.get("/admin/login/").status_code, 404)

        self.client.force_login(self.normal)
        self.assertEqual(self.client.get("/admin/").status_code, 404)

        # Staff logs in through main site login API -> /admin works directly with session.
        self.client.post("/api/logout/")
        lr = self.client.post(
            "/api/login/", {"username": "staff_u", "password": "StaffPass-12345"},
            content_type="application/json",
        )
        self.assertEqual(lr.status_code, 200)
        ar = self.client.get("/admin/")
        self.assertEqual(ar.status_code, 200)

    @override_settings(
        ADMIN_LOCKDOWN=True,
        ADMIN_ALLOWED_IPS="203.0.113.10",
        REST_FRAMEWORK={**settings.REST_FRAMEWORK, "NUM_PROXIES": 2},
    )
    def test_ip_allowlist_and_spoof_protection(self):
        self.client.force_login(self.staff)
        # Wrong client IP at xff[-2] -> 404.
        r1 = self.client.get("/admin/", HTTP_X_FORWARDED_FOR="198.51.100.5, 172.18.0.2")
        self.assertEqual(r1.status_code, 404)
        # Allowed IP -> 200.
        r2 = self.client.get("/admin/", HTTP_X_FORWARDED_FOR="203.0.113.10, 172.18.0.2")
        self.assertEqual(r2.status_code, 200)
        # Spoof attempt prepending fake IP cannot shift xff[-num_proxies] -> 404.
        r3 = self.client.get(
            "/admin/", HTTP_X_FORWARDED_FOR="203.0.113.10, 198.51.100.99, 172.18.0.2"
        )
        self.assertEqual(r3.status_code, 404)
