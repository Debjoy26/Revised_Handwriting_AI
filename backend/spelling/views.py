"""Spelling assistance API: suggestion-first, never auto-replaces.

POST /api/spelling/check/ {text, language} -> issues with UTF-16 ranges.
POST /api/spelling/region/ {text, language, max} -> issues, each with suggestions.
GET  /api/spelling/suggest/?token=&language=&max= -> ranked suggestions.
GET/POST/DELETE /api/spelling/words/ -> personal dictionary (per user).
"""
import unicodedata

from rest_framework import generics, permissions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from . import textscan, words
from .models import PersonalWord


def _personal_cache_key(user) -> str:
    return f"personal_words:{user.pk}"


def _personal(user) -> set:
    """Personal dictionary cached in shared Redis per user (prod only; DB in dev/tests)."""
    from django.conf import settings
    from django.core.cache import cache

    backend = settings.CACHES["default"].get("BACKEND", "")
    if "redis" not in backend.lower() and "resilientrediscache" not in backend.lower():
        return set(PersonalWord.objects.filter(user=user).values_list("word", flat=True))
    key = _personal_cache_key(user)
    cached = cache.get(key)
    if cached is not None:
        return set(cached)
    words_set = set(PersonalWord.objects.filter(user=user).values_list("word", flat=True))
    cache.set(key, list(words_set), 300)
    return words_set


class CheckView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        text = request.data.get("text", "")
        language = request.data.get("language", "en-US")
        if language not in words.VARIANTS:
            return Response({"detail": "unsupported variant"}, status=400)
        if not isinstance(text, str):
            return Response({"detail": "text must be a string"}, status=400)
        try:
            result = textscan.check(text, language, _personal(request.user))
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        result["identity"] = words.identity(language)
        return Response(result)


class RegionCheckView(APIView):
    """Check one OCR region and include suggestions for every flagged word."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_scope = "spelling"

    def post(self, request):
        text = request.data.get("text", "")
        language = request.data.get("language", "en-US")
        if language not in words.VARIANTS:
            return Response({"detail": "unsupported variant"}, status=400)
        if not isinstance(text, str):
            return Response({"detail": "text must be a string"}, status=400)
        try:
            max_n = max(1, min(int(request.data.get("max", 8)), 20))
        except (TypeError, ValueError):
            return Response({"detail": "bad max"}, status=400)
        try:
            personal = _personal(request.user)
            result = textscan.check(text, language, personal)
            for issue in result["issues"]:
                issue["suggestions"] = textscan.suggest(issue["token"], language, max_n)
            result["words"] = textscan.annotate(text, language, personal, max_n)["words"]
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        except RuntimeError:
            return Response({"detail": "spelling dictionary unavailable"}, status=503)
        result["identity"] = words.identity(language)
        return Response(result)


class SuggestView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from django.core.cache import cache

        token = request.query_params.get("token", "")
        language = request.query_params.get("language", "en-US")
        try:
            max_n = max(1, min(int(request.query_params.get("max", 8)), 20))
        except ValueError:
            return Response({"detail": "bad max"}, status=400)
        if language not in words.VARIANTS or not token:
            return Response({"detail": "token and supported language required"}, status=400)
        ckey = f"sugg:{language}:{max_n}:{token[:64].lower()}"
        sugg = cache.get(ckey)
        if sugg is None:
            sugg = textscan.suggest(token, language, max_n)
            cache.set(ckey, sugg, 600)
        return Response({"suggestions": sugg})


def _validate_word(raw: str) -> str:
    w = unicodedata.normalize("NFC", raw.strip().replace("\u2019", "'"))
    if not (2 <= len(w) <= 64):
        raise serializers.ValidationError("word must be 2-64 characters")
    import re
    if not re.fullmatch(r"[A-Za-z\u00C0-\u024F\u1E00-\u1EFF'’-]+", w):
        raise serializers.ValidationError("letters, apostrophes and hyphens only")
    if not re.search(r"[A-Za-z]{2,}", w.replace("'", "").replace("-", "")):
        raise serializers.ValidationError("at least two letters required")
    if w[:1] in "'-" or w[-1:] in "'-":
        raise serializers.ValidationError("no leading/trailing apostrophe or hyphen")
    return w


class WordsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response({"words": sorted(_personal(request.user))})

    def post(self, request):
        try:
            w = _validate_word(str(request.data.get("word", "")))
        except serializers.ValidationError as e:
            return Response({"detail": str(e)}, status=400)
        from django.core.cache import cache

        PersonalWord.objects.get_or_create(user=request.user, word=w)
        cache.delete(_personal_cache_key(request.user))
        from audit.models import log
        log(request, "word_added", w)
        return Response({"word": w}, status=201)

    def delete(self, request):
        try:
            w = _validate_word(str(request.data.get("word", "")))
        except serializers.ValidationError as e:
            return Response({"detail": str(e)}, status=400)
        from django.core.cache import cache

        PersonalWord.objects.filter(user=request.user, word=w).delete()
        cache.delete(_personal_cache_key(request.user))
        from audit.models import log
        log(request, "word_removed", w)
        return Response({"ok": True})
