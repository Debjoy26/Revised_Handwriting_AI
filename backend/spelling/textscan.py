"""Text scanning: token rules, check(), suggest(). Port of the spelling contract (docs/SPELLING.md §§6-8).

Ranges are UTF-16 code-unit offsets (what the EditDistance... what JS String and
Java use), converted from Python indices. Text is never normalized or rewritten;
lookup normalization (NFC, curly apostrophes, case folding) applies to copies.
"""
import re
import unicodedata

from . import words

MAX_TEXT = 300_000
MAX_ISSUES = 1000

_URL = re.compile(r"^(https?://|www\.)", re.IGNORECASE)
_URL_SPAN = re.compile(r"(https?://\S+|www\.[^\s]+)")
_EMAIL = re.compile(r"^\S+@\S+\.\S+$")
_EMAIL_SPAN = re.compile(r"\S+@\S+\.\S+")
# Whole-path spans (the tokenizer would otherwise split them into flaggable
# fragments like "C" or "docs"): Windows drive/UNC + Unix absolute/home/~/./.
_PATH_SPAN = re.compile(r"[A-Za-z]:[\\/][^\s]*|\\\\[^\s]*|(?<![\w])(~?/[^\s]*|\./[^\s]*)")
_PATH = re.compile(r"^(~?/|~/|\./|[A-Za-z]:[\\/]|\\\\|[A-Za-z]:[^\\/])")
_DOTTED = re.compile(r"^[a-z0-9]+(\.[a-z0-9]+)+$")
_DIGIT = re.compile(r"[0-9]")


def _is_letter(ch: str) -> bool:
    return unicodedata.category(ch).startswith("L")


def _is_mark(ch: str) -> bool:
    return unicodedata.category(ch).startswith("M")


def utf16_len(s: str) -> int:
    return sum(2 if ord(c) > 0xFFFF else 1 for c in s)


def utf16_offset(text: str, py_index: int) -> int:
    return utf16_len(text[:py_index])


def _tokenize(text: str):
    """Yield (start, end) python-index spans of word-ish runs.

    A token starts at a letter or digit and continues over letters, combining
    marks and digits, keeping apostrophes/hyphens between alphanumerics
    (don't, e-mail, mc2, 3rd). Skip rules decide what actually gets checked.
    """
    n = len(text)

    def _word_char(c: str) -> bool:
        return _is_letter(c) or _is_mark(c) or c.isdigit()

    i = 0
    while i < n:
        if not (_is_letter(text[i]) or text[i].isdigit()):
            i += 1
            continue
        s = i
        i += 1
        while i < n and _word_char(text[i]):
            i += 1
        # absorb internal apostrophes/hyphens between alphanumerics
        while i < n and text[i] in ("'", "\u2019", "-", "\u2010", "\u2011") and i + 1 < n and (_is_letter(text[i + 1]) or text[i + 1].isdigit()):
            i += 1  # the ' or -
            while i < n and _word_char(text[i]):
                i += 1
        yield s, i


def _skip_reason(token: str) -> str | None:
    if len(token) == 1:
        return "single-letter"
    if len(token) > 64:
        return "too-long"
    if token.isupper() and len(token) <= 3:
        return "acronym"
    if _URL.match(token) or _EMAIL.match(token):
        return "url-or-email"
    if _PATH.match(token) or ("/" in token and not token.startswith("-") and not token.endswith("-")):
        return "path"
    if _DOTTED.match(token):
        return "dotted-name"
    if any(c in token for c in ("_", ":", "$", "#", "(", ")", "{", "}", "=", "<", ">", "@", "+", "*", "/", "^", "\\", "|", "~", "`", '"', ",")) or "\\" in token:
        return "code-like"
    if _DIGIT.search(token):
        return "has-digit"
    if not re.search(r"[A-Za-z]", token):
        return "other-script"
    # Mixed case that is neither Title nor UPPER: iPhone, McDonald, O'Brien.
    if not (token.islower() or token.isupper() or words.is_title(token)):
        return "mixed-case"
    return None


def _personal_match(word: str, personal: set, personal_lower: set) -> bool:
    """Personal-dictionary lookup with the same case rules as known():
    all-lower entries match any case, Title entries match Title/UPPER."""
    if word in personal:
        return True
    from .words import is_title

    low = word.lower()
    if word == low:
        return low in personal_lower
    if is_title(word) or (word.isupper() and len(word) >= 4):
        return low in personal_lower
    return False


def _check_one(token: str, variant: str, personal: set, personal_lower: set) -> str | None:
    """Returns an issue kind, or None when the token is accepted."""
    norm = unicodedata.normalize("NFC", token.replace("\u2019", "'"))
    low = norm.lower()
    if _personal_match(norm, personal, personal_lower):
        return None
    # 's possessive accepted when the base is known (dictionary or personal).
    base = None
    if low.endswith("'s") and len(low) > 2:
        base = norm[:-2]
    if base is not None and (words.known(base, variant) or _personal_match(base, personal, personal_lower)):
        return None
    # Hyphenated: whole compound first, then each part; unknown PART reported.
    if "-" in norm:
        if words.known(norm, variant):
            return None
        return "parts"
    if words.known(norm, variant):
        return None
    if norm[:1].isupper() and norm[1:2].islower():
        return "UNKNOWN_CAPITALIZED"
    return "UNKNOWN_WORD"


def check(text: str, variant: str, personal: set | None = None) -> dict:
    """Check text; returns SpellCheckResult-shaped dict with UTF-16 ranges."""
    if len(text) > MAX_TEXT:
        raise ValueError(f"text longer than {MAX_TEXT} characters is refused")
    personal = {unicodedata.normalize("NFC", w.replace("\u2019", "'")) for w in (personal or set())}
    personal_lower = {w.lower() for w in personal}
    issues = []
    truncated = False
    checked = skipped = 0
    # URLs and email addresses are skipped as a whole: the tokenizer would
    # otherwise split them into fragments (http, com) and flag the pieces.
    skip_spans = [(m.start(), m.end()) for m in _URL_SPAN.finditer(text)]
    skip_spans += [(m.start(), m.end()) for m in _EMAIL_SPAN.finditer(text)]
    skip_spans += [(m.start(), m.end()) for m in _PATH_SPAN.finditer(text)]

    def in_skip_span(s: int, e: int) -> bool:
        return any(s < se and e > ss for ss, se in skip_spans)

    for s, e in _tokenize(text):
        if in_skip_span(s, e):
            skipped += 1
            continue
        token = text[s:e]
        if _skip_reason(token) is not None:
            skipped += 1
            continue
        checked += 1
        kind = _check_one(token, variant, personal, personal_lower)
        if kind == "parts":
            for part in token.replace("\u2019", "'").split("-"):
                if not part or _skip_reason(part) is not None:
                    continue
                if _check_one(part, variant, personal, personal_lower) is not None:
                    if len(issues) >= MAX_ISSUES:
                        truncated = True
                        break
                    ps = text.find(part, s, e)
                    issues.append({
                        "start": utf16_offset(text, ps), "end": utf16_offset(text, ps + len(part)),
                        "token": part, "kind": "UNKNOWN_CAPITALIZED" if part[:1].isupper() else "UNKNOWN_WORD",
                    })
            if truncated:
                break
            continue
        if kind is not None:
            if len(issues) >= MAX_ISSUES:
                truncated = True
                break
            issues.append({
                "start": utf16_offset(text, s), "end": utf16_offset(text, e),
                "token": token, "kind": kind,
            })
    return {
        "language": variant, "textLength": utf16_len(text), "issues": issues,
        "truncated": truncated, "tokensChecked": checked, "tokensSkipped": skipped,
    }


# Single-substitution confusions typical of OCR/handwriting misreads. Only
# variants that ARE dictionary words are offered, so the list stays meaningful
# instead of the edit-distance noise a plain suggester returns for garbled words.
_OCR_CONFUSIONS = (
    ("I", "l"), ("l", "I"),
    ("rn", "m"), ("m", "rn"),
    ("vv", "w"), ("w", "vv"),
    ("u", "v"), ("v", "u"),
    ("h", "b"), ("b", "h"),
    ("cl", "d"), ("d", "cl"),
)


def _ocr_variants(token: str, variant: str) -> list:
    """Dictionary-valid single-substitution fixes for OCR-confused characters."""
    outs = []
    seen = {token}
    for old, new in _OCR_CONFUSIONS:
        if old in token:
            v = token.replace(old, new, 1)
            if v not in seen and words.known(v, variant):
                seen.add(v)
                outs.append(v)
    low = token.lower()
    if low not in seen and words.known(low, variant):
        outs.append(low)
    return outs


def _split_suggestions(token: str, variant: str) -> list:
    """Useful OCR merged-word splits, including possessives."""
    if len(token) < 5:
        return []
    out = []
    for i in range(2, len(token) - 1):
        left, right = token[:i], token[i:]
        if words.known(left, variant) and words.known(right, variant):
            out.append(left + " " + right)
        if len(left) >= 3 and left[-1:] in ("s", "S"):
            stem = left[:-1]
            possessive = stem + ("'S" if stem.isupper() else "'s")
            if words.known(possessive, variant) and words.known(right, variant):
                out.append(possessive + " " + right)
    return out


def suggest(token: str, variant: str, max_n: int = 8) -> list:
    """Dictionary-valid OCR-confusion fixes first, then merged-word splits,
    then best-first Hunspell suggestions."""
    limit = max(1, min(max_n, 20))
    norm = unicodedata.normalize("NFC", token.replace("\u2019", "'"))
    out = []
    for candidate in _ocr_variants(norm, variant) + _split_suggestions(norm, variant) + words.suggest(norm, variant, limit):
        if candidate not in out:
            out.append(candidate)
        if len(out) >= limit:
            break
    return out


def annotate(text: str, variant: str, personal: set | None = None, max_suggestions: int = 8) -> dict:
    """Every token in `text` with a status + suggestions (Option B).

    Returns one entry per token: {start, end, token, status, suggestions}.
    status is "known" (real word, still offers alternates), "unknown" (likely
    misspelling / OCR error, offers corrections), or "skipped" (URL/number/code/
    other-script — no suggestions). Ranges are UTF-16 [start, end).
    """
    if len(text) > MAX_TEXT:
        raise ValueError(f"text longer than {MAX_TEXT} characters is refused")
    personal = {unicodedata.normalize("NFC", w.replace("\u2019", "'")) for w in (personal or set())}
    personal_lower = {w.lower() for w in personal}
    skip_spans = [(m.start(), m.end()) for m in _URL_SPAN.finditer(text)]
    skip_spans += [(m.start(), m.end()) for m in _EMAIL_SPAN.finditer(text)]
    skip_spans += [(m.start(), m.end()) for m in _PATH_SPAN.finditer(text)]

    def in_skip_span(s: int, e: int) -> bool:
        return any(s < se and e > ss for ss, se in skip_spans)

    items = []
    checked = skipped = 0
    truncated = False
    for s, e in _tokenize(text):
        if len(items) >= MAX_ISSUES:
            truncated = True
            break
        token = text[s:e]
        if in_skip_span(s, e) or _skip_reason(token) is not None:
            skipped += 1
            status, sugg = "skipped", []
        else:
            checked += 1
            kind = _check_one(token, variant, personal, personal_lower)
            status = "known" if kind is None else "unknown"
            sugg = words.suggest(token, variant, max_suggestions)
        items.append({
            "start": utf16_offset(text, s), "end": utf16_offset(text, e),
            "token": token, "status": status, "suggestions": sugg,
        })
    return {
        "language": variant, "textLength": utf16_len(text), "words": items,
        "truncated": truncated, "tokensChecked": checked, "tokensSkipped": skipped,
    }

