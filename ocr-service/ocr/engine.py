"""OcrEngine: detector + recognizer over ONNX Runtime CPU. Port of OcrEngine.java."""
import os
import threading
from pathlib import Path

import numpy as np
import onnxruntime as ort

from . import assets, ctc, db_post, det_pre, imageops, order, pipeline, rec_pre

DROP_SCORE = 0.5


def _env_int(name: str, default: int) -> int:
    """int() from an env var that may be absent OR set to an empty string
    (compose passes `${VAR:-}` through as ''), falling back to default."""
    raw = os.environ.get(name, "")
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "")
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


class OcrEngine:
    def __init__(self, models_dir: Path, table: list, det, rec):
        self.models_dir = models_dir
        self.table = table
        self.det = det
        self.rec = rec
        self.ort_threads = None
        # DetResizeForTest limit is tier-specific: the frozen Java oracle ran the
        # small tier at 736/min (parity baseline); the web runtime raises the
        # medium tier to 1280/min to keep thin handwriting strokes.
        tier = assets.detect_tier(models_dir)
        self.det_limit = pipeline.DET_LIMIT_SIDE_SMALL if tier == "small" else pipeline.DET_LIMIT_SIDE
        self._lock = threading.RLock()
        self._closed = False

    @classmethod
    def open(cls, models_dir: Path) -> "OcrEngine":
        assets.verify(models_dir)
        table = assets.decode_table(models_dir)
        if len(table) < 3:
            raise RuntimeError("Recognizer config has no character_dict entries.")
        opts = ort.SessionOptions()
        # NBAI_ORT_THREADS overrides intra-op threads (useful inside CPU-limited
        # containers where os.cpu_count() overreports).
        threads = _env_int("NBAI_ORT_THREADS", os.cpu_count() or 1)
        opts.intra_op_num_threads = threads
        det = ort.InferenceSession(str(models_dir / "det.onnx"), sess_options=opts)
        try:
            rec = ort.InferenceSession(str(models_dir / "rec.onnx"), sess_options=opts)
        except Exception:
            del det
            raise
        engine = cls(models_dir, table, det, rec)
        engine.ort_threads = threads
        engine.htr = None
        # L5 targeted re-read: enabled only when TrOCR files exist AND NBAI_HTR=1
        # (see ocr/htr.py). Raw OCR is never mutated; results land in htrText/htrScore.
        # models/htr/ works whether MODELS_DIR points at models/ or models/medium.
        htr_candidates = [models_dir / "htr", models_dir.parent / "htr"]
        htr_dir = next((d for d in htr_candidates if (d / "encoder.onnx").is_file()), models_dir / "htr")
        if os.environ.get("NBAI_HTR") == "1":
            try:
                from . import htr as htr_mod
                engine.htr = htr_mod.HtrEngine.open(htr_dir)
            except Exception as exc:
                import sys
                print(f"HTR re-read disabled: {exc}", file=sys.stderr, flush=True)
                engine.htr = None
        # L6 LLM/VLM fallback lane: enabled by NBAI_LLM_URL only (suggestion-only,
        # see ocr/llm.py). Absent/unreachable Ollama never breaks the pipeline.
        from .llm import LlmReread
        engine.llm = LlmReread.from_env()
        return engine

    def identity(self) -> str:
        return (
            f"{assets.identity(self.models_dir)} | {assets.fingerprint(self.models_dir)}"
            f" | det score: SLOW | drop_score {DROP_SCORE} (flag only)"
            f" | ort threads {self.ort_threads}"
            + (f" | htr re-read on" if self.htr else "")
            + (f" | {self.llm.identity()}" if self.llm else "")
        )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self.htr is not None:
                self.htr.close()

    def _ensure(self):
        if self._closed:
            raise RuntimeError("The OCR engine is closed.")

    def _decode(self, logits: np.ndarray):
        """Returns (text, score, low_signal). low_signal combines: score below
        DROP_SCORE, beam/greedy disagreement, and a small best-vs-runner-up
        hypothesis margin — the near-miss uncertainty signal (a confidently
        wrong model still scores high, but its runner-up is close behind)."""
        if pipeline.REC_BEAM_WIDTH:
            text, score, margin = ctc.beam_decode(
                logits, self.table, beam_width=pipeline.REC_BEAM_WIDTH, top_k=pipeline.REC_BEAM_TOP_K
            )
            greedy_text, _ = ctc.decode(logits, self.table)
            low = text != greedy_text or margin < pipeline.REC_MARGIN_FLAG
            return text, score, low
        text, score = ctc.decode(logits, self.table)
        return text, score, False

    def recognize(self, bgr: np.ndarray):
        """Full pipeline. bgr: HxWx3 uint8 BGR. Returns dict with regions/combinedText."""
        import time
        t0 = time.perf_counter()
        with self._lock:
            self._ensure()
            h, w = bgr.shape[:2]
            det_in, (_rh, _rw, _sh, _sw) = det_pre.preprocess(bgr, limit_side=self.det_limit)
            prob = self.det.run(None, {"x": det_in})[0][0, 0]  # HxW
            quads = db_post.boxes_from_bitmap(np.asarray(prob, dtype=np.float32), w, h)
            polys = [q[0] for q in quads]
            scores = [q[1] for q in quads]
            lines = []
            crops = []
            for poly in polys:
                crop, _rot = imageops.rotate_crop(bgr, np.asarray(poly, dtype=np.float64))
                crops.append(crop)
                rec_in, _iw = rec_pre.preprocess(crop)
                logits = self.rec.run(None, {"x": rec_in})[0][0]
                lines.append(self._decode(np.asarray(logits, dtype=np.float32)))
            # L2: low-rec-score lines are kept and flagged, never silently dropped.
            items = [
                (polys[i], scores[i], lines[i], lines[i][1] < DROP_SCORE or lines[i][2])
                for i in range(len(polys))
            ]
            regions = []
            combined_parts = []
            region_crop_idx = []
            for disp in order.group([np.asarray(p, dtype=np.float64) for p, _s, _l, _lo in items]):
                words = []
                for k in disp:
                    poly, ds, (text, rs, _dis), low = items[k]
                    x0, y0 = float(np.asarray(poly)[:, 0].min()), float(np.asarray(poly)[:, 1].min())
                    x1, y1 = float(np.asarray(poly)[:, 0].max()), float(np.asarray(poly)[:, 1].max())
                    regions.append({
                        "polygon": [[float(x), float(y)] for x, y in poly],
                        "box": [round(x0), round(y0), round(x1), round(y1)],
                        "text": text, "detScore": ds, "recScore": rs,
                        "lowConfidence": bool(low),
                    })
                    region_crop_idx.append(k)
                    words.append(text)
                combined_parts.append(" ".join(words))
            # L5: targeted re-read of flagged regions only (bounded count); the
            # re-read lands in htrText/htrScore — raw text is never mutated.
            if self.htr is not None:
                max_lines = _env_int("NBAI_HTR_MAX_LINES", 8)
                done = 0
                for r_idx, c_idx in enumerate(region_crop_idx):
                    if done >= max_lines:
                        break
                    if not regions[r_idx]["lowConfidence"]:
                        continue
                    try:
                        htr_text, htr_score = self.htr.reread(crops[c_idx])
                    except Exception:
                        continue
                    regions[r_idx]["htrText"] = htr_text
                    regions[r_idx]["htrScore"] = htr_score
                    done += 1
            # L6: LLM/VLM context-aware re-read for flagged regions (runs even
            # when an HTR reading exists — both land as separate suggestion
            # fields). Unreachable Ollama never breaks the pipeline.
            if self.llm is not None:
                max_llm = _env_int("NBAI_LLM_MAX_LINES", 4)
                done = 0
                for r_idx, c_idx in enumerate(region_crop_idx):
                    if done >= max_llm:
                        break
                    reg = regions[r_idx]
                    if not reg["lowConfidence"]:
                        continue
                    before = regions[r_idx - 1]["text"] if r_idx > 0 else ""
                    after = regions[r_idx + 1]["text"] if r_idx + 1 < len(regions) else ""
                    try:
                        llm_text = self.llm.reread(crops[c_idx], before, after)
                    except Exception:
                        continue
                    reg["llmText"] = llm_text
                    done += 1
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
            return self._decode(np.asarray(logits, dtype=np.float32))
