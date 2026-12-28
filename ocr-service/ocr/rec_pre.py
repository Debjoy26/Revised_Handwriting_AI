"""Recognizer preprocessing: resize_norm_img standard CTC path (height 48, pad right 0.0)."""
import math
import os

import numpy as np

from .imageops import resize_bilinear

REC_HEIGHT = 48
BASE_WH_RATIO = 320.0 / 48.0


def _max_ratio_cap() -> float:
    try:
        v = float(os.environ.get("NBAI_REC_MAX_RATIO", "") or 40.0)
        return max(BASE_WH_RATIO, v)
    except (TypeError, ValueError):
        return 40.0


def preprocess(bgr: np.ndarray):
    h, w = bgr.shape[:2]
    if w <= 0 or h <= 0:
        raise ValueError("Empty crop image.")
    ratio = w / h
    # Cap extreme aspect-ratio stretch (e.g. a 3500x3 merged strip): without a cap,
    # ratio ~1000 builds a 48,000px-wide tensor and explodes CPU/RAM on rec+CTC.
    max_ratio = min(max(BASE_WH_RATIO, ratio), _max_ratio_cap())
    img_w = max(int(REC_HEIGHT * max_ratio), 1)
    resized_w = min(math.ceil(REC_HEIGHT * ratio), img_w)
    if resized_w <= 0:
        raise ValueError("Crop too narrow to resize.")
    resized = resize_bilinear(bgr, resized_w, REC_HEIGHT).astype(np.float32)
    normed = (resized * (1.0 / 255.0) - 0.5) / 0.5  # BGR kept as-is
    chw = np.zeros((3, REC_HEIGHT, img_w), dtype=np.float32)
    chw[:, :, :resized_w] = normed.transpose(2, 0, 1)
    return chw.reshape(1, 3, REC_HEIGHT, img_w), img_w
