"""Model assets: verify checksums + CTC decode table. Port of ModelAssets.java."""
import hashlib
from pathlib import Path

REQUIRED = ["det.onnx", "det.yml", "rec.onnx", "rec.yml", "checksums.sha256"]
_TIER_IDENTITY = {
    "small": "PP-OCRv6_small (det 2.48M params + rec 5.2M params, ONNX, ONNX Runtime CPU)",
    "medium": "PP-OCRv6_medium (det 15.5M params + rec 19M params, ONNX, ONNX Runtime CPU)",
}


def detect_tier(models_dir: Path) -> str:
    """Tier name from det.yml `Global: model_name` (e.g. PP-OCRv6_medium_det)."""
    try:
        for line in (models_dir / "det.yml").read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("model_name:"):
                name = stripped.split(":", 1)[1].strip()
                for tier in _TIER_IDENTITY:
                    if tier in name:
                        return tier
                break
    except OSError:
        pass
    return "unknown"


def identity(models_dir: Path) -> str:
    tier = detect_tier(models_dir)
    if tier in _TIER_IDENTITY:
        return _TIER_IDENTITY[tier]
    return "PaddleOCR det/rec ONNX (tier not recognized in det.yml model_name)"


def parse_manifest(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        t = line.strip()
        if not t or t.startswith("#"):
            continue
        parts = t.split()
        if len(parts) >= 2:
            out[parts[-1]] = parts[0]
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(models_dir: Path) -> None:
    missing = [n for n in REQUIRED if not (models_dir / n).is_file()]
    if missing:
        raise RuntimeError(f"OCR setup incomplete: missing model files: {', '.join(missing)}.")
    expected = parse_manifest((models_dir / "checksums.sha256").read_text(encoding="utf-8"))
    problems = []
    for name, want in expected.items():
        p = models_dir / name
        if not p.is_file():
            problems.append(f"{name} (missing)")
        elif sha256_file(p) != want.lower():
            problems.append(f"{name} (checksum mismatch)")
    if problems:
        raise RuntimeError(f"OCR setup invalid: checksum problems: {', '.join(problems)}.")


def parse_dictionary(yml_text: str) -> list:
    out: list = []
    in_dict = False
    for line in yml_text.splitlines():
        if not in_dict:
            if line.strip() == "character_dict:":
                in_dict = True
            continue
        if line.startswith("  - "):
            raw = line[4:].strip()
            if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'":
                raw = raw[1:-1].replace("''", "'")
            out.append(raw)
        elif line and not line.startswith(" ") and line.strip() and not line.startswith("#"):
            break
    return out


def decode_table(models_dir: Path) -> list:
    yml = (models_dir / "rec.yml").read_text(encoding="utf-8")
    table = ["blank"] + parse_dictionary(yml) + [" "]
    if len(table) < 3 or table[0] != "blank":
        raise RuntimeError("Recognizer config has no character_dict entries.")
    return table


def fingerprint(models_dir: Path) -> str:
    try:
        m = parse_manifest((models_dir / "checksums.sha256").read_text(encoding="utf-8"))
        det = m.get("det.onnx", "?")[:12]
        rec = m.get("rec.onnx", "?")[:12]
        return f"det={det} rec={rec}"
    except Exception:
        return "det=? rec=?"
