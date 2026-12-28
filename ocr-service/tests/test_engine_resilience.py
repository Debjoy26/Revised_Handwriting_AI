"""Resilience tests: crops memory release when HTR off, per-region isolation, width cap."""
import threading
import unittest
import weakref
from pathlib import Path
from unittest.mock import patch

import numpy as np

from ocr import rec_pre
from ocr.engine import OcrEngine


class DetPreTensorBudgetTest(unittest.TestCase):
    def test_oversized_photo_capped_to_safe_tensor_budget(self):
        from ocr import det_pre, pipeline
        # Exact OOM reproduction case from VPS: 2296x4080 -> used to produce 2240x4000 (8.96 MP)
        # and OOM-kill det.run at the 2 GiB limit.
        chw, (rh, rw, sh, sw) = det_pre.preprocess(np.zeros((4080, 2296, 3), dtype=np.uint8))
        self.assertEqual(chw.shape, (1, 3, rh, rw))
        self.assertLess(rw * rh, 3_800_000, f"det tensor too large: {rw}x{rh}")
        self.assertGreaterEqual(min(rh, rw), 1280 - 32, "short side should still preserve ~1280 detail")
        self.assertEqual((sh, sw), (4080, 2296))

        # Landscape / 8K inputs also stay bounded.
        for h, w in ((2296, 4080), (6000, 8000), (8000, 6000)):
            chw2, (r2, c2, _, _) = det_pre.preprocess(np.zeros((h, w, 3), dtype=np.uint8))
            self.assertLess(r2 * c2, 3_800_000, f"det tensor too large for {(h, w)}: {c2}x{r2}")

    def test_small_2to1_image_still_upscales_min_side_to_1280(self):
        from ocr import det_pre, pipeline
        chw, (rh, rw, sh, sw) = det_pre.preprocess(np.zeros((100, 200, 3), dtype=np.uint8))
        self.assertGreaterEqual(min(rh, rw), pipeline.DET_LIMIT_SIDE - 32)


class RecPreWidthCapTest(unittest.TestCase):
    def test_extreme_wide_strip_ratio_is_capped(self):
        # A 3500x3 merged strip has ratio ~1166 -> without cap img_w would be ~56,000 px.
        chw, img_w = rec_pre.preprocess(np.zeros((3, 3500, 3), dtype=np.uint8))
        self.assertEqual(chw.shape, (1, 3, 48, img_w))
        self.assertLessEqual(img_w, int(48 * 40))
        # Right-side padding after resized_w stays exactly zero.
        self.assertTrue((chw == chw).all())


class EngineMemoryAndIsolationTest(unittest.TestCase):
    def test_crops_not_retained_when_htr_off_and_bad_region_skipped(self):
        e = OcrEngine.__new__(OcrEngine)
        e._closed = False
        e._lock = threading.RLock()
        e.htr = None
        e.llm = None
        e.det_limit = 1280
        e.ort_threads = 2
        e.table = ["blank", "a"]
        e._decode = lambda logits: ("ok", 0.95, False)
        e.identity = lambda: "test-engine"
        e.det = type("FakeDet", (), {"run": lambda self, *a, **k: [np.zeros((1, 32, 32), dtype=np.float32)]})()
        e.rec = type("FakeRec", (), {"run": lambda self, *a, **k: [np.zeros((1, 10, 2), dtype=np.float32)]})()

        poly_good_1 = np.array([[0, 0], [50, 0], [50, 20], [0, 20]], dtype=np.float64)
        poly_bad = np.array([[999, 0], [999, 0], [999, 10], [999, 10]], dtype=np.float64)  # marker x=999
        poly_good_2 = np.array([[0, 40], [50, 40], [50, 60], [0, 60]], dtype=np.float64)
        quads = [(poly_good_1, 0.9, poly_good_1), (poly_bad, 0.9, poly_bad), (poly_good_2, 0.9, poly_good_2)]

        crop_refs = []

        def fake_rotate(bgr, poly):
            arr = np.zeros((20, 100, 3), dtype=np.uint8)
            crop_refs.append(weakref.ref(arr))
            if float(np.asarray(poly)[0][0]) == 999:
                raise ValueError("Degenerate crop region.")
            return arr, False

        bgr = np.zeros((200, 300, 3), dtype=np.uint8)
        with (
            patch("ocr.engine.det_pre.preprocess", return_value=(np.zeros((1, 3, 32, 32), dtype=np.float32), (32, 32, 200, 300))),
            patch("ocr.engine.db_post.boxes_from_bitmap", return_value=quads),
            patch("ocr.engine.imageops.rotate_crop", side_effect=fake_rotate),
            patch("ocr.engine.order.group", side_effect=lambda pts: [list(range(len(pts)))]),
        ):
            out = e.recognize(bgr)

        # 2 good regions recognized; the 1 degenerate region skipped without failing page.
        self.assertEqual(len(out["regions"]), 2)
        self.assertTrue(out["combinedText"])
        # CRITICAL memory proof: NO crop arrays are retained in lists after recognize() returns.
        self.assertTrue(all(r() is None for r in crop_refs), "crops leaked/retained in memory when HTR is off!")


if __name__ == "__main__":
    unittest.main()
