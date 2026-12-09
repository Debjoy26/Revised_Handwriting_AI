"""Accounts tests: signup + email verification, login gate, reset flow, prefs."""
import re

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings

AUTH_RATES = {"DEFAULT_THROTTLE_CLASSES": ["config.throttling.WriteThrottle"], "DEFAULT_THROTTLE_RATES": {"auth": "100/min", "uploads": "60/hour"}}


class AuthTest(TestCase):
    def _signup(self, username, email="x@example.com", password="correct-horse-12", **kw):
        body = {"username": username, "email": email, "password": password, "accept_terms": True}
        body.update(kw)
        return self.client.post("/api/signup/", body)

    def _verify_latest(self):
        m = re.search(r"#/verify\?uid=(\S+)&token=(\S+)", mail.outbox[-1].body)
        assert m, mail.outbox[-1].body if mail.outbox else "no email sent"
        return self.client.post("/api/verify-email/", {"uid": m.group(1), "token": m.group(2)})

    @override_settings(REST_FRAMEWORK=AUTH_RATES)
    def test_signup_login_me(self):
        r = self._signup("u1", "u1@example.com")
        self.assertEqual(r.status_code, 200, r.content[:200])
        self.assertEqual(User.objects.filter(username="u1").count(), 1)
        # inactive until the email link is used
        self.assertFalse(User.objects.get(username="u1").is_active)
        self.assertEqual(len(mail.outbox), 1)
        # login blocked before verification (403, not 401: credentials are right)
        r = self.client.post("/api/login/", {"username": "u1", "password": "correct-horse-12"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json().get("code"), "unverified")
        # verify, then login works
        self.assertEqual(self._verify_latest().status_code, 200)
        self.assertTrue(User.objects.get(username="u1").is_active)
        r = self.client.post("/api/login/", {"username": "u1", "password": "wrong"})
        self.assertEqual(r.status_code, 401)
        r = self.client.post("/api/login/", {"username": "u1", "password": "correct-horse-12"})
        self.assertEqual(r.status_code, 200)
        me = self.client.get("/api/me/").json()
        self.assertEqual((me["username"], me["spelling_lang"], me["spelling_enabled"]), ("u1", "en-US", True))
        # bad/used verify link rejected
        r = self.client.post("/api/verify-email/", {"uid": "x", "token": "y"})
        self.assertEqual(r.status_code, 400)

    @override_settings(REST_FRAMEWORK=AUTH_RATES)
    def test_signup_duplicate_and_short_password(self):
        self._signup("u2", "u2@example.com")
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
        u = User.objects.get(username="nt")
        self.assertIsNotNone(u.profile.terms_accepted_at)

    @override_settings(REST_FRAMEWORK=AUTH_RATES)
    def test_password_reset_flow(self):
        self._signup("rr", "rr@example.com")
        self._verify_latest()
        self.client.logout()
        # unknown email: still 200, no email sent (no account enumeration)
        r = self.client.post("/api/password/reset/", {"email": "nobody@example.com"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)  # only the signup email
        # known email: link mailed
        r = self.client.post("/api/password/reset/", {"email": "rr@example.com"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(mail.outbox), 2)
        m = re.search(r"#/reset\?uid=(\S+)&token=(\S+)", mail.outbox[-1].body)
        self.assertIsNotNone(m, mail.outbox[-1].body)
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
        # verify and reset tokens are not interchangeable
        r = self.client.post("/api/verify-email/", {"uid": uid, "token": token})
        self.assertEqual(r.status_code, 400)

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

        self._signup("rm", "rm@example.com", "Good-horse-99")
        self._verify_latest()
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

        self._signup("bye", "bye@example.com", "Good-horse-99")
        self._verify_latest()
        self.assertEqual(self.client.post("/api/login/", {"username": "bye", "password": "Good-horse-99"}).status_code, 200)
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

    @override_settings(REST_FRAMEWORK=AUTH_RATES)
    def test_resend_verification(self):
        self._signup("rs", "rs@example.com")
        n = len(mail.outbox)
        self.assertEqual(self.client.post("/api/verify-email/resend/", {"email": "rs@example.com"}).status_code, 200)
        self.assertEqual(len(mail.outbox), n + 1)
        # unknown email: still 200, nothing sent
        self.assertEqual(self.client.post("/api/verify-email/resend/", {"email": "nobody@example.com"}).status_code, 200)
        self.assertEqual(len(mail.outbox), n + 1)
        # already verified: no new mail
        self._verify_latest()
        self.client.post("/api/verify-email/resend/", {"email": "rs@example.com"})
        self.assertEqual(len(mail.outbox), n + 1)
