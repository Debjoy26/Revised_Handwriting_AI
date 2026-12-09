"""SCOWL word-list backend: checksum-verified lazy loading, no dependencies.

Source lists live in the Java module (single source of truth, byte-identical):
  spelling/src/main/resources/notebookai/spelling/dict/
Variants: en-US, en-GB, en-CA (+ -small tiers used only as a commonness rank).
"""
import hashlib
import threading
import unicodedata
from pathlib import Path

REPO_DICT = Path(__file__).resolve().parent.parent.parent / "spelling" / "src" / "main" / "resources" / "notebookai" / "spelling" / "dict"
VARIANTS = ("en-US", "en-GB", "en-CA")

_lock = threading.RLock()
_cache: dict = {}


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify() -> None:
    sums_path = REPO_DICT / "SHA256SUMS"
    want = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            want[parts[-1]] = parts[0]
    for name, digest in want.items():
        p = REPO_DICT / name
        if not p.is_file() or _sha256(p) != digest.lower():
            raise RuntimeError(f"spelling dictionary {name} missing or altered")


def _load_variant(variant: str):
    words: set = set()
    lower: set = set()
    lower_map: dict = {}
    for suffix in ("", ".common"):
        name = f"{variant}{suffix}.txt"
        with open(REPO_DICT / name, encoding="utf-8") as f:
            for line in f:
                w = line.strip()
                if not w:
                    continue
                words.add(w)
                low = w.lower()
                lower.add(low)
                lower_map.setdefault(low, w)
    common: set = set()
    with open(REPO_DICT / f"{variant}.common.txt", encoding="utf-8") as f:
        for line in f:
            w = line.strip()
            if w:
                common.add(w.lower())
    return {"words": words, "lower": lower, "lower_map": lower_map, "common": common}


def _norm_lookup(token: str) -> str:
    return unicodedata.normalize("NFC", token.replace("\u2019", "'").replace("\u2018", "'"))


def is_title(s: str) -> bool:
    """Title case per first cased letter: upper first, rest lower.

    Unlike str.istitle(), apostrophes don't break it ("What's", "Don't"
    are Title case here, matching the desktop Hunspell-style rule).
    """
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


def get_variant(variant: str):
    if variant not in VARIANTS:
        raise ValueError(f"unsupported variant: {variant}")
    with _lock:
        if variant not in _cache:
            _verify()
            _cache[variant] = _load_variant(variant)
        return _cache[variant]


def identity(variant: str) -> str:
    d = get_variant(variant)
    return f"bundled word list, SCOWL 2020.12.07 {variant} ({len(d['words'])} words, {len(d['common'])} in the common tier)"


def known(token: str, variant: str) -> bool:
    """Hunspell-style case handling over the bundled list (personal words: caller)."""
    d = get_variant(variant)
    t = _norm_lookup(token)
    low = t.lower()
    if t == low:
        return low in d["words"]  # lower-case token needs the lower-case entry
    if is_title(t) or (len(t) == 1 and t.isupper()):
        return t in d["words"] or low in d["words"]
    if t.isupper() and len(t) >= 4:
        return t in d["words"] or low in d["lower"]
    return t in d["words"]


def is_common(word: str, variant: str) -> bool:
    return word.lower() in get_variant(variant)["common"]
