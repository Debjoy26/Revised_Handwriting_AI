"""Password-strength policy (replaces a fixed minimum length).

Score 0-4, computed from length and character-class variety; common,
numeric and too-similar passwords are still rejected by Django's own
validators. Registration and reset require score >= MIN_SCORE.
The frontend mirrors `score()` in TypeScript for live feedback;
the backend is the source of truth.
"""

MIN_LENGTH = 8
MIN_SCORE = 3

LABELS = ["Too weak", "Weak", "Fair", "Good", "Strong"]


def classes(password: str) -> int:
    has = [
        any(c.islower() for c in password),
        any(c.isupper() for c in password),
        any(c.isdigit() for c in password),
        any(not c.isalnum() for c in password),
    ]
    return sum(has)


def score(password: str) -> int:
    """0-4 strength score. Short (<8) or single-class passwords stay weak."""
    s = 0
    if len(password) >= 8:
        s += 1
    if len(password) >= 12:
        s += 1
    n = classes(password)
    if n >= 3:
        s += 1
    if len(password) >= 16 and n >= 3:
        s += 1
    if len(password) < 8 or n <= 1:
        s = min(s, 1)
    return min(s, 4)


def label(password: str) -> str:
    return LABELS[score(password)]


def hints(password: str) -> list:
    out = []
    if len(password) < 12:
        out.append("use 12+ characters (16+ is stronger)")
    n = classes(password)
    if not any(c.islower() for c in password):
        out.append("add lowercase letters")
    if not any(c.isupper() for c in password):
        out.append("add UPPERCASE letters")
    if not any(c.isdigit() for c in password):
        out.append("add digits")
    if not any(not c.isalnum() for c in password):
        out.append("add symbols like - or !")
    if n <= 1 and len(password) >= 8:
        out.append("mix different character types")
    return out


class StrengthValidator:
    """Django password validator: require score >= MIN_SCORE (and MIN_LENGTH)."""

    def validate(self, password, user=None):
        from django.core.exceptions import ValidationError

        if len(password) < MIN_LENGTH:
            raise ValidationError(
                f"Password must be at least {MIN_LENGTH} characters.",
                code="password_too_short",
            )
        if score(password) < MIN_SCORE:
            raise ValidationError(
                f"Password too weak ({label(password)}). "
                + " ".join(hints(password) or ["make it longer with mixed characters."]),
                code="password_too_weak",
            )

    def get_help_text(self):
        return f"Use a strong password (strength Good or better, {MIN_LENGTH}+ characters with mixed types)."
