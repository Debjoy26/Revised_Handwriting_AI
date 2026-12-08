"""OcrEngine: detector + recognizer over ONNX Runtime CPU. Port of OcrEngine.java."""
import threading
from pathlib import Path

import numpy as np
import onnxruntime as ort

from . import assets, ctc, db_post, det_pre, imageops, order, rec_pre

DROP_SCORE = 0.5
MODEL_IDENTITY = assets.MODEL_IDENTITY


class OcrEngine:
    def __init__(self, models_dir: Path, table: list, det, rec):
        self.models_dir = models_dir
        self.table = table
        self.det = det
        self.rec = rec
        self._lock = threading.RLock()
        self._closed = False

    @classmethod
    def open(cls, models_dir: Path) -> "OcrEngine":
        assets.verify(models_dir)
        table = assets.decode_table(models_dir)
        if len(table) < 3:
            raise RuntimeError("Recognizer config has no character_dict entries.")
        opts = ort.SessionOptions()
        det = ort.InferenceSession(str(models_dir / "det.onnx"), sess_options=opts)
        try:
            rec = ort.InferenceSession(str(models_dir / "rec.onnx"), sess_options=opts)
        except Exception:
            del det
            raise
        return cls(models_dir, table, det, rec)

    def identity(self) -> str:
        return f"{MODEL_IDENTITY} | {assets.fingerprint(self.models_dir)} | det score: SLOW | drop_score {DROP_SCORE}"

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def _ensure(self):
        if self._closed:
            raise RuntimeError("The OCR engine is closed.")

    def recognize(self, bgr: np.ndarray):
        """Full pipeline. bgr: HxWx3 uint8 BGR. Returns dict with regions/combinedText."""
        import time
        t0 = time.perf_counter()
        with self._lock:
            self._ensure()
            h, w = bgr.shape[:2]
            det_in, (_rh, _rw, _sh, _sw) = det_pre.preprocess(bgr)
            prob = self.det.run(None, {"x": det_in})[0][0, 0]  # HxW
            quads = db_post.boxes_from_bitmap(np.asarray(prob, dtype=np.float32), w, h)
            polys = [q[0] for q in quads]
            scores = [q[1] for q in quads]
            lines, crops = [], []
            for poly in polys:
                crop, _rot = imageops.rotate_crop(bgr, np.asarray(poly, dtype=np.float64))
                crops.append(crop)
                rec_in, _iw = rec_pre.preprocess(crop)
                logits = self.rec.run(None, {"x": rec_in})[0][0]  # TxC
                lines.append(ctc.decode(np.asarray(logits, dtype=np.float32), self.table))
            kept = [(i, polys[i], scores[i], lines[i]) for i in range(len(polys)) if lines[i][1] >= DROP_SCORE]
            kept_polys = [k[1] for k in kept]
            regions = []
            combined_parts = []
            for disp in order.group([np.asarray(p, dtype=np.float64) for p in kept_polys]):
                words = []
                for k in disp:
                    i, poly, ds, (text, rs) = kept[k]
                    x0, y0 = float(np.asarray(poly)[:, 0].min()), float(np.asarray(poly)[:, 1].min())
                    x1, y1 = float(np.asarray(poly)[:, 0].max()), float(np.asarray(poly)[:, 1].max())
                    regions.append({
                        "polygon": [[float(x), float(y)] for x, y in poly],
                        "box": [round(x0), round(y0), round(x1), round(y1)],
                        "text": text, "detScore": ds, "recScore": rs,
                    })
                    words.append(text)
                combined_parts.append(" ".join(words))
            total_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "width": w, "height": h,
                "regions": regions,
                "combinedText": "\n".join(combined_parts),
                "totalMs": total_ms,
                "identity": self.identity(),
            }

    def recognize_line(self, bgr: np.ndarray):
        with self._lock:
            self._ensure()
            rec_in, _iw = rec_pre.preprocess(bgr)
            logits = self.rec.run(None, {"x": rec_in})[0][0]
            return ctc.decode(np.asarray(logits, dtype=np.float32), self.table)
