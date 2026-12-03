"""Overlay renderer for `stream?overlay=1`, snapshots and the annotated test MP4.

    draw_overlay(image, zones, tracks, track_labels=None, zone_states=None, roi=None, copy=True) -> image

Kept calm on purpose (it matches the console's own overlay): thin, half-transparent outlines and boxes;
no plates or track ids on the video; a small chip only for a car that matters (yellow-zone timer, amount
owed in a paid space); small zone labels that are skipped where they would collide with a chip or another
label. Yellow zones are drawn loud (yellow on a dark halo, whole outline in the marking's pattern: 1.4 solid,
1.10 dashed, 1.17 zigzag; orange while counting, red on a violation); spaces are grey outlines,
green when taken, red when the car owes; gates are a line with an arrow towards the "in" side.
Text uses OpenCV's Latin font, so labels stay ASCII.
"""
from __future__ import annotations

import math
from typing import Iterable, Sequence

import cv2
import numpy as np

from engine.types import Point, Track, Zone

# BGR
YELLOW = (0, 210, 255)
GREEN = (80, 200, 60)
RED = (60, 60, 230)
ORANGE = (0, 140, 255)
WHITE = (255, 255, 255)
GREY = (170, 170, 170)
DARK = (25, 25, 25)
CYAN = (230, 200, 40)

STATE_COLOURS = {"ok": GREEN, "free": GREEN, "occupied": RED, "counting": YELLOW, "warning": ORANGE,
                 "violation": RED, "billable": RED, "grace": YELLOW, "paused": GREY,
                 "taken": GREEN, "due": RED}


def _scale(img: np.ndarray) -> float:
    return max(0.5, min(img.shape[0], img.shape[1]) / 720.0)


def _pts(poly: Sequence[Point]) -> np.ndarray:
    return np.array([[int(round(x)), int(round(y))] for x, y in poly], np.int32)


def _edges(poly: Sequence[Point], closed: bool = True):
    n = len(poly)
    for i in range(n if closed else n - 1):
        yield poly[i], poly[(i + 1) % n]


def dashed_line(img, a: Point, b: Point, colour, thick: int, dash: float, gap: float) -> None:
    L = math.dist(a, b)
    if L < 1:
        return
    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
    t = 0.0
    while t < L:
        e = min(L, t + dash)
        p = (int(a[0] + ux * t), int(a[1] + uy * t))
        q = (int(a[0] + ux * e), int(a[1] + uy * e))
        cv2.line(img, p, q, colour, thick, cv2.LINE_AA)
        t = e + gap


def zigzag_line(img, a: Point, b: Point, colour, thick: int, step: float, amp: float) -> None:
    L = math.dist(a, b)
    if L < 1:
        return
    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
    nx, ny = -uy, ux
    n = max(2, int(L / step))
    pts = []
    for i in range(n + 1):
        t = L * i / n
        off = 0 if i in (0, n) else (amp if i % 2 else -amp)
        pts.append((int(a[0] + ux * t + nx * off), int(a[1] + uy * t + ny * off)))
    cv2.polylines(img, [np.array(pts, np.int32)], False, colour, thick, cv2.LINE_AA)


def _fill(img, poly, colour, alpha: float) -> None:
    if len(poly) < 3 or alpha <= 0:
        return
    x, y, w, h = cv2.boundingRect(_pts(poly))
    H, W = img.shape[:2]
    x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
    if x1 <= x0 or y1 <= y0:
        return
    roi = img[y0:y1, x0:x1]
    over = roi.copy()
    cv2.fillPoly(over, [_pts(poly) - np.array([x0, y0])], colour, cv2.LINE_AA)
    cv2.addWeighted(over, alpha, roi, 1 - alpha, 0, dst=roi)


Rect = tuple[int, int, int, int]
FONT = cv2.FONT_HERSHEY_SIMPLEX


def _measure(s: str, scale: float, thick: int = 1) -> tuple[int, int, int]:
    (tw, th), base = cv2.getTextSize(s, FONT, scale, thick)
    return tw, th, base


def _hits(r: Rect, placed: list[Rect] | None, pad: int = 2) -> bool:
    if not placed:
        return False
    x0, y0, x1, y1 = r
    return any(x0 < b[2] + pad and b[0] < x1 + pad and y0 < b[3] + pad and b[1] < y1 + pad for b in placed)


def text(img, s: str, org: tuple[int, int], colour=WHITE, scale: float = 0.5, bg=DARK, thick: int = 1,
         placed: list[Rect] | None = None, tries: Sequence[tuple[int, int]] = (), force: bool = True) -> Rect | None:
    """Draw `s` with its baseline-left at `org` (clamped into the image). With `placed`, the label avoids the
    rectangles already there: it tries `org`, then each of `tries`; if every spot is taken it is drawn at
    `org` anyway (force) or skipped (returns None). The drawn rectangle is appended to `placed`."""
    s = s.encode("ascii", "replace").decode()
    tw, th, base = _measure(s, scale, thick)
    H, W = img.shape[:2]

    def rect_at(o: tuple[int, int]) -> Rect:
        x = max(0, min(W - tw - 4, int(o[0])))
        y = max(th + 4, min(H - 2, int(o[1])))
        return x, y - th - 4, x + tw + 4, y + base

    spots = [rect_at(org)] + [rect_at(o) for o in tries]
    r = next((c for c in spots if not _hits(c, placed)), None)
    if r is None:
        if not force:
            return None
        r = spots[0]
    if bg is not None:
        cv2.rectangle(img, (r[0], r[1]), (r[2], r[3]), bg, -1)
    cv2.putText(img, s, (r[0] + 2, r[3] - base - 2), FONT, scale, colour, thick, cv2.LINE_AA)
    if placed is not None:
        placed.append(r)
    return r


def _thin(k: float) -> int:
    return 1 if k < 1.4 else 2


def draw_zone(img: np.ndarray, z: Zone, state: str | None = None) -> None:
    """Outlines only, thin; labels are drawn separately (zone_label) so they can dodge each other."""
    k = _scale(img)
    th = _thin(k)
    poly = z.polygon
    if z.kind == "gate":
        if len(poly) < 2:
            return
        a, b = poly[0], poly[1]
        cv2.line(img, _pts([a])[0].tolist(), _pts([b])[0].tolist(), CYAN, th, cv2.LINE_AA)
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        L = max(1.0, math.dist(a, b))
        ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
        # "left" of a→b in image coordinates (y down) is (uy, -ux)
        lx, ly = uy, -ux
        if z.params.get("in_side", "left") == "right":
            lx, ly = -lx, -ly
        alen = 28 * k
        tip = (int(mid[0] + lx * alen), int(mid[1] + ly * alen))
        cv2.arrowedLine(img, (int(mid[0]), int(mid[1])), tip, CYAN, th, cv2.LINE_AA, tipLength=0.3)
        return
    if len(poly) < 3:
        return
    if z.kind == "space":
        col = STATE_COLOURS.get(state, GREY) if state else GREY
        if state:
            _fill(img, poly, col, 0.10)
        cv2.polylines(img, [_pts(poly)], True, col, th, cv2.LINE_AA)
        return
    if z.kind == "boundary":
        for a, b in _edges(poly):
            dashed_line(img, a, b, GREY, 1, 10 * k, 8 * k)
        return
    draw_yellow(img, z, state)


# Yellow zones must read on busy video, on asphalt and light concrete alike: a strong yellow outline over a
# dark halo, in the zone's own marking pattern (the whole border: 1.4 solid, 1.10 dashed, 1.17 zigzag), and a
# light fill. Orange while a car is counting, red while a violation is active. Drawn straight onto the frame
# (not into the faint layer), with plain cv2 lines: no blur, cheap on a weak PC.
YL_YELLOW = (26, 210, 255)
YL_COUNT = (31, 138, 255)
YL_DUE = (48, 59, 255)
HALO = (12, 18, 20)


def yellow_colour(state: str | None):
    if state == "violation":
        return YL_DUE
    if state in ("counting", "warning"):
        return YL_COUNT
    return YL_YELLOW


def _yl_stroke(img, z: Zone, col, thick: int, k: float) -> None:
    poly = z.polygon
    if z.kind == "yellow_1_10":
        for a, b in _edges(poly):
            dashed_line(img, a, b, col, thick, 16 * k, 10 * k)
    elif z.kind == "yellow_1_17":
        short = min((math.dist(a, b) for a, b in _edges(poly)), default=40.0)
        step = max(8.0 * k, min(24.0 * k, short / 4))
        for a, b in _edges(poly):
            zigzag_line(img, a, b, col, thick, step, step * 0.45)
    else:
        cv2.polylines(img, [_pts(poly)], True, col, thick, cv2.LINE_AA)


def draw_yellow(img: np.ndarray, z: Zone, state: str | None = None) -> None:
    if len(z.polygon) < 3:
        return
    k = _scale(img)
    col = yellow_colour(state)
    _fill(img, z.polygon, col, 0.22 if state == "violation" else 0.12)
    th = max(2, int(round(2.2 * k)))
    _yl_stroke(img, z, HALO, th + max(2, int(round(2 * k))), k)
    _yl_stroke(img, z, col, th, k)


SHORT = {"yellow_1_4": "1.4", "yellow_1_10": "1.10", "yellow_1_17": "1.17"}


def zone_label(img: np.ndarray, z: Zone, placed: list[Rect], state: str | None = None) -> None:
    """A small label; skipped where it would cover a chip or another label."""
    if z.kind == "boundary" or len(z.polygon) < 2:
        return
    k = _scale(img)
    sc = 0.36 * k
    poly = z.polygon
    if z.kind == "gate":
        a, b = poly[0], poly[1]
        mid = (int((a[0] + b[0]) / 2) + 6, int((a[1] + b[1]) / 2) - 6)
        text(img, z.label, mid, CYAN, sc, placed=placed, force=False)
        return
    x1 = int(min(p[0] for p in poly))
    y1 = int(min(p[1] for p in poly))
    _, th, _ = _measure("A", sc)
    if z.kind == "space":
        # inside the bay, top-left, under its top edge; the bay below/above is the fallback
        top = sorted(poly, key=lambda p: p[1])[:2]
        tx = int(min(p[0] for p in top)) + int(4 * k)
        ty = int(max(p[1] for p in top)) + th + int(6 * k)
        fg = STATE_COLOURS.get(state, WHITE) if state else WHITE
        y2 = int(max(p[1] for p in poly))
        text(img, z.label, (tx, ty), fg, sc, placed=placed, tries=[(tx, y2 - int(4 * k))], force=False)
        return
    # one compact chip per yellow zone ("1.4" / "1.10" / "1.17"), state-coloured, dodging other labels
    cx = int(sum(p[0] for p in poly) / len(poly))
    cy = int(sum(p[1] for p in poly) / len(poly))
    top = min(poly, key=lambda p: p[1] + p[0] * 0.05)
    tx, ty = int(top[0]), int(top[1])
    sc = max(0.42, 0.42 * k)
    bg = yellow_colour(state)
    fg = WHITE if state == "violation" else HALO
    r = text(img, SHORT.get(z.kind, z.label), (tx, ty - int(4 * k)), fg, sc, bg=bg, thick=max(1, int(k)),
             placed=placed, tries=[(tx, ty + th + int(8 * k)), (cx - int(12 * k), cy), (x1 - int(30 * k), ty)], force=True)
    if r is not None:
        cv2.rectangle(img, (r[0] - 1, r[1] - 1), (r[2], r[3]), HALO, 1)


def describe(t: Track) -> str:
    parts = [t.cls.value]
    if t.attrs is not None:
        if t.attrs.body.value != "unknown":
            parts.append(t.attrs.body.value)
        if t.attrs.colour.value != "unknown":
            parts.append(t.attrs.colour.value)
    return " . ".join(parts)


def draw_track(img: np.ndarray, t: Track, extra: str | None = None, state: str | None = None,
               placed: list[Rect] | None = None) -> None:
    """A thin box; a chip with `extra` (timer / amount) above it when the car matters. No plate, no id:
    plates belong in the tables, not on the video."""
    draw_box(img, t, state)
    if extra:
        track_chip(img, t, extra, state, placed)


def draw_box(img: np.ndarray, t: Track, state: str | None = None) -> None:
    k = _scale(img)
    if state:
        col = STATE_COLOURS.get(state, WHITE)
    else:
        col = WHITE if t.stationary_since is not None else GREY
    x1, y1, x2, y2 = (int(round(v)) for v in t.bbox)
    loud = state in ("counting", "warning", "violation")   # a yellow-zone timer; parked cars stay 1 px
    cv2.rectangle(img, (x1, y1), (x2, y2), col, _thin(k) if loud else 1, cv2.LINE_AA)


def track_chip(img: np.ndarray, t: Track, s: str, state: str | None, placed: list[Rect] | None) -> Rect | None:
    k = _scale(img)
    sc = 0.42 * k
    tw, th, _ = _measure(s, sc)
    x1, y1, x2, y2 = (int(round(v)) for v in t.bbox)
    cx = (x1 + x2) // 2 - tw // 2 - 2
    fg = STATE_COLOURS.get(state, WHITE) if state else WHITE
    step = th + 8
    tries = [(cx, y1 + th + 6), (cx, y1 - 3 - step), (cx, y2 - 4)]
    return text(img, s, (cx, y1 - 3), fg, sc, bg=DARK, placed=placed, tries=tries, force=True)


FAINT = 0.55   # opacity of outlines and boxes


def draw_overlay(image: np.ndarray, zones: Iterable[Zone] = (), tracks: Iterable[Track] = (),
                 track_labels: dict[int, str] | None = None, zone_states: dict[int, str] | None = None,
                 track_states: dict[int, str] | None = None, roi=None, header: str | None = None,
                 copy: bool = True) -> np.ndarray:
    img = image.copy() if copy else image
    zs = zone_states or {}
    zones = list(zones)
    tracks = list(tracks)
    tl = track_labels or {}
    ts = track_states or {}
    # 1) outlines and boxes on one layer, blended once so they stay light
    layer = img.copy()
    for z in zones:
        if not z.kind.startswith("yellow"):
            draw_zone(layer, z, zs.get(z.id))
    if roi is not None:
        x1, y1, x2, y2 = (int(v) for v in roi)
        for a, b in _edges([(x1, y1), (x2, y1), (x2, y2), (x1, y2)]):
            dashed_line(layer, a, b, GREY, 1, 6, 6)
    for t in tracks:
        draw_box(layer, t, ts.get(t.track_id))
    cv2.addWeighted(layer, FAINT, img, 1 - FAINT, 0, dst=img)
    # yellow zones at full strength, over the faint layer; a zone without an explicit state takes the
    # loudest state of the timed cars standing in it (bottom-centre of the box inside the polygon)
    loud = [(t, ts[t.track_id]) for t in tracks if ts.get(t.track_id) in ("counting", "warning", "violation")]
    for z in zones:
        if not z.kind.startswith("yellow"):
            continue
        st = zs.get(z.id)
        if st is None and loud and len(z.polygon) >= 3:
            cnt = _pts(z.polygon)
            for t, s in loud:
                foot = (float((t.bbox[0] + t.bbox[2]) / 2), float(t.bbox[3]))
                if cv2.pointPolygonTest(cnt, foot, False) >= 0:
                    st = "violation" if s == "violation" or st == "violation" else "counting"
            zs = {**zs, z.id: st} if st else zs
        draw_yellow(img, z, st)
    # 2) text: chips of the cars that matter first, then zone labels where there is room
    placed: list[Rect] = []
    if header:
        placed.append(text(img, header, (8, 22), WHITE, 0.55 * _scale(img)))
    for t in tracks:
        if tl.get(t.track_id):
            track_chip(img, t, tl[t.track_id], ts.get(t.track_id), placed)
    for z in zones:
        zone_label(img, z, placed, zs.get(z.id))
    return img
