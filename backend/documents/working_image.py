"""Working-image render: original bytes + prep -> working PNG bytes.

Same operation order as desktop WorkingImage: quarter turns -> straighten
(bicubic, white fill, expanded canvas) -> crop (clamped). Prep that changes
clears the page's OCR results; callers enforce the edited-text confirm.
"""
import cv2
import math
import numpy as np

VALID_TURNS = (0, 1, 2, 3)
FINE_LIMIT = 10.0


def default_prep() -> dict:
    return {"quarterTurnsCw": 0, "fineDegrees": 0.0, "crop": None}


def normalize_prep(raw) -> dict:
    prep = default_prep()
    if isinstance(raw, dict):
        if raw.get("quarterTurnsCw") in (0, 1, 2, 3):
            prep["quarterTurnsCw"] = raw["quarterTurnsCw"]
        try:
            fine = float(raw.get("fineDegrees", 0.0))
        except (TypeError, ValueError):
            fine = 0.0
        prep["fineDegrees"] = max(-FINE_LIMIT, min(FINE_LIMIT, fine))
        crop = raw.get("crop")
        if crop is not None:
            try:
                x0, y0, x1, y1 = (int(crop[0]), int(crop[1]), int(crop[2]), int(crop[3]))
            except (TypeError, ValueError, IndexError):
                raise ValueError("crop must be [x0,y0,x1,y1]")
            if min(x0, y0) < 0 or x1 <= x0 or y1 <= y0:
                raise ValueError("crop must be ordered and non-negative with x1>x0, y1>y0")
            prep["crop"] = [x0, y0, x1, y1]
    return prep


def frame_size(w: int, h: int, turns: int, fine: float):
    if turns % 2 == 1:
        w, h = h, w
    theta = math.radians(fine)
    cos_t, sin_t = abs(math.cos(theta)), abs(math.sin(theta))
    return max(int(math.ceil(w * cos_t + h * sin_t)), 1), max(int(math.ceil(w * sin_t + h * cos_t)), 1)


def render(image_bytes: bytes, prep: dict):
    """Returns (png_bytes, width, height) of the working image."""
    prep = normalize_prep(prep)
    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None:
        raise ValueError("unreadable image")
    turns = prep["quarterTurnsCw"]
    for _ in range(turns % 4):
        bgr = cv2.rotate(bgr, cv2.ROTATE_90_CLOCKWISE)
    fine = prep["fineDegrees"]
    if fine:
        h, w = bgr.shape[:2]
        nw, nh = frame_size(w, h, 0, fine)
        m = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), fine, 1.0)  # +angle = CCW in OpenCV
        m[0, 2] += (nw - w) / 2.0
        m[1, 2] += (nh - h) / 2.0
        bgr = cv2.warpAffine(bgr, m, (nw, nh), flags=cv2.INTER_CUBIC,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
    crop = prep["crop"]
    if crop is not None:
        h, w = bgr.shape[:2]
        x0, y0, x1, y1 = crop
        x0, y0 = max(x0, 0), max(y0, 0)
        x1, y1 = min(x1, w), min(y1, h)
        if x1 <= x0 or y1 <= y0:
            raise ValueError("crop is outside the image")
        bgr = bgr[y0:y1, x0:x1]
    ok, buf = cv2.imencode(".png", bgr)
    if not ok:
        raise ValueError("could not encode working image")
    h, w = bgr.shape[:2]
    return buf.tobytes(), w, h


def crop_polygon(working_png: bytes, polygon) -> bytes:
    """Perspective-crop one region quad out of a rendered working image (PNG bytes)."""
    import numpy as np

    arr = np.frombuffer(working_png, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None:
        raise ValueError("unreadable working image")
    try:
        quad = np.array([[float(x), float(y)] for x, y in polygon], dtype=np.float64)
    except (TypeError, ValueError):
        raise ValueError("bad polygon")
    if quad.shape != (4, 2):
        raise ValueError("polygon must have 4 points")

    def norm(a, b):
        return float(np.hypot(b[0] - a[0], b[1] - a[1]))

    w = int(max(norm(quad[0], quad[1]), norm(quad[2], quad[3])))
    h = int(max(norm(quad[0], quad[3]), norm(quad[1], quad[2])))
    if w <= 0 or h <= 0:
        raise ValueError("degenerate region")
    rect = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(quad.astype(np.float32), rect)
    warped = cv2.warpPerspective(
        bgr, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )
    if h / w >= 1.5:
        warped = np.rot90(warped, k=1).copy()
    ok, buf = cv2.imencode(".png", warped)
    if not ok:
        raise ValueError("could not encode crop")
    return buf.tobytes()
