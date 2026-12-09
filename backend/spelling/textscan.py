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


def _lev_cutoff(a: str, b: str, cutoff: int) -> int:
    if abs(len(a) - len(b)) > cutoff:
        return cutoff + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        lo = max(1, i - cutoff)
        hi = min(len(b), i + cutoff)
        for j in range(1, len(b) + 1):
            if j < lo or j > hi:
                cur.append(cutoff + 1)
            else:
                cost = 0 if ca == cb_j(b, j) else 1
                cur.append(min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + cost))
        prev = cur
        if min(prev) > cutoff:
            return cutoff + 1
    return prev[len(b)]


def cb_j(b: str, j: int) -> str:
    return b[j - 1]


_ALPHABET = "abcdefghijklmnopqrstuvwxyz'"


def _edits1(low: str):
    """All strings at edit distance 1 (deletions, transpositions,
    substitutions and insertions over a-z). Membership-tested by the caller."""
    splits = [(low[:i], low[i:]) for i in range(len(low) + 1)]
    deletes = [a + b[1:] for a, b in splits if b]
    transposes = [a + b[1] + b[0] + b[2:] for a, b in splits if len(b) > 1]
    replaces = [a + c + b[1:] for a, b in splits if b for c in _ALPHABET]
    inserts = [a + c + b for a, b in splits for c in _ALPHABET]
    return deletes, transposes, replaces, inserts


def suggest(token: str, variant: str, max_n: int = 8) -> list:
    """Ranked suggestions: distance-1 anywhere first (transpositions before
    other single edits), then distance ≤2 (≤1 for len ≤3); ties broken by
    unchanged first letter, common-tier, alphabetical. Heuristic, not OCR-tuned."""
    norm = unicodedata.normalize("NFC", token.replace("\u2019", "'"))
    low = norm.lower()
    cutoff = 1 if len(low) <= 3 else 2
    d = words.get_variant(variant)
    words_set = d["words"]
    cands = []
    seen = set()

    def _add(form: str, tier: int, dist: int):
        if not form or form in seen:
            return
        if " " in form:
            # Multi-word split: both parts were already verified known.
            seen.add(form)
            cands.append((tier, dist, form))
            return
        if form in words_set:
            seen.add(form)
            cands.append((tier, dist, form))
            return
        cand = d["lower_map"].get(form)
        if cand is not None and cand not in seen:
            seen.add(cand)
            cands.append((tier, dist, cand))

    # Transpositions anywhere in the token come first.
    _, transposes, _, _ = _edits1(low)
    for t in dict.fromkeys(transposes):
        _add(t, 0, 1)
    # Every other single edit, anywhere (no first-letter restriction).
    deletes, _, replaces, inserts = _edits1(low)
    for t in dict.fromkeys(deletes + replaces + inserts):
        _add(t, 1, 1)
    # Missing spaces: split into two known words ("Whatsyour" -> "What's your").
    # Ranked with the distance-1 group: a clean split beats a far-fetched rewrite.
    if len(low) >= 5:
        for i in range(2, len(low) - 1):
            left, right = norm[:i], norm[i:]
            if words.known(left, variant) and words.known(right, variant):
                _add(left + " " + right, 1, 1)
            # Possessive merge: left "Whats", stem "What" -> "What's".
            if len(left) >= 3 and left[-1:] in ("s", "S"):
                stem = left[:-1]
                poss = stem + ("'S" if stem.isupper() else "'s")
                if words.known(poss, variant) and words.known(right, variant):
                    _add(poss + " " + right, 1, 1)
    # Distance 2: bounded scan, same-initial bucket (desktop brute-forces all;
    # the bucket keeps this interactive and matches in practice). Ranking puts
    # every distance ≤1 candidate ahead of distance-2 ones, so the scan can be
    # skipped entirely once max_n closer candidates already exist.
    if cutoff >= 2 and len(cands) < max_n:
        first = low[:1]
        for w in words_set:
            if w in seen:
                continue
            wl = w.lower()
            if not wl or wl[:1] != first:
                continue
            if abs(len(wl) - len(low)) > cutoff:
                continue
            if _lev_cutoff(low, wl, cutoff) <= cutoff:
                seen.add(w)
                cands.append((1, 2, w))
    first = low[:1]

    def rank(c):
        _, dist, w = c
        transposed = 0 if c[0] == 0 else 1
        same_first = 0 if w[:1].lower() == first else 1
        common = 0 if w.lower() in d["common"] else 1
        return (transposed, dist, same_first, common, w.lower())

    cands.sort(key=rank)
    out = []
    for c in cands:
        w = c[2]
        if words.is_title(norm):
            w = w[:1].upper() + w[1:] if w[:1].islower() else w
        elif norm.isupper():
            w = w.upper()
        if w not in out:
            out.append(w)
        if len(out) >= max(1, min(max_n, 20)):
            break
    return out
