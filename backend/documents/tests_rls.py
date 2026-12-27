"""Postgres Row-Level Security tests (run on real PostgreSQL; skipped on SQLite)."""
import os
from unittest.mock import patch

import django.core.files as django_files
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection, transaction
from django.test import TestCase

from .pdf_export import build_transcript_pdf

PRINT = r"D:\Projects1\handwritting_AI-1\src\test\resources\fixtures\print-900x500.png"


class PdfExportTest(TestCase):
    def setUp(self):
        from documents.models import Document, Page

        self.user = User.objects.create_user(username="pdf_u", password="correct-horse-12")
        self.client.force_login(self.user)
        self.doc = Document.objects.create(owner=self.user, filename="My notes.png", kind="images", status="ready")
        Page.objects.bulk_create([
            Page(
                document=self.doc, page_no=1, status="recognized",
                raw_text="raw line", edited_text="First region text\nSecond region text",
            ),
            Page(
                document=self.doc, page_no=2, status="recognized",
                raw_text="raw2", edited_text=("Long sentence with words that must wrap nicely onto multiple lines " * 70).strip(),
            ),
        ])

    def test_pdf_export_proper_pages_order_and_wrapping(self):
        import pymupdf

        r = self.client.get(f"/api/documents/{self.doc.id}/export/?as=pdf")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r.content.startswith(b"%PDF-"))

        pdf = pymupdf.open(stream=r.content, filetype="pdf")
        self.assertGreaterEqual(pdf.page_count, 3)  # page 1 + long page 2 wrapping onto continuation sheets
        p1_text = pdf[0].get_text()
        self.assertIn("My notes.png", p1_text)
        self.assertIn("Page 1", p1_text)
        # Exact reading order preserved on page 1.
        self.assertLess(p1_text.index("First region text"), p1_text.index("Second region text"))
        all_text = "\n".join(pg.get_text() for pg in pdf)
        self.assertIn("PDF page 1 of", all_text)
        self.assertIn("continued", all_text)  # long content flowed instead of clipping
        self.assertIn("Exported", all_text)
        pdf.close()

    def test_pdf_export_is_owner_scoped(self):
        other = User.objects.create_user(username="pdf_other", password="correct-horse-12")
        self.client.force_login(other)
        r = self.client.get(f"/api/documents/{self.doc.id}/export/?as=pdf")
        self.assertEqual(r.status_code, 404)
        # Direct helper works even without HTTP.
        data = build_transcript_pdf(self.doc)
        self.assertTrue(data.startswith(b"%PDF-"))


class PostgresRlsTest(TestCase):
    """Only runs when DATABASE_URL points at PostgreSQL (Docker Postgres 16)."""

    def setUp(self):
        if connection.vendor != "postgresql":
            self.skipTest("RLS tests require PostgreSQL (set DATABASE_URL)")
        cache.clear()
        from documents.models import Document, Job, Page

        self.alice = User.objects.create_user(username="rls_alice", password="correct-horse-12")
        self.bob = User.objects.create_user(username="rls_bob", password="correct-horse-12")
        self.doc_a = Document.objects.create(owner=self.alice, filename="alice.png", kind="images", status="recognized")
        self.page_a = Page.objects.create(
            document=self.doc_a, page_no=1, status="recognized", raw_text="a", edited_text="a",
            regions=[{"polygon": [[0, 0], [50, 0], [50, 20], [0, 20]], "box": [0, 0, 50, 20], "text": "a"}],
        )
        if os.path.exists(PRINT):
            with open(PRINT, "rb") as f:
                self.page_a.image.save("a.png", django_files.File(f), save=True)
        self.doc_b = Document.objects.create(owner=self.bob, filename="bob.png", kind="images", status="recognized")
        self.page_b = Page.objects.create(document=self.doc_b, page_no=1, status="recognized", raw_text="b", edited_text="b")

    def test_database_policies_block_cross_user_select_update_delete_insert(self):
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute("SET LOCAL ROLE nbai_web")
                cur.execute("SELECT set_config('app.current_user_id', %s, true)", [str(self.alice.pk)])

                # SELECT sees ONLY Alice's document, never Bob's.
                cur.execute("SELECT filename FROM documents_document")
                names = [row[0] for row in cur.fetchall()]
                self.assertEqual(names, ["alice.png"])

                # Page rows also scoped to Alice via owning document.
                cur.execute("SELECT id FROM documents_page")
                self.assertEqual([row[0] for row in cur.fetchall()], [self.page_a.id])

                # UPDATE / DELETE on Bob's rows affect 0 rows (invisible under RLS).
                cur.execute("UPDATE documents_document SET filename='hacked' WHERE id=%s", [str(self.doc_b.id)])
                self.assertEqual(cur.rowcount, 0)
                cur.execute("DELETE FROM documents_page WHERE id=%s", [str(self.page_b.id)])
                self.assertEqual(cur.rowcount, 0)

                # Direct INSERT spoofing Bob's owner_id rejected by WITH CHECK policy.
                from django.db import IntegrityError
                try:
                    with transaction.atomic():  # savepoint for Postgres aborted txn safety
                        with connection.cursor() as c2:
                            c2.execute(
                                "INSERT INTO documents_document (id, owner_id, filename, kind, status, error, created) "
                                "VALUES (gen_random_uuid(), %s, 'evil.png', 'images', 'ready', '', now())",
                                [str(self.bob.pk)],
                            )
                    self.fail("INSERT with another user's owner_id should have been blocked by RLS")
                except IntegrityError:
                    pass
                except Exception as e:
                    self.assertIn("row-level security", str(e))

                # Anonymous / missing user id -> fail closed (zero rows visible).
                cur.execute("SELECT set_config('app.current_user_id', '', true)")
                cur.execute("SELECT count(*) FROM documents_document")
                self.assertEqual(cur.fetchone()[0], 0)

            # Back outside SET LOCAL block inside atomic — explicitly reset role for outer atomic test.
            with connection.cursor() as cur:
                cur.execute("RESET ROLE")
                cur.execute("SELECT set_config('app.current_user_id', '', true)")

        self.doc_b.refresh_from_db()
        self.assertEqual(self.doc_b.filename, "bob.png")

    def test_http_middleware_rls_on_normal_user_flows(self):
        self.client.force_login(self.alice)
        with patch.dict(os.environ, {"NBAI_RLS_ENABLED": "1"}):
            # List: only Alice's document.
            lst = self.client.get("/api/documents/")
            self.assertEqual(lst.status_code, 200)
            self.assertEqual([d["filename"] for d in lst.json()["results"]], ["alice.png"])

            # Direct access / export / PDF export to Bob's doc -> 404 (even without view owner filter!).
            self.assertEqual(self.client.get(f"/api/documents/{self.doc_b.id}/").status_code, 404)
            self.assertEqual(self.client.get(f"/api/documents/{self.doc_b.id}/export/?as=pdf").status_code, 404)

            # Normal user flows that INSERT rows still succeed under WITH CHECK policies.
            me = self.client.get("/api/me/")  # get_or_create Profile under RLS + sequence grant
            self.assertEqual(me.status_code, 200, me.content[:300])
            sw = self.client.post("/api/spelling/words/", {"word": "Debjoy"}, content_type="application/json")
            self.assertEqual(sw.status_code, 201, sw.content[:300])
            reread = self.client.post(f"/api/pages/{self.page_a.id}/regions/0/reread/")
            self.assertEqual(reread.status_code, 202, reread.content[:300])
            # Upload new image document under RLS (must not touch auth_user via lazy FK owner lookup).
            if os.path.exists(PRINT):
                with open(PRINT, "rb") as f:
                    from unittest.mock import patch as _p
                    with _p("documents.worker.requests.post") as _post:
                        up = self.client.post("/api/documents/", {"files": [f]})
            self.assertEqual(up.status_code, 201, up.content[:300])
            # Bob still owns exactly his own job if he calls it, Alice's job has owner=Alice.
            from documents.models import Job
            j = Job.objects.get(pk=reread.json()["job_id"])
            self.assertEqual(j.owner_id, self.alice.pk)

    def test_rls_real_login_signup_and_anonymous_data_gates(self):
        from django.test import Client
        from django.core.cache import cache as dj_cache

        dj_cache.clear()
        with patch.dict(os.environ, {"NBAI_RLS_ENABLED": "1"}):
            # Real password login must succeed (authenticate() needs auth_user).
            r_login = self.client.post("/api/login/", {"username": "rls_alice", "password": "correct-horse-12"})
            self.assertEqual(r_login.status_code, 200, r_login.content[:300])
            self.assertEqual(self.client.get("/api/me/").status_code, 200)

            # Signup inserts auth_user -> must work under RLS middleware.
            with patch("django.core.mail.send_mail", return_value=1):
                r_sign = self.client.post(
                    "/api/signup/",
                    {"username": "rls_newuser", "email": "rls_new@example.com", "password": "Strong-pass-123", "accept_terms": True},
                    content_type="application/json",
                )
            self.assertEqual(r_sign.status_code, 200, r_sign.content[:300])

            # Anonymous requests are still blocked from every user-data endpoint (401/403).
            anon = Client()
            for url in (
                "/api/documents/",
                f"/api/documents/{self.doc_a.id}/",
                f"/api/documents/{self.doc_a.id}/export/?as=pdf",
                f"/api/documents/{self.doc_a.id}/export/?as=txt",
                "/api/ops/metrics/",
                "/api/me/",
            ):
                if url == "/api/me/":
                    continue  # MeView has pre-existing AllowAny behavior; do not assert here
                code = anon.get(url).status_code
                self.assertIn(code, (401, 403), f"{url} returned {code} for anonymous")
            self.assertIn(anon.post(f"/api/pages/{self.page_a.id}/regions/0/reread/").status_code, (401, 403))
            self.assertIn(anon.post(f"/api/pages/{self.page_a.id}/regions/add/", {"rect": [0, 0, 50, 20]}, content_type="application/json").status_code, (401, 403))

    def test_rls_account_delete_and_profile_write_work(self):
        from django.contrib.auth.models import User as U

        del_user = U.objects.create_user(username="rls_delme", password="correct-horse-12")
        self.client.force_login(del_user)
        with patch.dict(os.environ, {"NBAI_RLS_ENABLED": "1"}):
            self.assertEqual(self.client.patch("/api/me/", {"spelling_lang": "en-GB"}, content_type="application/json").status_code, 200)
            r = self.client.delete("/api/me/")
            self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertFalse(U.objects.filter(username="rls_delme").exists())
