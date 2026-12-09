"""OCR-service unit tests: no models, no network. Run: python -m unittest discover -s tests -v"""
import math
import unittest

import numpy as np


class CtcTest(unittest.TestCase):
    def test_greedy_collapse_and_blank(self):
        from ocr import ctc
        table = ["blank", "a", "b", " "]
        n = len(table)
        step = lambda c, v=0.9: [v if i == c else 0.01 for i in range(n)]
        logits = np.array([
            step(0), step(1), step(1),  # blank, a, a(dup) -> "a"
            step(0), step(2), step(3), step(3),  # blank, b, space, space(dup)
        ], dtype=np.float32)
        text, score = ctc.decode(logits, table)
        self.assertEqual(text, "ab ")
        self.assertGreater(score, 0.5)

    def test_empty_decode_scores_zero(self):
        from ocr import ctc
        logits = np.full((5, 4), 0.9, dtype=np.float32)
        logits[:, 0] = 0.99  # blank wins everywhere
        text, score = ctc.decode(logits, ["blank", "a", "b", " "])
        self.assertEqual((text, score), ("", 0.0))

    def test_out_of_range_class_raises(self):
        from ocr import ctc
        logits = np.array([[0.1, 0.9]], dtype=np.float32)  # class 1, table too small
        with self.assertRaises(ValueError):
            ctc.decode(logits, ["blank"])

    def test_table_must_start_with_blank(self):
        from ocr import ctc
        with self.assertRaises(ValueError):
            ctc.decode(np.zeros((1, 2), dtype=np.float32), ["a", "b"])


class OrderTest(unittest.TestCase):
    def _line(self, x0, y, x1, h=20):
        return [[x0, y], [x1, y], [x1, y + h], [x0, y + h]]

    def test_two_rows_in_order(self):
        from ocr import order
        polys = [self._line(0, 100, 200), self._line(0, 0, 200)]
        lines = order.group([np.array(p, dtype=float) for p in polys])
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], [1])  # top row first
        self.assertEqual(lines[1], [0])

    def test_word_gap_joins_small_gap_splits_column(self):
        from ocr import order
        left = self._line(0, 0, 100)
        near = self._line(110, 0, 200)   # 10px gap -> same display line
        far = self._line(500, 0, 600)    # big gap -> new display line
        lines = order.group([np.array(p, dtype=float) for p in (left, near, far)])
        self.assertEqual(len(lines), 2)
        self.assertEqual(sorted(lines[0]), [0, 1])
        self.assertEqual(lines[1], [2])

    def test_dominant_angle_horizontal(self):
        from ocr import order
        polys = [np.array(self._line(0, 0, 200), dtype=float)]
        self.assertAlmostEqual(order.dominant_angle(polys), 0.0)


class DetPreTest(unittest.TestCase):
    def test_half_even_snap32(self):
        from ocr import det_pre
        # 1808/32 = 56.5 -> half-even 56 -> 1792 (NOT half-up 1824)
        self.assertEqual(det_pre.snap32(1808, 1792), (1792, 1792))

    def test_min_resize_ratio(self):
        from ocr.det_pre import preprocess
        # ratio for 100px min side must upscale toward 736
        chw, (rh, rw, sh, sw) = preprocess(np.zeros((100, 200, 3), dtype=np.uint8))
        self.assertEqual((sh, sw), (100, 200))
        self.assertEqual(chw.shape, (1, 3, rh, rw))
        self.assertGreaterEqual(min(rh, rw), 736 - 32)


class AssetsTest(unittest.TestCase):
    def test_manifest_and_dictionary_layout(self):
        from ocr import assets
        from pathlib import Path
        models = Path(__file__).resolve().parent.parent.parent / "models"
        if not (models / "checksums.sha256").exists():
            self.skipTest("models not present")
        manifest = assets.parse_manifest((models / "checksums.sha256").read_text())
        self.assertIn("det.onnx", manifest)
        table = assets.decode_table(models)
        self.assertEqual(table[0], "blank")
        self.assertEqual(table[-1], " ")
        self.assertEqual(len(table), 18710)
        assets.verify(models)  # checksums must match


class RecPreTest(unittest.TestCase):
    def test_height_and_pad(self):
        from ocr import rec_pre
        chw, w = rec_pre.preprocess(np.zeros((20, 100, 3), dtype=np.uint8))
        self.assertEqual(chw.shape, (1, 3, 48, w))
        self.assertEqual(w, int(48 * max(320.0 / 48.0, 100.0 / 20)))
        # right pad is exactly 0.0 after normalization
        self.assertTrue((chw[0, :, :, -1] == 0.0).all())


class PipelineConstantsTest(unittest.TestCase):
    def test_production_defaults(self):
        from ocr import pipeline
        self.assertEqual((pipeline.DET_THRESH, pipeline.DET_BOX_THRESH, pipeline.DET_UNCLIP_RATIO), (0.2, 0.45, 1.4))
        self.assertEqual(pipeline.DET_SCORE_MODE, "slow")
        self.assertEqual(pipeline.DROP_SCORE, 0.5)
        self.assertEqual(pipeline.CTC_NUM_CLASSES, 18710)


if __name__ == "__main__":
    unittest.main()
