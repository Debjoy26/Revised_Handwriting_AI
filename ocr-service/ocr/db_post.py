"""DB postprocess quad path. Upstream-faithful via cv2+pyclipper (replaces hand-ported Java geometry).

Params from det.yml: thresh 0.2, box_thresh 0.45, unclip_ratio 1.4,
max_candidates 3000, score SLOW (mean over contour). Trim + half-even scale
ported verbatim from DbPostprocess.java.
"""
import cv2
import math
import numpy as np
import pyclipper

from . import pipeline

THRESH = 0.2
BOX_THRESH = 0.45
UNCLIP_RATIO = 1.4
MAX_CANDIDATES = 3000
MIN_SIDE = 3
MIN_SIDE_UNCLIP = 5


def _order_points(pts: np.ndarray) -> np.ndarray:
    """TL,TR,BR,BL (same convention as get_mini_boxes / order_points_clockwise)."""
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    tl = pts[np.argmin(s)]
    br = pts[np.argmax(s)]
    tr = pts[np.argmin(d)]
    bl = pts[np.argmax(d)]
    return np.array([tl, tr, br, bl], dtype=np.float64)


def _mini_side(box: np.ndarray) -> float:
    e01 = float(np.hypot(*(box[1] - box[0])))
    e03 = float(np.hypot(*(box[3] - box[0])))
    return min(e01, e03)


def _box_score_slow(prob: np.ndarray, contour: np.ndarray) -> float:
    mask = np.zeros_like(prob, dtype=np.uint8)
    cv2.fillPoly(mask, [contour.astype(np.int32)], 1)
    vals = prob[mask == 1]
    return float(vals.mean()) if vals.size else 0.0


def _unclip(box: np.ndarray):
    area = abs(float(cv2.contourArea(box.astype(np.float32))))
    peri = float(cv2.arcLength(box.astype(np.float32), True))
    if peri <= 0:
        return None
    dist = area * UNCLIP_RATIO / peri
    pco = pyclipper.PyclipperOffset()
    pco.AddPath([(float(x), float(y)) for x, y in box], pyclipper.JT_ROUND, pyclipper.ET_CLOSEDPOLYGON)
    try:
        out = pco.Execute(dist)
    except Exception:
        return None
    if not out:
        return None
    biggest = max(out, key=lambda p: abs(float(cv2.contourArea(np.array(p, dtype=np.float32)))))
    return np.array(biggest, dtype=np.float64)


def _long_axis(q: np.ndarray):
    a = q[1] - q[0]
    b = q[3] - q[0]
    d = a if float(np.hypot(*a)) >= float(np.hypot(*b)) else b
    n = float(np.hypot(*d))
    u = d / n
    if u[0] < 0 or (u[0] == 0 and u[1] < 0):
        u = -u
    return u


def _proj_min(q: np.ndarray, axis: np.ndarray) -> float:
    return float((q @ axis).min())


def _proj_max(q: np.ndarray, axis: np.ndarray) -> float:
    return float((q @ axis).max())


def trim_padding_into_neighbor_cores(quads: list) -> None:
    """Verbatim port of DbPostprocess.trimPaddingIntoNeighborCores (in place)."""
    n = len(quads)
    for i in range(n):
        core = quads[i][2]
        if core is None:
            continue
        u = _long_axis(core)
        v = np.array([-u[1], u[0]])
        a0, a1 = _proj_min(core, u), _proj_max(core, u)
        b0, b1 = _proj_min(core, v), _proj_max(core, v)
        e = quads[i][0]
        pu = e @ u
        big0, big1 = float(pu.min()), float(pu.max())
        new_start, new_end = big0, big1
        for j in range(n):
            if j == i or quads[j][2] is None:
                continue
            cj = quads[j][2]
            uj = _long_axis(cj)
            if abs(float(u @ uj)) < math.cos(math.radians(15)):
                continue
            c0, c1 = _proj_min(cj, v), _proj_max(cj, v)
            if min(b1, c1) - max(b0, c0) <= 0.25 * min(b1 - b0, c1 - c0):
                continue
            j0, j1 = _proj_min(cj, u), _proj_max(cj, u)
            if j1 > big0 and j0 < a0:
                new_start = max(new_start, min(j1, a0))
            if j0 < big1 and j1 > a1:
                new_end = min(new_end, max(j0, a1))
        if new_start == big0 and new_end == big1:
            continue
        mid = (big0 + big1) / 2
        for k in range(4):
            target = new_start if pu[k] < mid else new_end
            shift = target - pu[k]
            e[k][0] = round(e[k][0] + u[0] * shift)
            e[k][1] = round(e[k][1] + u[1] * shift)


def _near_axis_aligned(quad: np.ndarray, max_deg: float = 15.0) -> bool:
    u = _long_axis(quad)
    return abs(float(u[1])) <= math.sin(math.radians(max_deg))


def _row_bands(prob: np.ndarray, x0: int, x1: int, y0: int, y1: int):
    """Line bands inside a box's bounding rect via the prob-map row profile."""
    prof = prob[y0:y1, x0:x1].mean(axis=1)
    if prof.size == 0:
        return []
    t = float(prof.max()) * pipeline.LINE_SPLIT_T
    on = prof > t
    bands = []
    start, gap = None, 0
    for i, v in enumerate(on):
        if v:
            if start is None:
                start = i
            gap = 0
        elif start is not None:
            gap += 1
            if gap >= pipeline.LINE_SPLIT_GAP_ROWS:
                bands.append((start, i - gap + 1))
                start, gap = None, 0
    if start is not None:
        bands.append((start, len(on)))
    return [(a, b) for a, b in bands if b - a >= pipeline.LINE_SPLIT_MIN_ROWS]


def _scale_quad(quad_map: np.ndarray, w: int, h: int, dest_w: int, dest_h: int) -> np.ndarray:
    scaled = np.empty((4, 2), dtype=np.float64)
    for k in range(4):
        scaled[k][0] = min(max(float(round(quad_map[k][0] / w * dest_w)), 0.0), float(dest_w))
        scaled[k][1] = min(max(float(round(quad_map[k][1] / h * dest_h)), 0.0), float(dest_h))
    return scaled


def boxes_from_bitmap(prob: np.ndarray, dest_w: int, dest_h: int):
    """Returns list of (quad4x2 float64 in dest pixels, score, core4x2 or None)."""
    h, w = prob.shape
    bitmap = (prob > THRESH).astype(np.uint8) * 255
    contours, _ = cv2.findContours(bitmap, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    # Top-left scan order like the Java tracer (cap order only matters past 3000).
    contours = sorted(contours, key=lambda c: (int(c[:, 0, 1].min()), int(c[:, 0, 0].min())))
    out = []
    for contour in contours[:MAX_CANDIDATES]:
        if len(contour) < 3:
            continue
        rect = cv2.minAreaRect(contour)
        (cx, cy), (bw, bh), _ang = rect
        if min(bw, bh) < MIN_SIDE:
            continue
        box = cv2.boxPoints(rect)
        quad_map = _order_points(box)
        score = _box_score_slow(prob, contour[:, 0, :])
        if score < BOX_THRESH:
            continue
        expanded = _unclip(quad_map)
        if expanded is None or len(expanded) < 3:
            continue
        rect2 = cv2.minAreaRect(expanded.astype(np.float32))
        (_, _), (bw2, bh2), _ = rect2
        if min(bw2, bh2) < MIN_SIDE_UNCLIP:
            continue
        quad2 = _order_points(cv2.boxPoints(rect2))
        # L3 line-split pass: DB merges tight adjacent lines into one contour;
        # cut tall paragraph-shaped boxes back into per-line bands.
        short2, long2 = (min(bw2, bh2), max(bw2, bh2))
        replaced = False
        if (
            short2 >= pipeline.LINE_SPLIT_MIN_SHORT
            and long2 / short2 >= pipeline.LINE_SPLIT_MIN_ASPECT
            and _near_axis_aligned(quad2)
        ):
            xs, ys = quad2[:, 0], quad2[:, 1]
            x0 = max(int(math.floor(xs.min())), 0)
            x1 = min(int(math.ceil(xs.max())), w)
            y0 = max(int(math.floor(ys.min())), 0)
            y1 = min(int(math.ceil(ys.max())), h)
            if y1 - y0 >= 2 * pipeline.LINE_SPLIT_MIN_ROWS:
                bands = _row_bands(prob, x0, x1, y0, y1)
                if len(bands) >= 2:
                    for a, b in bands:
                        band_rect = np.array(
                            [[x0, y0 + a], [x1, y0 + a], [x1, y0 + b], [x0, y0 + b]], dtype=np.float64
                        )
                        band_score = _box_score_slow(prob, band_rect.astype(np.int32))
                        if band_score < BOX_THRESH:
                            continue
                        out.append([_scale_quad(band_rect, w, h, dest_w, dest_h), band_score, None])
                    replaced = True
        if not replaced:
            # Half-even scale like Math.rint (Python round is half-even for .5 on floats via banker's? use round-half-even explicitly).
            scaled = _scale_quad(quad2, w, h, dest_w, dest_h)
            core = np.empty((4, 2), dtype=np.float64)
            for k in range(4):
                core[k][0] = float(quad_map[k][0] / w * dest_w)
                core[k][1] = float(quad_map[k][1] / h * dest_h)
            out.append([scaled, score, core])
    trim_padding_into_neighbor_cores(out)
    return out
