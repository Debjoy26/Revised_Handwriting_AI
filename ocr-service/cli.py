"""M0 CLI: validate engine + model on fixtures (GO/NO-GO gate)."""
import argparse
from pathlib import Path

from ocr.pipeline import DET_BOX_THRESH, DROP_SCORE


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", nargs="+", required=True)
    args = ap.parse_args()
    print(f"det_box_thresh={DET_BOX_THRESH} drop_score={DROP_SCORE}")
    for img in args.images:
        p = Path(img)
        print(f"{p.name}: exists={p.exists()} (TODO: real CER + fingerprint in M0)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
