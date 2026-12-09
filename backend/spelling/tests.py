"""Spelling backend tests: no external services needed."""
import io

from django.contrib.auth.models import User
from django.test import TestCase

from . import textscan, words
from .models import PersonalWord


class WordsTest(TestCase):
    def test_identity_counts(self):
        ident = words.identity("en-US")
        self.assertIn("104334 words", ident)
        self.assertIn("SCOWL 2020.12.07", ident)

    def test_case_rules(self):
        self.assertTrue(words.known("hello", "en-US"))
        self.assertTrue(words.known("Hello", "en-US"))
        self.assertTrue(words.known("LONDON", "en-US"))
        self.assertFalse(words.known("helloo", "en-US"))
        self.assertFalse(words.known("london", "en-GB"))  # proper noun needs Title/lower entry only
        self.assertTrue(words.known("colour", "en-GB"))
        self.assertFalse(words.known("color", "en-GB"))

    def test_bad_variant(self):
        with self.assertRaises(ValueError):
            words.get_variant("en-AU")


class ScanTest(TestCase):
    def test_clean_sentence(self):
        r = textscan.check("Hello world, this is a simple test.", "en-US")
        self.assertEqual(r["issues"], [])
        self.assertGreater(r["tokensChecked"], 0)

    def test_variant_colour(self):
        self.assertEqual(len(textscan.check("colour", "en-GB")["issues"]), 0)
        issues = textscan.check("colour", "en-US")["issues"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["token"], "colour")

    def test_real_word_errors_ignored(self):
        self.assertEqual(textscan.check("I come form London", "en-US")["issues"], [])

    def test_skips(self):
        r = textscan.check("a b iPhone http://x.test y@z.com a+b mc2 end.Next", "en-US")
        self.assertEqual(r["issues"], [])
        self.assertGreater(r["tokensSkipped"], 5)

    def test_skips_paths(self):
        r = textscan.check(r"open C:\docs\file.txt then \\srv\share and ~/notes/x plus /abs/path", "en-US")
        self.assertEqual(r["issues"], [], r["issues"])

    def test_capitalized_kind(self):
        issues = textscan.check("Debjoy", "en-US")["issues"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["kind"], "UNKNOWN_CAPITALIZED")

    def test_utf16_ranges_with_emoji(self):
        text = "hi \U0001F600 teh"
        r = textscan.check(text, "en-US")
        self.assertEqual(len(r["issues"]), 1)
        it = r["issues"][0]
        self.assertEqual(text.encode("utf-16-le")[it["start"] * 2:it["end"] * 2].decode("utf-16-le"), "teh")

    def test_limits(self):
        with self.assertRaises(ValueError):
            textscan.check("x" * (textscan.MAX_TEXT + 1), "en-US")
        r = textscan.check("zxqv " * 2000, "en-US")
        self.assertTrue(r["truncated"])
        self.assertLessEqual(len(r["issues"]), textscan.MAX_ISSUES)

    def test_personal_and_possessive(self):
        self.assertEqual(textscan.check("Debjoy's", "en-US", {"Debjoy"})["issues"], [])
        self.assertEqual(len(textscan.check("mother-in-law", "en-US")["issues"]), 0)


class SuggestTest(TestCase):
    def test_top1(self):
        for bad, good in (("recieve", "receive"), ("wich", "which"), ("teh", "the"), ("dont", "don't")):
            self.assertIn(good, textscan.suggest(bad, "en-US"))

    def test_title_with_apostrophe_is_title_case(self):
        # Python's str.istitle() is False for "What's"/"Don't"; ours must not be.
        self.assertTrue(words.is_title("What's"))
        self.assertTrue(words.is_title("Don't"))
        self.assertFalse(words.is_title("O'Brien"))
        self.assertTrue(words.known("What's", "en-US"))
        self.assertTrue(words.known("Don't", "en-US"))
        self.assertEqual(textscan.check("Don't worry", "en-US")["issues"], [])
        self.assertEqual(textscan.check("O'Brien", "en-US")["issues"], [])

    def test_cross_initial_single_edit(self):
        # "else" is edit-distance 1 from "alse" but starts with another letter:
        # the old same-first-letter prefilter could never propose it.
        self.assertIn("else", textscan.suggest("alse", "en-US")[:8])

    def test_no_segmentation(self):
        # Merged words split into known words, possessive-aware.
        self.assertEqual(textscan.suggest("Whatsyour", "en-US")[:2], ["What's your", "Whats your"])
        self.assertEqual(textscan.suggest("helloworld", "en-US")[:1], ["hello world"])

    def test_bounded(self):
        self.assertLessEqual(len(textscan.suggest("recieve", "en-US", max_n=3)), 3)


class PersonalApiTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="w", password="correct-horse-12")
        self.client.force_login(self.user)

    def test_roundtrip(self):
        self.assertEqual(self.client.get("/api/spelling/words/").json(), {"words": []})
        r = self.client.post("/api/spelling/words/", {"word": "Debjoy"}, content_type="application/json")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(
            self.client.post("/api/spelling/check/", {"text": "Debjoy", "language": "en-US"}, content_type="application/json").json()["issues"],
            [],
        )
        self.assertEqual(self.client.delete("/api/spelling/words/", {"word": "Debjoy"}, content_type="application/json").status_code, 200)
        self.assertEqual(len(self.client.post("/api/spelling/check/", {"text": "Debjoy", "language": "en-US"}, content_type="application/json").json()["issues"]), 1)

    def test_invalid_word(self):
        r = self.client.post("/api/spelling/words/", {"word": "x"}, content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_prefs(self):
        r = self.client.get("/api/me/")
        self.assertEqual((r.json()["spelling_lang"], r.json()["spelling_enabled"]), ("en-US", True))
        r = self.client.patch("/api/me/", {"spelling_lang": "en-GB"}, content_type="application/json")
        self.assertEqual(r.json()["spelling_lang"], "en-GB")
        r = self.client.patch("/api/me/", {"spelling_lang": "xx"}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
