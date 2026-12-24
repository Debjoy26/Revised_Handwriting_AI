"""M0 CLI: run the real pipeline on fixtures; prints regions + combined text + CER vs expected."""
import argparse
import os
import sys
from pathlib import Path

import numpy as np

os.environ.setdefault("MODELS_DIR", "../models")

from ocr.engine import DROP_SCORE, OcrEngine
from ocr.pipeline import DET_BOX_THRESH
from ocr import imageops

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows cp1252 console vs CJK output
except AttributeError:
    pass


def cer(ref: str, hyp: str) -> tuple:
    import difflib
    sm = difflib.SequenceMatcher(None, ref, hyp)
    edits = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")
    return edits, len(ref), (edits / len(ref) if ref else 0.0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", nargs="+", required=True)
    ap.add_argument("--expected", default=None, help="expected text file for single-image CER")
    ap.add_argument("--models", default=os.environ.get("MODELS_DIR", "../models"))
    ap.add_argument("--rotate", type=int, default=0, help="90-degree clockwise steps to apply after EXIF")
    args = ap.parse_args()
    print(f"det_box_thresh={DET_BOX_THRESH} drop_score={DROP_SCORE}")
    engine = OcrEngine.open(Path(args.models))
    print(f"identity: {engine.identity()}")
    expected = Path(args.expected).read_text(encoding="utf-8").strip() if args.expected else None
    for img in args.images:
        bgr = imageops.decode_apply_exif(img)
        if args.rotate % 4:
            bgr = np.ascontiguousarray(np.rot90(bgr, k=(4 - args.rotate % 4) % 4))  # clockwise steps
        r = engine.recognize(bgr)
        print(f"== {img} ({r['width']}x{r['height']}, {r['totalMs']:.0f}ms, {len(r['regions'])} regions)")
        for reg in r["regions"]:
            extra = ""
            if "htrText" in reg:
                extra += f" htr={reg['htrText']!r}({reg['htrScore']:.2f})"
            if "llmText" in reg:
                extra += f" llm={reg['llmText']!r}"
            print(f"  box={reg['box']} det={reg['detScore']:.3f} rec={reg['recScore']:.3f}"
                  f"{' LOW' if reg['lowConfidence'] else ''} text={reg['text']!r}{extra}")
        print(f"-- combined --\n{r['combinedText']}\n-- end --")
        if expected is not None and len(args.images) == 1:
            e, n, v = cer(expected, r["combinedText"])
            print(f"CER: {e}/{n} = {v:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
