"""TrOCR handwriting re-read (L5, WEB_PLAN §2b). Off unless models + env enable it.

Targeted re-read for lowConfidence regions. Raw OCR (L1-L4 output) is never
mutated: the re-read lands in `htrText`/`htrScore` region fields as a
suggestion for the review/spelling lanes.

Model layout (models/htr/): encoder.onnx, decoder.onnx, vocab.json,
merges.txt (byte-level BPE, RoBERTa-style, from microsoft/trocr-base-handwritten).
The ONNX exports are produced once with Optimum:
  optimum-cli export onnx -m microsoft/trocr-base-handwritten --task image-to-text <out-dir>
See MODEL_MANIFEST.md for pins and the licensing note (MIT).
"""
import json
import os
import threading
from pathlib import Path

import numpy as np
import onnxruntime as ort

IM_SIZE = 384
IM_MEAN = (0.485, 0.456, 0.406)  # RGB order for TrOCR (processor convention)
IM_STD = (0.229, 0.224, 0.225)
MAX_NEW_TOKENS = 64
DECODER_START_ID = 2   # RoBERTa: </s> doubles as the decoder start token
EOS_ID = 2
PAD_ID = 1
BOS_ID = 0

REQUIRED_FILES = ["encoder.onnx", "decoder.onnx", "vocab.json", "merges.txt"]


def _bytes_to_unicode():
    """GPT-2 byte-level reversible map (identical to RoBERTa byte-BPE)."""
    bs = list(range(ord("!"), ord("~") + 1)) + list(range(ord("¡"), ord("¬") + 1)) + list(range(ord("®"), ord("ÿ") + 1))
    cs = bs[:]
    n = 0
    for b in range(2**8):
        if b not in bs:
            bs.append(b)
            cs.append(2**8 + n)
            n += 1
    return dict(zip(bs, [chr(c) for c in cs]))


class _ByteBpe:
    """Minimal byte-level BPE encode/decode for the TrOCR/RoBERTa vocabulary."""

    def __init__(self, vocab_path: Path, merges_path: Path):
        self.vocab = json.loads(vocab_path.read_text(encoding="utf-8"))
        self.id_to_tok = {v: k for k, v in self.vocab.items()}
        self.byte_encoder = _bytes_to_unicode()
        self.byte_decoder = {v: k for k, v in self.byte_encoder.items()}
        self.bpe_ranks = {}
        for rank, line in enumerate(merges_path.read_text(encoding="utf-8").splitlines()):
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            parts = line.split(" ")
            if len(parts) == 2:
                self.bpe_ranks[(parts[0], parts[1])] = rank
        self._cache = {}

    def _bpe(self, token: str) -> str:
        if token in self._cache:
            return self._cache[token]
        word = list(token)
        while len(word) > 1:
            best, best_rank = None, None
            for a, b in zip(word, word[1:]):
                rank = self.bpe_ranks.get((a, b))
                if rank is not None and (best_rank is None or rank < best_rank):
                    best, best_rank = (a, b), rank
            if best is None:
                break
            first, second = best
            merged = []
            i = 0
            while i < len(word):
                if i < len(word) - 1 and word[i] == first and word[i + 1] == second:
                    merged.append(first + second)
                    i += 2
                else:
                    merged.append(word[i])
                    i += 1
            word = merged
        out = " ".join(word)
        self._cache[token] = out
        return out

    def encode(self, text: str) -> list:
        ids = []
        for token in text.split(" "):
            mapped = "".join(self.byte_encoder[b] for b in token.encode("utf-8"))
            mapped = "Ġ" + mapped if token else mapped
            for piece in self._bpe(mapped).split(" "):
                if piece in self.vocab:
                    ids.append(self.vocab[piece])
        return ids

    def decode(self, ids: list) -> str:
        out = []
        for i in ids:
            tok = self.id_to_tok.get(int(i), "")
            if tok in ("<s>", "</s>", "<pad>"):
                continue
            for piece in tok.split(" "):
                for ch in piece:
                    b = self.byte_decoder.get(ch)
                    if b is not None:
                        out.append(chr(b) if b >= 32 or b == 10 else "")
        return "".join(out).replace("Ġ", " ")


class HtrEngine:
    """Encoder-decoder TrOCR over ORT CPU. Thread-safe like OcrEngine."""

    def __init__(self, models_dir: Path, encoder, decoder, tokenizer: _ByteBpe):
        self.models_dir = models_dir
        self.encoder = encoder
        self.decoder = decoder
        self.tokenizer = tokenizer
        self._lock = threading.RLock()
        self._closed = False

    @classmethod
    def open(cls, models_dir: Path) -> "HtrEngine":
        missing = [n for n in REQUIRED_FILES if not (models_dir / n).is_file()]
        if missing:
            raise RuntimeError(f"HTR setup incomplete: missing files in {models_dir}: {', '.join(missing)}.")
        tokenizer = _ByteBpe(models_dir / "vocab.json", models_dir / "merges.txt")
        opts = ort.SessionOptions()
        threads = os.environ.get("NBAI_HTR_THREADS")
        if threads:
            opts.intra_op_num_threads = max(1, int(threads))
        encoder = ort.InferenceSession(str(models_dir / "encoder.onnx"), sess_options=opts)
        try:
            decoder = ort.InferenceSession(str(models_dir / "decoder.onnx"), sess_options=opts)
        except Exception:
            del encoder
            raise
        return cls(models_dir, encoder, decoder, tokenizer)

    def identity(self) -> str:
        return f"TrOCR-base-handwritten (ONNX, ORT CPU) | files: {', '.join(sorted(REQUIRED_FILES))}"

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def _ensure(self):
        if self._closed:
            raise RuntimeError("The HTR engine is closed.")

    def _pixel_values(self, bgr: np.ndarray) -> np.ndarray:
        h, w = bgr.shape[:2]
        scale = IM_SIZE / max(h, w)
        rw, rh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        resized = np.asarray(
            cv2_resize_bilinear(bgr, rw, rh), dtype=np.float64
        )  # BGR HxWx3
        rgb = resized[:, :, ::-1] * (1.0 / 255.0)
        for c in range(3):
            rgb[:, :, c] = (rgb[:, :, c] - IM_MEAN[c]) / IM_STD[c]
        chw = rgb.transpose(2, 0, 1).astype(np.float32)  # 3xHxW (RGB)
        px = np.zeros((3, IM_SIZE, IM_SIZE), dtype=np.float32)
        px[:, :rh, :rw] = chw  # bottom-right zero pad, aspect preserved
        return px.reshape(1, 3, IM_SIZE, IM_SIZE)

    def reread(self, bgr: np.ndarray):
        """One line crop -> (text, mean token probability)."""
        with self._lock:
            self._ensure()
            px = self._pixel_values(bgr)
            enc_in = {self.encoder.get_inputs()[0].name: px}
            hidden = self.encoder.run(None, enc_in)[0]  # [1, seq, dim]
            dec_in_name = self.decoder.get_inputs()[0].name
            enc_name = None
            for inp in self.decoder.get_inputs():
                if "encoder" in inp.name:
                    enc_name = inp.name
            ids = [DECODER_START_ID]
            probs = []
            for _ in range(MAX_NEW_TOKENS):
                feeds = {dec_in_name: np.array([ids], dtype=np.int64)}
                if enc_name is not None:
                    feeds[enc_name] = hidden
                logits = self.decoder.run(None, feeds)[0][0, -1].astype(np.float64)
                e = np.exp(logits - logits.max())
                probs_dist = e / float(e.sum())
                nxt = int(np.argmax(probs_dist))
                probs.append(float(probs_dist[nxt]))
                if nxt == EOS_ID:
                    break
                ids.append(nxt)
            text = self.tokenizer.decode(ids[1:])
            score = sum(probs) / len(probs) if probs else 0.0
            return text, score


def cv2_resize_bilinear(bgr: np.ndarray, rw: int, rh: int) -> np.ndarray:
    import cv2
    return cv2.resize(bgr, (rw, rh), interpolation=cv2.INTER_LINEAR)
