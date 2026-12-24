"""OCR-service unit tests: no models, no network. Run: python -m unittest discover -s tests -v"""
import json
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


class HtrTest(unittest.TestCase):
    def _mini_tokenizer(self, tmp):
        from pathlib import Path
        d = Path(tmp)
        vocab = {"<s>": 0, "<pad>": 1, "</s>": 2, "ĠH": 9, "ĠHe": 10, "ĠHel": 12, "ĠHell": 13, "ĠHello": 11}
        (d / "vocab.json").write_text(json.dumps(vocab), encoding="utf-8")
        (d / "merges.txt").write_text("Ġ H\nĠH e\nĠHe l\nĠHel l\nĠHell o\n", encoding="utf-8")
        return d

    def test_byte_bpe_roundtrip(self):
        import tempfile
        from ocr.htr import _ByteBpe
        with tempfile.TemporaryDirectory() as tmp:
            d = self._mini_tokenizer(tmp)
            tok = _ByteBpe(d / "vocab.json", d / "merges.txt")
            ids = tok.encode("Hello")
            self.assertEqual(ids, [11])
            self.assertEqual(tok.decode([11]), " Hello")
            self.assertEqual(tok.decode([2]), "")

    def test_pixel_values_layout(self):
        import numpy as np
        from ocr.htr import HtrEngine
        bgr = np.zeros((20, 10, 3), dtype=np.uint8)
        bgr[:, 5:, :] = 255  # bright RIGHT half: squish keeps the right edge bright
        px = HtrEngine._pixel_values(None, bgr)
        self.assertEqual(px.shape, (1, 3, 384, 384))
        self.assertTrue(float(px[:, :, :, -1].max()) > 1.0)  # right edge is squished content, not zero pad


class LlmRereadTest(unittest.TestCase):
    def test_prompt_is_strict_and_contextual(self):
        from ocr.llm import build_prompt
        p = build_prompt("prev line", "next line")
        self.assertIn("EXACTLY", p)
        self.assertIn("prev line", p)
        self.assertIn("next line", p)
        self.assertIn("ONLY", p)

    def test_prompt_without_context_has_no_neighbor_claims(self):
        from ocr.llm import build_prompt
        p = build_prompt("", "")
        self.assertIn("EXACTLY", p)
        self.assertNotIn("below", p)
        self.assertNotIn("above", p)

    def test_lane_disabled_without_env(self):
        import os
        from unittest.mock import patch
        from ocr.llm import LlmReread
        env = {k: v for k, v in os.environ.items() if k != "NBAI_LLM_URL"}
        with patch.dict(os.environ, env, clear=True):
            self.assertIsNone(LlmReread.from_env())


class BeamDecodeTest(unittest.TestCase):
    def test_beam_matches_greedy_on_clean_logits(self):
        from ocr import ctc
        table = ["blank", "a", "b", " "]
        n = len(table)
        # logit scale (real ORT output): strong winner + weak tail
        step = lambda c: [9.0 if i == c else -2.0 for i in range(n)]
        logits = np.array([
            step(0), step(1), step(1),
            step(0), step(2), step(3), step(3),
        ], dtype=np.float32)
        text, score, margin = ctc.beam_decode(logits, table)
        self.assertEqual(text, "ab ")
        self.assertGreater(score, 0.5)
        self.assertLessEqual(score, 1.0)
        self.assertGreaterEqual(margin, 0.0)
        self.assertLessEqual(margin, 1.0)

    def test_beam_empty_scores_zero(self):
        from ocr import ctc
        logits = np.full((5, 4), -2.0, dtype=np.float32)
        logits[:, 0] = 9.0  # blank wins everywhere
        text, score, _margin = ctc.beam_decode(logits, ["blank", "a", "b", " "])
        self.assertEqual((text, score), ("", 0.0))

    def test_beam_out_of_range_class_raises(self):
        from ocr import ctc
        logits = np.array([[0.1, 0.9]], dtype=np.float32)
        with self.assertRaises(ValueError):
            ctc.beam_decode(logits, ["blank"])

    def test_beam_probability_input_matches_greedy(self):
        # PP-OCRv6 rec emits already-softmaxed per-frame probabilities.
        from ocr import ctc
        table = ["blank", "a", "b", " "]
        n = len(table)
        step = lambda c: [0.985 if i == c else 0.005 for i in range(n)]
        logits = np.array([
            step(0), step(1), step(1),
            step(0), step(2), step(3), step(3),
        ], dtype=np.float32)
        text, score, margin = ctc.beam_decode(logits, table)
        self.assertEqual(text, "ab ")
        self.assertGreater(score, 0.5)
        self.assertLessEqual(score, 1.0)
        self.assertGreater(margin, 0.0)

    def test_beam_width_zero_falls_back_to_greedy(self):
        from ocr import ctc
        table = ["blank", "a", "b", " "]
        n = len(table)
        step = lambda c: [9.0 if i == c else -2.0 for i in range(n)]
        logits = np.array([step(0), step(1), step(0), step(2)], dtype=np.float32)
        beam_text, _beam_score, _margin = ctc.beam_decode(logits, table, beam_width=0)
        greedy_text, greedy_score = ctc.decode(logits, table)
        self.assertEqual(beam_text, greedy_text)
        self.assertGreater(greedy_score, 0.5)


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
        from ocr import pipeline
        # ratio for 100px min side must upscale toward DET_LIMIT_SIDE (1280, web runtime)
        chw, (rh, rw, sh, sw) = preprocess(np.zeros((100, 200, 3), dtype=np.uint8))
        self.assertEqual((sh, sw), (100, 200))
        self.assertEqual(chw.shape, (1, 3, rh, rw))
        self.assertGreaterEqual(min(rh, rw), pipeline.DET_LIMIT_SIDE - 32)
        self.assertGreaterEqual(pipeline.DET_LIMIT_SIDE, 1280)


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


class DbPostSplitTest(unittest.TestCase):
    def test_tall_merged_block_splits_into_line_bands(self):
        import cv2  # noqa: F401  (db_post requires cv2)
        from ocr import db_post
        prob = np.zeros((80, 400), dtype=np.float32)
        prob[15:26, 20:380] = 0.9   # line 1
        prob[55:66, 20:380] = 0.9   # line 2
        prob[15:66, 195:206] = 0.9  # bridge merges both into ONE contour
        out = db_post.boxes_from_bitmap(prob, 400, 80)
        self.assertEqual(len(out), 2)
        tops = sorted(min(p[1] for p in q) for q, _s, _c in out)
        self.assertLess(tops[0], 40)
        self.assertGreater(tops[1], 40)
        for q, s, _c in out:
            self.assertGreaterEqual(s, 0.45)

    def test_single_line_block_is_not_split(self):
        import cv2  # noqa: F401
        from ocr import db_post
        prob = np.zeros((80, 400), dtype=np.float32)
        prob[20:65, 30:370] = 0.9   # one tall single line
        out = db_post.boxes_from_bitmap(prob, 400, 80)
        self.assertEqual(len(out), 1)


class PipelineConstantsTest(unittest.TestCase):
    def test_production_defaults(self):
        from ocr import pipeline
        self.assertEqual((pipeline.DET_THRESH, pipeline.DET_BOX_THRESH, pipeline.DET_UNCLIP_RATIO), (0.2, 0.45, 1.4))
        self.assertEqual(pipeline.DET_SCORE_MODE, "slow")
        self.assertEqual(pipeline.DROP_SCORE, 0.5)
        self.assertEqual(pipeline.REC_BEAM_WIDTH, 8)
        self.assertEqual(pipeline.CTC_NUM_CLASSES, 18710)


if __name__ == "__main__":
    unittest.main()
