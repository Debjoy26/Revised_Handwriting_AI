"""Spelling backend tests: no external services needed."""
import io
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase

from . import textscan, words
from .models import PersonalWord


class WordsTest(TestCase):
    def test_identity_counts(self):
        ident = words.identity("en-US")
        self.assertIn("47551 stems", ident)
        self.assertIn("SCOWL-derived English dictionaries 2026.02.25", ident)
        self.assertIn("Hunspell en_US", ident)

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
        self.assertEqual(textscan.suggest("Whatsyour", "en-US")[:1], ["What's your"])
        self.assertEqual(textscan.suggest("helloworld", "en-US")[:1], ["hello world"])

    def test_bounded(self):
        self.assertLessEqual(len(textscan.suggest("recieve", "en-US", max_n=3)), 3)


class DictionaryIntegrityTest(TestCase):
    def test_altered_dictionary_is_refused(self):
        words._cache.clear()
        words._suggest_cached.cache_clear()
        words._verified = False
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "en_US.aff").write_text("altered", encoding="utf-8")
            (root / "SHA256SUMS").write_text(
                "0000000000000000000000000000000000000000000000000000000000000000  en_US.aff\n",
                encoding="utf-8",
            )
            with mock.patch.object(words, "DICT_DIR", root):
                with self.assertRaisesRegex(RuntimeError, "missing or altered"):
                    words.get_variant("en-US")
        words._cache.clear()
        words._suggest_cached.cache_clear()
        words._verified = False


class RegionApiTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="region", password="correct-horse-12")
        self.client.force_login(self.user)

    def test_every_flagged_word_has_suggestions(self):
        r = self.client.post(
            "/api/spelling/region/",
            {"text": "teh recieve zxqv", "language": "en-US", "max": 5},
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        issues = r.json()["issues"]
        self.assertEqual([i["token"] for i in issues], ["teh", "recieve", "zxqv"])
        self.assertTrue(all("suggestions" in i and len(i["suggestions"]) <= 5 for i in issues))
        self.assertIn("the", issues[0]["suggestions"])
        self.assertIn("receive", issues[1]["suggestions"])
        self.assertEqual(issues[2]["suggestions"], [])
        self.assertIn("Hunspell en_US", r.json()["identity"])
        word_list = r.json()["words"]
        self.assertEqual([w["token"] for w in word_list], ["teh", "recieve", "zxqv"])
        self.assertTrue(all(w["status"] in ("known", "unknown", "skipped") for w in word_list))

    def test_region_lists_every_word_with_status(self):
        r = self.client.post(
            "/api/spelling/region/", {"text": "the quik fox", "language": "en-US"},
            content_type="application/json",
        )
        by = {w["token"]: w for w in r.json()["words"]}
        self.assertEqual(by["the"]["status"], "known")
        self.assertEqual(by["quik"]["status"], "unknown")
        self.assertIn("quick", by["quik"]["suggestions"])

    def test_region_uses_personal_dictionary(self):
        PersonalWord.objects.create(user=self.user, word="Debjoy")
        r = self.client.post(
            "/api/spelling/region/", {"text": "Debjoy teh", "language": "en-US"},
            content_type="application/json",
        )
        self.assertEqual([i["token"] for i in r.json()["issues"]], ["teh"])

    def test_region_validation_and_failure(self):
        self.assertEqual(self.client.post(
            "/api/spelling/region/", {"text": "teh", "language": "xx"}, content_type="application/json",
        ).status_code, 400)
        self.assertEqual(self.client.post(
            "/api/spelling/region/", {"text": "teh", "max": "bad"}, content_type="application/json",
        ).status_code, 400)
        with mock.patch("spelling.views.textscan.check", side_effect=RuntimeError("missing")):
            r = self.client.post(
                "/api/spelling/region/", {"text": "teh", "language": "en-US"}, content_type="application/json",
            )
        self.assertEqual(r.status_code, 503)

    def test_region_requires_authentication(self):
        self.client.logout()
        r = self.client.post(
            "/api/spelling/region/", {"text": "teh", "language": "en-US"}, content_type="application/json",
        )
        self.assertEqual(r.status_code, 403)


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

class OcrConfusionSuggestTest(TestCase):
    def test_case_fold_variant(self):
        # ITseLf is a real word buried under OCR case noise.
        self.assertIn("itself", textscan.suggest("ITseLf", "en-US")[:3])

    def test_confusion_substitution(self):
        # I/l swap inside an otherwise sound word.
        self.assertIn("hello", textscan.suggest("heIlo", "en-US")[:3])

    def test_rn_m_swap(self):
        self.assertIn("modern", textscan.suggest("moderm", "en-US")[:3])

    def test_garbage_gets_no_invented_words(self):
        # A token far from any dictionary word must not grow fake candidates:
        # the confusion layer only ever offers REAL dictionary words.
        from spelling import textscan as ts
        self.assertEqual(ts._ocr_variants("xqzjw", "en-US"), [])
