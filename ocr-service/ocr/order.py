"""Tilt-aware reading order. Direct port of ReadingOrder.java (WORD_GAP=0.6)."""
import math

WORD_GAP = 0.6


def _edge(p, a, b):
    return math.hypot(p[b][0] - p[a][0], p[b][1] - p[a][1])


def dominant_angle(polys):
    sc = ss = 0.0
    for p in polys:
        e01, e03 = _edge(p, 0, 1), _edge(p, 0, 3)
        ln, wid = max(e01, e03), min(e01, e03)
        if wid <= 0 or ln / wid < 2:
            continue
        dx, dy = (p[1][0] - p[0][0], p[1][1] - p[0][1]) if e01 >= e03 else (p[3][0] - p[0][0], p[3][1] - p[0][1])
        a = math.atan2(dy, dx)
        sc += ln * math.cos(2 * a)
        ss += ln * math.sin(2 * a)
    if sc == 0 and ss == 0:
        for p in polys:
            e01, e03 = _edge(p, 0, 1), _edge(p, 0, 3)
            ln = max(e01, e03)
            dx, dy = (p[1][0] - p[0][0], p[1][1] - p[0][1]) if e01 >= e03 else (p[3][0] - p[0][0], p[3][1] - p[0][1])
            a = math.atan2(dy, dx)
            sc += ln * math.cos(2 * a)
            ss += ln * math.sin(2 * a)
    return 0.0 if (sc == 0 and ss == 0) else math.atan2(ss, sc) / 2


def group(polys):
    n = len(polys)
    if n == 0:
        return []
    theta = dominant_angle(polys)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    uc, vc, u0, u1, thick = [0.0] * n, [0.0] * n, [0.0] * n, [0.0] * n, [0.0] * n
    for i, p in enumerate(polys):
        us = [q[0] * cos_t + q[1] * sin_t for q in p]
        vs = [-q[0] * sin_t + q[1] * cos_t for q in p]
        u0[i], u1[i] = min(us), max(us)
        uc[i], vc[i] = sum(us) / len(p), sum(vs) / len(p)
        thick[i] = min(_edge(p, 0, 1), _edge(p, 0, 3))
    by_v = sorted(range(n), key=lambda i: vc[i])
    rows, row, row_v, row_t = [], None, 0.0, 0.0
    for i in by_v:
        if row is not None and abs(vc[i] - row_v) < 0.5 * min(thick[i], row_t):
            row.append(i)
            row_v = (row_v * (len(row) - 1) + vc[i]) / len(row)
            row_t = min(row_t, thick[i])
        else:
            row = [i]
            rows.append(row)
            row_v, row_t = vc[i], thick[i]
    lines = []
    for r in rows:
        r.sort(key=lambda i: uc[i])
        cur, prev = [], -1
        for i in r:
            if prev >= 0 and u0[i] - u1[prev] > WORD_GAP * max(thick[i], thick[prev]):
                lines.append(cur)
                cur = []
            cur.append(i)
            prev = i
        lines.append(cur)
    return lines
