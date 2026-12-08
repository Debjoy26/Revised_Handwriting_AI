"""Detector preprocessing: DetResizeForTest 736/min + snap32 half-even + ImageNet norm."""
import math
import numpy as np

from .imageops import resize_bilinear

MEAN = (0.485, 0.456, 0.406)  # BGR stored order, matches NormalizeImage+ToCHWImage
STD = (0.229, 0.224, 0.225)


def snap32(w: int, h: int):
    # Python round() is half-even like Math.rint — upstream pairing wins.
    return max(int(round(w / 32.0)) * 32, 32), max(int(round(h / 32.0)) * 32, 32)


def preprocess(bgr: np.ndarray):
    src_h, src_w = bgr.shape[:2]
    ratio = 736.0 / min(src_w, src_h) if min(src_w, src_h) < 736 else 1.0
    rw, rh = int(src_w * ratio), int(src_h * ratio)
    m = max(rw, rh)
    if m > 4000:
        cap = 4000.0 / m
        rw, rh = int(rw * cap), int(rh * cap)
    rw, rh = snap32(rw, rh)
    if rw <= 0 or rh <= 0:
        raise ValueError("Detector resize produced an empty image.")
    resized = resize_bilinear(bgr, rw, rh)
    img = resized.astype(np.float64) * (1.0 / 255.0)
    for c in range(3):
        img[:, :, c] = (img[:, :, c] - MEAN[c]) / STD[c]
    chw = img.transpose(2, 0, 1).astype(np.float32)  # CHW, BGR stored order
    return chw.reshape(1, 3, rh, rw), (rh, rw, src_h, src_w)
