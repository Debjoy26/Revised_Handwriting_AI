"""Detector preprocessing: DetResizeForTest limit/min + snap32 half-even + ImageNet norm."""
import math
import os
import numpy as np

from . import pipeline
from .imageops import resize_bilinear


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default

MEAN = (0.485, 0.456, 0.406)  # BGR stored order, matches NormalizeImage+ToCHWImage
STD = (0.229, 0.224, 0.225)


def snap32(w: int, h: int):
    # Python round() is half-even like Math.rint — upstream pairing wins.
    return max(int(round(w / 32.0)) * 32, 32), max(int(round(h / 32.0)) * 32, 32)


def preprocess(bgr: np.ndarray, limit_side: float = None):
    limit = float(limit_side) if limit_side is not None else float(pipeline.DET_LIMIT_SIDE)
    max_side = _int_env("NBAI_DET_MAX_SIDE", pipeline.DET_MAX_SIDE)
    max_pixels = _int_env("NBAI_DET_MAX_PIXELS", pipeline.DET_MAX_PIXELS)
    src_h, src_w = bgr.shape[:2]
    scale = limit / min(src_w, src_h) if min(src_w, src_h) < limit else 1.0
    longest = max(src_w, src_h)
    if scale * longest > max_side and longest > 0:
        scale = float(max_side) / longest
    projected = (src_w * scale) * (src_h * scale)
    if max_pixels > 0 and projected > max_pixels:
        scale *= (float(max_pixels) / projected) ** 0.5
    rw, rh = max(1, int(src_w * scale)), max(1, int(src_h * scale))
    rw, rh = snap32(rw, rh)
    if rw <= 0 or rh <= 0:
        raise ValueError("Detector resize produced an empty image.")
    resized = resize_bilinear(bgr, rw, rh)
    img = resized.astype(np.float64) * (1.0 / 255.0)
    for c in range(3):
        img[:, :, c] = (img[:, :, c] - MEAN[c]) / STD[c]
    chw = img.transpose(2, 0, 1).astype(np.float32)  # CHW, BGR stored order
    return chw.reshape(1, 3, rh, rw), (rh, rw, src_h, src_w)
