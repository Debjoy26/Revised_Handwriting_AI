"""Checksum-verified Hunspell dictionaries for web spelling assistance.

The standard SCOWL-derived English dictionaries are bundled beside this module
so the backend Docker image is self-contained. The common US list is retained
only for passphrase generation, not for spelling or suggestion ranking.
"""
import hashlib
import threading
import unicodedata
from functools import lru_cache
from pathlib import Path

from spylls.hunspell import Dictionary

DICT_DIR = Path(__file__).resolve().parent / "dictionaries"
VARIANTS = ("en-US", "en-GB", "en-CA")
STEMS = {"en-US": "en_US", "en-GB": "en_GB-ise", "en-CA": "en_CA"}
VERSION = "2026.02.25"

_lock = threading.RLock()
_cache: dict = {}
_verified = False


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify() -> None:
    global _verified
    if _verified:
        return
    sums_path = DICT_DIR / "SHA256SUMS"
    want = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            want[parts[-1]] = parts[0]
    if not want:
        raise RuntimeError("spelling dictionary checksum manifest is empty")
    for name, digest in want.items():
        p = DICT_DIR / name
        if not p.is_file() or _sha256(p) != digest.lower():
            raise RuntimeError(f"spelling dictionary {name} missing or altered")
    _verified = True


def _load_common() -> set:
    with open(DICT_DIR / "en-US.common.txt", encoding="utf-8") as f:
        return {line.strip().lower() for line in f if line.strip()}


def get_variant(variant: str):
    if variant not in VARIANTS:
        raise ValueError(f"unsupported variant: {variant}")
    with _lock:
        if variant not in _cache:
            _verify()
            stem = STEMS[variant]
            dictionary = Dictionary.from_files(str(DICT_DIR / stem))
            with open(DICT_DIR / f"{stem}.dic", encoding="utf-8") as f:
                stems = int(f.readline().strip())
            _cache[variant] = {
                "dictionary": dictionary,
                "stems": stems,
                "common": _load_common() if variant == "en-US" else set(),
            }
        return _cache[variant]


def identity(variant: str) -> str:
    d = get_variant(variant)
    return f"Hunspell {STEMS[variant]}, SCOWL-derived English dictionaries {VERSION} ({d['stems']} stems)"


def _norm_lookup(token: str) -> str:
    return unicodedata.normalize("NFC", token.replace("\u2019", "'").replace("\u2018", "'"))


def is_title(s: str) -> bool:
    """Title case per first cased letter; apostrophes do not break the word."""
    seen_upper = False
    seen_cased = False
    for ch in s:
        if ch.isupper():
            if seen_cased:
                return False
            seen_upper = True
            seen_cased = True
        elif ch.islower():
            if not seen_cased:
                return False
            seen_cased = True
    return seen_upper


def known(token: str, variant: str) -> bool:
    """Hunspell lookup, including the dictionary's case and affix rules."""
    return bool(get_variant(variant)["dictionary"].lookup(_norm_lookup(token)))


@lru_cache(maxsize=2048)
def _suggest_cached(norm: str, variant: str, limit: int) -> tuple:
    dictionary = get_variant(variant)["dictionary"]
    out = []
    seen = set()
    for candidate in dictionary.suggest(norm):
        if not candidate or candidate == norm or candidate in seen:
            continue
        seen.add(candidate)
        out.append(candidate)
        if len(out) >= limit:
            break
    return tuple(out)


def suggest(token: str, variant: str, max_n: int = 8) -> list:
    """Best-first Hunspell suggestions, bounded and without the input token."""
    limit = max(1, min(max_n, 20))
    return list(_suggest_cached(_norm_lookup(token), variant, limit))


def is_common(word: str, variant: str) -> bool:
    return word.lower() in get_variant(variant)["common"]
