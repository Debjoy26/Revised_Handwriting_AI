"""Image decode + EXIF + resize/warp helpers (cv2-backed port of ImageOps.java).

BGR byte arrays, row-major, top-left origin — same contract as PixelImage.
Bilinear/warp use OpenCV INTER_LINEAR/INTER_CUBIC + BORDER_REPLICATE, which is
what the Java port replicates (coordinate mapping src=(dst+0.5)*scale-0.5).
"""
import cv2
import numpy as np
from PIL import Image, ImageOps as PilOps


def decode_apply_exif(path_or_bytes) -> np.ndarray:
    """Decode JPEG/PNG to BGR uint8 HxWx3, EXIF orientation applied. Alpha over black."""
    if isinstance(path_or_bytes, (bytes, bytearray)):
        import io
        img = Image.open(io.BytesIO(bytes(path_or_bytes)))
    else:
        img = Image.open(path_or_bytes)
    img = PilOps.exif_transpose(img)
    if img.mode == "RGBA":
        bg = Image.new("RGB", img.size, (0, 0, 0))
        bg.paste(img, mask=img.split()[3])
        img = bg
    elif img.mode == "LA":
        bg = Image.new("RGB", img.size, (0, 0, 0))
        bg.paste(img.convert("RGB"), mask=img.split()[1])
        img = bg
    else:
        img = img.convert("RGB")
    rgb = np.asarray(img, dtype=np.uint8)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def resize_bilinear(bgr: np.ndarray, dst_w: int, dst_h: int) -> np.ndarray:
    return cv2.resize(bgr, (dst_w, dst_h), interpolation=cv2.INTER_LINEAR)


def warp_quad_bicubic(bgr: np.ndarray, quad: np.ndarray, dst_w: int, dst_h: int) -> np.ndarray:
    """quad: 4x2 TL/TR/BR/BL in source pixels. Matches CropOps.rotateCrop warp."""
    rect = np.array([[0, 0], [dst_w, 0], [dst_w, dst_h], [0, dst_h]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(quad.astype(np.float32), rect)
    return cv2.warpPerspective(
        bgr, m, (dst_w, dst_h),
        flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE,
    )


def rot90_ccw(bgr: np.ndarray) -> np.ndarray:
    return np.rot90(bgr, k=1).copy()  # matches ImageOps.rot90 / np.rot90


def rotate_crop(bgr: np.ndarray, quad: np.ndarray):
    """Perspective-crop quad TL/TR/BR/BL; rotate 90 CCW when h/w >= 1.5. Returns (crop, rotated)."""
    def norm(a, b):
        return float(np.hypot(b[0] - a[0], b[1] - a[1]))
    w = int(max(norm(quad[0], quad[1]), norm(quad[2], quad[3])))
    h = int(max(norm(quad[0], quad[3]), norm(quad[1], quad[2])))
    if w <= 0 or h <= 0:
        raise ValueError("Degenerate crop region.")
    h0 = h
    warped = warp_quad_bicubic(bgr, quad, w, h)
    if h / w >= 1.5:
        warped = rot90_ccw(warped)
        w, h = h, w
    return warped, (h0 != h)
