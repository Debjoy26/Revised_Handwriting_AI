"""Accounts tests: signup/login/me/prefs + password reset."""
import re

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings

AUTH_RATES = {"DEFAULT_THROTTLE_CLASSES": ["config.throttling.WriteThrottle"], "DEFAULT_THROTTLE_RATES": {"auth": "100/min", "uploads": "60/hour"}}


class AuthTest(TestCase):
    @override_settings(REST_FRAMEWORK=AUTH_RATES)
    def test_signup_login_me(self):
        r = self.client.post("/api/signup/", {"username": "u1", "email": "u1@example.com", "password": "correct-horse-12", "accept_terms": True})
        self.assertEqual(r.status_code, 200, r.content[:200])
        self.assertEqual(User.objects.filter(username="u1").count(), 1)
        self.client.logout()
        r = self.client.post("/api/login/", {"username": "u1", "password": "wrong"})
        self.assertEqual(r.status_code, 401)
        r = self.client.post("/api/login/", {"username": "u1", "password": "correct-horse-12", "accept_terms": True})
        self.assertEqual(r.status_code, 200)
        me = self.client.get("/api/me/").json()
        self.assertEqual((me["username"], me["spelling_lang"], me["spelling_enabled"]), ("u1", "en-US", True))

    @override_settings(REST_FRAMEWORK=AUTH_RATES)
    def test_signup_duplicate_and_short_password(self):
        self.client.post("/api/signup/", {"username": "u2", "email": "u2@example.com", "password": "correct-horse-12", "accept_terms": True})
        r = self.client.post("/api/signup/", {"username": "u2", "email": "u2b@example.com", "password": "correct-horse-12", "accept_terms": True})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/signup/", {"username": "u2c", "email": "u2@example.com", "password": "correct-horse-12", "accept_terms": True})
        self.assertEqual(r.status_code, 400)  # email already registered
        r = self.client.post("/api/signup/", {"username": "u3", "email": "u3@example.com", "password": "short", "accept_terms": True})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/signup/", {"username": "u4", "email": "u4@example.com", "password": "password123", "accept_terms": True})
        self.assertEqual(r.status_code, 400)  # common password

    @override_settings(REST_FRAMEWORK=AUTH_RATES)
    def test_password_strength_levels(self):
        # 8 lowercase only -> Weak, rejected
        r = self.client.post("/api/signup/", {"username": "s1", "email": "s1@example.com", "password": "abcdefgh", "accept_terms": True})
        self.assertEqual(r.status_code, 400)
        # 9 chars, 3 classes -> Fair, still rejected
        r = self.client.post("/api/signup/", {"username": "s2", "email": "s2@example.com", "password": "Abcdefgh1", "accept_terms": True})
        self.assertEqual(r.status_code, 400)
        # 13 chars, 3 classes -> Good, accepted
        r = self.client.post("/api/signup/", {"username": "s3", "email": "s3@example.com", "password": "Good-horse-99", "accept_terms": True})
        self.assertEqual(r.status_code, 200, r.content[:200])

    @override_settings(REST_FRAMEWORK=AUTH_RATES)
    def test_terms_required(self):
        r = self.client.post("/api/signup/", {"username": "nt", "email": "nt@example.com", "password": "Good-horse-99"})
        self.assertEqual(r.status_code, 400)  # accept_terms missing
        r = self.client.post("/api/signup/", {"username": "nt", "email": "nt@example.com", "password": "Good-horse-99", "accept_terms": False})
        self.assertEqual(r.status_code, 400)  # explicitly declined
        r = self.client.post("/api/signup/", {"username": "nt", "email": "nt@example.com", "password": "Good-horse-99", "accept_terms": True})
        self.assertEqual(r.status_code, 200, r.content[:200])
        from django.contrib.auth.models import User
        u = User.objects.get(username="nt")
        self.assertIsNotNone(u.profile.terms_accepted_at)


        self.client.post("/api/signup/", {"username": "rr", "email": "rr@example.com", "password": "correct-horse-12", "accept_terms": True})
        self.client.logout()
        # unknown email: still 200, no email sent (no account enumeration)
        r = self.client.post("/api/password/reset/", {"email": "nobody@example.com"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        # known email: link mailed
        r = self.client.post("/api/password/reset/", {"email": "rr@example.com"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        m = re.search(r"#/reset\?uid=(\S+)&token=(\S+)", mail.outbox[0].body)
        self.assertIsNotNone(m, mail.outbox[0].body)
        uid, token = m.group(1), m.group(2)
        # bad link rejected
        r = self.client.post("/api/password/reset/confirm/", {"uid": uid, "token": "bad", "new_password": "brand-new-horse-34"})
        self.assertEqual(r.status_code, 400)
        # weak password rejected
        r = self.client.post("/api/password/reset/confirm/", {"uid": uid, "token": token, "new_password": "short"})
        self.assertEqual(r.status_code, 400)
        # good reset works once, then token is spent
        r = self.client.post("/api/password/reset/confirm/", {"uid": uid, "token": token, "new_password": "brand-new-horse-34"})
        self.assertEqual(r.status_code, 200, r.content[:200])
        r = self.client.post("/api/password/reset/confirm/", {"uid": uid, "token": token, "new_password": "another-horse-56"})
        self.assertEqual(r.status_code, 400)
        # login with the new password
        r = self.client.post("/api/login/", {"username": "rr", "password": "brand-new-horse-34"})
        self.assertEqual(r.status_code, 200)

    def test_passphrase_suggestion_is_strong(self):
        from accounts.validators import MIN_SCORE, score
        r = self.client.get("/api/password/suggest/")
        self.assertEqual(r.status_code, 200)
        phrase = r.json()["passphrase"]
        self.assertGreaterEqual(score(phrase), MIN_SCORE)
        self.assertRegex(phrase, r"^[a-z]+-[a-z]+-[a-z]+-\d{2}$")

    @override_settings(REST_FRAMEWORK=AUTH_RATES)
    def test_remember_me(self):
        import json

        self.client.post("/api/signup/", {"username": "rm", "email": "rm@example.com", "password": "Good-horse-99", "accept_terms": True})
        self.client.logout()
        # NOTE: JSON body — multipart would turn False into the string "False".
        self.client.post("/api/login/", json.dumps({"username": "rm", "password": "Good-horse-99", "remember": False}),
                         content_type="application/json")
        self.assertTrue(self.client.session.get_expire_at_browser_close())
        self.client.logout()
        self.client.post("/api/login/", json.dumps({"username": "rm", "password": "Good-horse-99", "remember": True}),
                         content_type="application/json")
        self.assertFalse(self.client.session.get_expire_at_browser_close())

    @override_settings(REST_FRAMEWORK=AUTH_RATES)
    def test_account_deletion_wipes_everything(self):
        from unittest.mock import patch
        from documents import worker as _worker
        from documents.models import Document
        from spelling.models import PersonalWord

        self.client.post("/api/signup/", {"username": "bye", "email": "bye@example.com", "password": "Good-horse-99", "accept_terms": True})
        user = User.objects.get(username="bye")
        PersonalWord.objects.create(user=user, word="Debjoy")
        with patch("documents.views.enqueue_document", side_effect=_worker._run_locked), patch(
            "documents.worker.requests.post"
        ) as post:
            from documents.tests import mock_ocr_ok
            post.side_effect = mock_ocr_ok
            import pathlib
            fx = pathlib.Path(__file__).resolve().parent.parent.parent / "src" / "test" / "resources" / "fixtures" / "print-900x500.png"
            with open(fx, "rb") as f:
                self.assertEqual(self.client.post("/api/documents/", {"files": f}).status_code, 201)
        self.assertEqual(Document.objects.filter(owner=user).count(), 1)
        self.assertEqual(self.client.delete("/api/me/").status_code, 200)
        self.assertFalse(User.objects.filter(username="bye").exists())
        self.assertFalse(Document.objects.filter(owner_id=user.pk).exists())
        self.assertFalse(PersonalWord.objects.filter(user_id=user.pk).exists())
        r = self.client.post("/api/login/", {"username": "bye", "password": "Good-horse-99", "accept_terms": True})
        self.assertEqual(r.status_code, 401)
