"""Accounts tests: signup/login/me/prefs."""
from django.contrib.auth.models import User
from django.test import TestCase


class AuthTest(TestCase):
    def test_signup_login_me(self):
        r = self.client.post("/api/signup/", {"username": "u1", "password": "correct-horse-12"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(User.objects.filter(username="u1").count(), 1)
        self.client.logout()
        r = self.client.post("/api/login/", {"username": "u1", "password": "wrong"})
        self.assertEqual(r.status_code, 401)
        r = self.client.post("/api/login/", {"username": "u1", "password": "correct-horse-12"})
        self.assertEqual(r.status_code, 200)
        me = self.client.get("/api/me/").json()
        self.assertEqual((me["username"], me["spelling_lang"], me["spelling_enabled"]), ("u1", "en-US", True))

    def test_signup_duplicate_and_short_password(self):
        self.client.post("/api/signup/", {"username": "u2", "password": "correct-horse-12"})
        r = self.client.post("/api/signup/", {"username": "u2", "password": "correct-horse-12"})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/signup/", {"username": "u3", "password": "short"})
        self.assertEqual(r.status_code, 400)
