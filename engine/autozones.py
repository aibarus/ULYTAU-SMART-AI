"""Automatic parking-space proposals from a few frames of a camera.

Precision first: a proposed space is where a car is actually parked, plus at most a couple of empty
slots squeezed between two cars of one clear row. Anything doubtful is left out; the operator adds
the rest by hand in the zone editor.

    frames ──► detect_frame(): whole frame + 2×2 overlapping tiles (small cars in big frames)
           ──► fuse(): one box per car (tile seam fragments and boxes inside boxes dropped)
           ──► frame sanity (no signal / too dark / camera moving)
           ──► stationary cars (same place in most frames)
           ──► one space per car: its ground footprint (lower part of the box)
           ──► rows of similar, aligned cars → empty slot only where exactly 1–2 car widths are free
           ──► overlapping spaces trimmed / dropped, tiny ones dropped
           ──► boundary = padded hull of the spaces and their cars

Everything returned is normalised to [0, 1] of the frame. Bad input gives an empty proposal with a
machine-readable `reason`, never garbage.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

import cv2
import numpy as np

VEHICLE_CLASSES = ("car", "truck", "bus")

# reasons for an empty proposal (the console translates them)
NO_FRAME = "no_frame"
NO_SIGNAL = "no_signal"
TOO_DARK = "too_dark"
CAMERA_MOVING = "camera_moving"
NO_VEHICLES = "no_vehicles"
NO_STATIONARY = "no_stationary"
NO_DETECTOR = "detector_unavailable"


@dataclass
class AutoParams:
    min_conf: float = 0.3
    match_iou: float = 0.45          # same car in two frames
    min_share: float = 0.6           # …in at least this share of the frames
    min_box_w: float = 0.015         # of the frame width
    min_box_h: float = 0.02          # of the frame height
    max_box_area: float = 0.4        # of the frame area
    small_vs_neighbours: float = 0.3  # a box smaller than this share of its neighbours' median is a fragment
    depth_frac: float = 0.5          # space = lower half of the car box (what the parking module tests)
    inset_frac: float = 0.06         # shave this share of the width off each side (neighbours touch)
    bottom_margin_frac: float = 0.03
    row_dy: float = 0.2              # cars of one row: bottoms within this share of the car height…
    row_size: float = 1.3            # …and heights within this ratio
    max_gap_slots: int = 2           # empty slots between two cars of a row
    gap_residual: float = 0.2        # …only when the gap is that close to a whole number of pitches
    gap_free_iou: float = 0.15       # an empty slot must not cover a detected car's footprint more than this
    overlap_drop: float = 0.45       # two spaces still overlapping this much after trimming: keep the better one
    max_spaces: int = 150
    dark_mean: float = 22.0
    flat_std: float = 6.0
    moving_diff: float = 14.0


@dataclass
class Box:
    x1: float
    y1: float
    x2: float
    y2: float
    conf: float = 1.0
    cls: str = "car"
    cut: bool = False                # from a tile, touching an inner tile edge (maybe half a car)

    @property
    def w(self) -> float:
        return self.x2 - self.x1

    @property
    def h(self) -> float:
        return self.y2 - self.y1

    @property
    def area(self) -> float:
        return max(0.0, self.w) * max(0.0, self.h)

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) / 2


@dataclass
class Proposal:
    kind: str                        # space | boundary
    label: str
    polygon: list[list[float]]       # normalised [0, 1]
    confidence: float
    source: str                      # car | gap | hull
    row: str = ""

    def to_dict(self) -> dict:
        return {"kind": self.kind, "label": self.label, "polygon": self.polygon,
                "confidence": round(float(self.confidence), 3), "source": self.source, "row": self.row}


@dataclass
class AutoResult:
    zones: list[Proposal]
    reason: str | None
    stats: dict

    @property
    def spaces(self) -> list[Proposal]:
        return [z for z in self.zones if z.kind == "space"]

    def to_dict(self) -> dict:
        return {"zones": [z.to_dict() for z in self.zones], "reason": self.reason, "stats": dict(self.stats)}


# ------------------------------------------------------------------ helpers

def _cls_name(c: Any) -> str:
    return str(getattr(c, "value", c) or "car")


def as_box(d: Any) -> Box:
    """Detection (engine.types.Detection), Box, dict or (x1, y1, x2, y2[, conf[, cls]]) → Box."""
    if isinstance(d, Box):
        return d
    if hasattr(d, "bbox"):
        x1, y1, x2, y2 = d.bbox
        return Box(float(x1), float(y1), float(x2), float(y2), float(getattr(d, "conf", 1.0)),
                   _cls_name(getattr(d, "cls", "car")))
    if isinstance(d, dict):
        x1, y1, x2, y2 = d["bbox"]
        return Box(float(x1), float(y1), float(x2), float(y2), float(d.get("conf", 1.0)), _cls_name(d.get("cls")))
    t = list(d)
    return Box(float(t[0]), float(t[1]), float(t[2]), float(t[3]), float(t[4]) if len(t) > 4 else 1.0,
               _cls_name(t[5]) if len(t) > 5 else "car")


def _inter(a: Box, b: Box) -> float:
    ix = min(a.x2, b.x2) - max(a.x1, b.x1)
    iy = min(a.y2, b.y2) - max(a.y1, b.y1)
    return ix * iy if ix > 0 and iy > 0 else 0.0


def iou(a: Box, b: Box) -> float:
    i = _inter(a, b)
    return i / max(1e-9, a.area + b.area - i) if i else 0.0


def polygon_area(poly: Sequence[Sequence[float]]) -> float:
    if len(poly) < 3:
        return 0.0
    a = 0.0
    for i, (x1, y1) in enumerate(poly):
        x2, y2 = poly[(i + 1) % len(poly)]
        a += x1 * y2 - x2 * y1
    return abs(a) / 2


def row_label(i: int) -> str:
    """0 → A … 25 → Z, 26 → AA."""
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


# ------------------------------------------------------------------ detection

def detect_frame(detect: Callable[..., list], img: np.ndarray, conf: float = 0.25) -> list[Box]:
    """Vehicles in one frame: the whole frame plus 2×2 overlapping tiles, fused to one box per car.
    `detect(image, size=, offset=, clip=, conf=)` is engine.detector.Detector.detect. Small frames are
    upscaled for the tiles so each tile still has ~640 px of detail; about 5 inferences per frame."""
    H, W = img.shape[:2]
    boxes = [as_box(d) for d in detect(img, size=min(1280, max(640, -(-max(W, H) // 32) * 32)), conf=conf)]
    s = max(1.0, 1280.0 / max(W, H))
    src = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC) if s > 1.0 else img
    sh, sw = src.shape[:2]
    ov = 0.2
    tw, th = int(sw / (2 - ov)), int(sh / (2 - ov))
    for tx in (0, sw - tw):
        for ty in (0, sh - th):
            tile = src[ty:ty + th, tx:tx + tw]
            for d in detect(tile, size=640, offset=(tx, ty), clip=(sw, sh), conf=conf):
                b = as_box(d)
                b = Box(b.x1 / s, b.y1 / s, b.x2 / s, b.y2 / s, b.conf, b.cls)
                # touching an inner tile edge: maybe only part of a car
                e = 3.0 / s
                inner_l, inner_r = tx / s, (tx + tw) / s
                inner_t, inner_b = ty / s, (ty + th) / s
                b.cut = ((tx > 0 and b.x1 <= inner_l + e) or (tx + tw < sw and b.x2 >= inner_r - e) or
                         (ty > 0 and b.y1 <= inner_t + e) or (ty + th < sh and b.y2 >= inner_b - e))
                boxes.append(b)
    return fuse(boxes)


def fuse(boxes: Sequence[Box], same_iou: float = 0.5, inside: float = 0.75) -> list[Box]:
    """One box per car from overlapping full-frame and tile detections."""
    # whole boxes first, then the most confident, then the biggest
    order = sorted(boxes, key=lambda b: (b.cut, -b.conf, -b.area))
    kept: list[Box] = []
    for b in order:
        dup = False
        for k in kept:
            i = _inter(b, k)
            if not i:
                continue
            if iou(b, k) >= same_iou:
                dup = True
            elif i / max(1e-9, b.area) >= inside and b.area < 0.7 * k.area:
                dup = True                           # a piece of a car already kept
            elif b.cut and i / max(1e-9, b.area) >= 0.4:
                dup = True                           # seam fragment of a car already kept
            if dup:
                break
        if not dup:
            kept.append(b)
    return kept


# ------------------------------------------------------------------ frame sanity

def _grey_small(img: np.ndarray, width: int = 160) -> np.ndarray:
    g = img if img.ndim == 2 else cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2GRAY)
    h, w = g.shape[:2]
    if w > width:
        g = cv2.resize(g, (width, max(1, round(h * width / w))), interpolation=cv2.INTER_AREA)
    return g


def frame_issue(img: Any, p: AutoParams | None = None) -> str | None:
    """Why a frame is useless for zone finding (None when it looks like a picture)."""
    p = p or AutoParams()
    if not isinstance(img, np.ndarray) or img.ndim not in (2, 3) or img.shape[0] < 32 or img.shape[1] < 32:
        return NO_FRAME
    g = _grey_small(img).astype(np.float32)
    if float(g.std()) < p.flat_std:
        return NO_SIGNAL
    if float(g.mean()) < p.dark_mean:
        return TOO_DARK
    return None


def camera_motion(frames: Sequence[np.ndarray]) -> float:
    """Median grey difference first → last frame (0 for a still camera; moving cars leave the median)."""
    if len(frames) < 2:
        return 0.0
    a, b = _grey_small(frames[0]), _grey_small(frames[-1])
    if a.shape != b.shape:
        return 255.0
    a = cv2.GaussianBlur(a, (5, 5), 0).astype(np.int16)
    b = cv2.GaussianBlur(b, (5, 5), 0).astype(np.int16)
    return float(np.median(np.abs(a - b)))


# ------------------------------------------------------------------ stationary cars

def plausible_box(b: Box, W: int, H: int, p: AutoParams) -> bool:
    if not all(math.isfinite(v) for v in (b.x1, b.y1, b.x2, b.y2, b.conf)):
        return False
    if b.cls not in VEHICLE_CLASSES or b.conf < p.min_conf:
        return False
    if b.w < p.min_box_w * W or b.h < p.min_box_h * H or b.area > p.max_box_area * W * H:
        return False
    return 0.45 <= b.w / max(1e-6, b.h) <= 4.5


def stationary_boxes(dets_per_frame: Sequence[Iterable[Any]], W: int, H: int,
                     p: AutoParams | None = None) -> list[Box]:
    """Cars at (about) the same place in at least `min_share` of the frames: the median box of each."""
    p = p or AutoParams()
    n = len(dets_per_frame)
    if n == 0:
        return []
    clusters: list[dict] = []
    for fi, dets in enumerate(dets_per_frame):
        boxes = sorted((b for b in (as_box(d) for d in dets) if plausible_box(b, W, H, p)), key=lambda b: -b.conf)
        taken: set[int] = set()
        for b in boxes:
            best, best_iou = -1, p.match_iou
            for ci, c in enumerate(clusters):
                if ci in taken or fi in c["frames"]:
                    continue
                v = iou(b, c["ref"])
                if v >= best_iou:
                    best, best_iou = ci, v
            if best < 0:
                clusters.append({"boxes": [b], "frames": {fi}, "ref": b})
                taken.add(len(clusters) - 1)
            else:
                clusters[best]["boxes"].append(b)
                clusters[best]["frames"].add(fi)
                taken.add(best)
    need = max(1, math.ceil(p.min_share * n - 1e-9))
    out: list[Box] = []
    for c in clusters:
        if len(c["frames"]) < need:
            continue
        m = np.median(np.array([[b.x1, b.y1, b.x2, b.y2] for b in c["boxes"]], float), axis=0)
        classes = [b.cls for b in c["boxes"]]
        conf = float(np.mean([b.conf for b in c["boxes"]])) * len(c["frames"]) / n
        out.append(Box(*map(float, m), conf, max(set(classes), key=classes.count)))
    return drop_fragments(fuse(out), p)


def drop_fragments(boxes: list[Box], p: AutoParams) -> list[Box]:
    """A box far smaller than the cars standing at the same depth is a wheel, a roof or a sign."""
    if len(boxes) < 4:
        return boxes
    keep = []
    for b in boxes:
        others = sorted((o for o in boxes if o is not b), key=lambda o: abs(o.y2 - b.y2))[:4]
        med = float(np.median([o.area for o in others]))
        if b.area >= p.small_vs_neighbours * med:
            keep.append(b)
    return keep


# ------------------------------------------------------------------ spaces

@dataclass
class _Space:
    x1: float
    y1: float
    x2: float
    y2: float
    conf: float
    source: str                      # car | gap
    car: Box | None = None
    row: int = -1

    def as_box(self) -> Box:
        return Box(self.x1, self.y1, self.x2, self.y2)

    @property
    def area(self) -> float:
        return max(0.0, self.x2 - self.x1) * max(0.0, self.y2 - self.y1)


def footprint(b: Box, p: AutoParams, W: int, H: int) -> _Space:
    inset = p.inset_frac * b.w
    y2 = min(float(H), b.y2 + p.bottom_margin_frac * b.h)
    return _Space(max(0.0, b.x1 + inset), max(0.0, b.y2 - p.depth_frac * b.h), min(float(W), b.x2 - inset), y2,
                  b.conf, "car", b)


def rows_of(cars: list[Box], p: AutoParams) -> list[list[Box]]:
    """Chains of similar cars whose bottoms line up, left to right."""
    rows: list[list[Box]] = []
    for b in sorted(cars, key=lambda c: c.cx):
        best, best_dy = None, None
        for r in rows:
            last = r[-1]
            if not (1 / p.row_size <= b.h / last.h <= p.row_size):
                continue
            dy = abs(b.y2 - last.y2)
            if dy > p.row_dy * min(b.h, last.h) or b.cx - last.cx > 4.2 * max(b.w, last.w):
                continue
            if best_dy is None or dy < best_dy:
                best, best_dy = r, dy
        if best is None:
            rows.append([b])
        else:
            best.append(b)
    return rows


def gap_slots(row: list[Box], cars: list[Box], p: AutoParams, W: int, H: int) -> list[_Space]:
    """Empty slots between two cars of a row, only when exactly 1–2 cars fit and nothing is detected there.
    The row must show its own pitch (two cars side by side) first."""
    pitches = [b.cx - a.cx for a, b in zip(row, row[1:]) if 0.8 * (a.w + b.w) / 2 <= b.cx - a.cx <= 1.3 * (a.w + b.w) / 2]
    if not pitches:
        return []
    k = float(np.median([pt / ((a.w + b.w) / 2) for a, b, pt in
                         ((a, b, b.cx - a.cx) for a, b in zip(row, row[1:])) if pt in pitches]))
    feet = [footprint(c, p, W, H).as_box() for c in cars]
    out: list[_Space] = []
    for a, b in zip(row, row[1:]):
        pitch = k * (a.w + b.w) / 2
        n = (b.cx - a.cx) / pitch
        m = int(round(n)) - 1
        if not (1 <= m <= p.max_gap_slots) or abs(n - round(n)) > p.gap_residual:
            continue
        for i in range(1, m + 1):
            t = i / (m + 1)
            w, h = a.w + t * (b.w - a.w), a.h + t * (b.h - a.h)
            cx, yb = a.cx + t * (b.cx - a.cx), a.y2 + t * (b.y2 - a.y2)
            ghost = Box(cx - w / 2, yb - h, cx + w / 2, yb, round(0.5 * min(a.conf, b.conf), 3))
            sp = footprint(ghost, p, W, H)
            if any(iou(sp.as_box(), f) > p.gap_free_iou or _inter(sp.as_box(), f) > 0.3 * sp.area for f in feet):
                continue
            sp.source, sp.car = "gap", None
            out.append(sp)
    return out


def resolve_overlaps(spaces: list[_Space], p: AutoParams) -> list[_Space]:
    """Neighbours side by side: split the shared strip at its middle. One behind the other: the farther
    space ends where the nearer one starts. Still overlapping a lot afterwards: keep the better one."""
    sp = sorted(spaces, key=lambda s: -s.y2)                 # nearest (lowest in the picture) first
    for i, a in enumerate(sp):
        for b in sp[i + 1:]:
            ix = min(a.x2, b.x2) - max(a.x1, b.x1)
            iy = min(a.y2, b.y2) - max(a.y1, b.y1)
            if ix <= 0 or iy <= 0:
                continue
            ha = a.y2 - a.y1
            if abs(a.y2 - b.y2) < 0.35 * ha:                 # same row: split horizontally
                mid = (max(a.x1, b.x1) + min(a.x2, b.x2)) / 2
                if a.x1 < b.x1:
                    a.x2, b.x1 = min(a.x2, mid), max(b.x1, mid)
                else:
                    b.x2, a.x1 = min(b.x2, mid), max(a.x1, mid)
            else:                                            # b is farther: it ends where a starts
                b.y2 = max(b.y1 + 0.35 * (b.y2 - b.y1), min(b.y2, a.y1))
    kept: list[_Space] = []
    for s in sorted(sp, key=lambda s: (s.source != "car", -s.conf)):
        if s.x2 - s.x1 < 4 or s.y2 - s.y1 < 4:
            continue
        if any(_inter(s.as_box(), k.as_box()) > p.overlap_drop * min(s.area, k.area) for k in kept):
            continue
        kept.append(s)
    return kept


def boundary_polygon(spaces: Sequence[_Space], cars: Sequence[Box], W: int, H: int,
                     pad: float) -> list[list[float]] | None:
    """Padded convex hull of the spaces and their whole cars (roofs stay inside the detector crop)."""
    pts: list[tuple[float, float]] = []
    for s in spaces:
        pts += [(s.x1 - pad, s.y1 - pad), (s.x2 + pad, s.y1 - pad), (s.x2 + pad, s.y2 + pad), (s.x1 - pad, s.y2 + pad)]
    for b in cars:
        pts += [(b.x1 - pad, b.y1 - pad), (b.x2 + pad, b.y1 - pad)]
    if len(pts) < 3:
        return None
    a = np.array(pts, np.float32)
    a[:, 0] = np.clip(a[:, 0], 0, W)
    a[:, 1] = np.clip(a[:, 1], 0, H)
    hull = cv2.approxPolyDP(cv2.convexHull(a), 0.004 * max(W, H), True).reshape(-1, 2)
    if len(hull) < 3 or polygon_area(hull.tolist()) < 0.005 * W * H:
        return None
    return [[float(x), float(y)] for x, y in hull]


def _norm(poly: Sequence[Sequence[float]], W: int, H: int) -> list[list[float]]:
    return [[round(min(1.0, max(0.0, x / W)), 4), round(min(1.0, max(0.0, y / H)), 4)] for x, y in poly]


# ------------------------------------------------------------------ perspective

def axis_slope(grey: np.ndarray, b: Box) -> tuple[float, float] | None:
    """Slope (dy/dx) of the car's near ground edge, read from the long straight edges of its lower body
    (sill, bumper, door line run along the edge the car stands on). Returns (slope, weight) or None."""
    x1, y1, x2, y2 = int(max(0, b.x1)), int(max(0, b.y1 + 0.35 * b.h)), int(b.x2), int(b.y2)
    crop = grey[y1:y2, x1:x2]
    if crop.shape[0] < 8 or crop.shape[1] < 24:
        return None
    e = cv2.Canny(cv2.GaussianBlur(crop, (3, 3), 0), 40, 120)
    L = max(12, int(0.35 * b.w))
    segs = cv2.HoughLinesP(e, 1, np.pi / 180, threshold=max(6, L // 2), minLineLength=L,
                           maxLineGap=max(3, int(0.04 * b.w)))
    if segs is None:
        return None
    ks, ws = [], []
    for sx1, sy1, sx2, sy2 in segs.reshape(-1, 4):
        if sx2 == sx1:
            continue
        k = (sy2 - sy1) / (sx2 - sx1)
        if abs(k) <= 0.6:
            ks.append(float(k))
            ws.append(math.hypot(sx2 - sx1, sy2 - sy1))
    if not ks:
        return None
    return float(np.average(ks, weights=ws)), float(sum(ws))


def side_on(b: Box) -> bool:
    """Seen from the side (long and low): its stall's ends run along the column it stands in."""
    return b.w >= 1.4 * b.h


def stack_slant(cars: Sequence[Box]) -> list[tuple[float, float, float, float]]:
    """Slant (dx/dy) of the depth direction from cars standing one behind the other (a column of side-on
    cars): (x, y, slant, weight) per pair of nearest stacked neighbours."""
    out = []
    for a in cars:
        if not side_on(a):
            continue
        best, best_d = None, None
        for b in cars:
            if b is a or not side_on(b) or b.y2 >= a.y2 or not (1 / 1.35 <= b.h / a.h <= 1.35):
                continue
            ov = min(a.x2, b.x2) - max(a.x1, b.x1)
            dy = a.y2 - b.y2
            # the next stall: overlapping columns, its bottom inside this car's height (not the next row)
            if ov < 0.6 * min(a.w, b.w) or abs(b.cx - a.cx) > 0.5 * a.w or not (0.15 * a.h <= dy <= 0.9 * a.h):
                continue
            if best_d is None or dy < best_d:
                best, best_d = b, dy
        if best is not None:
            out.append((a.cx, a.y2, (best.cx - a.cx) / -(best.y2 - a.y2), 1.0))
    return out


def fit_field(samples: Sequence[tuple[float, float, float, float]], W: int, H: int, lo: float, hi: float,
              default: float = 0.0) -> Callable[[float, float], float]:
    """Smooth value over the picture from scattered samples (x, y, value, weight): an inverse-distance
    blend of the samples near a point, pulled toward their median. It never leaves the range of the
    samples (no wild extrapolation from a few cars), and outliers (beyond 2.5 MAD) are dropped first."""
    if not samples:
        return lambda x, y: default
    arr = np.array(samples, float)
    vs = arr[:, 2]
    med = float(np.median(vs))
    mad = float(np.median(np.abs(vs - med)))
    arr = arr[np.abs(vs - med) <= max(0.05, 2.5 * mad)]
    xs, ys, vs, ws = arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3]
    med = float(np.median(vs))
    vlo, vhi = max(lo, float(vs.min())), min(hi, float(vs.max()))
    r2 = (0.2 * math.hypot(W, H)) ** 2           # neighbourhood: a fifth of the picture diagonal
    prior = 1.0                                  # weight of the median, as if one sample sat at every point

    def f(x: float, y: float) -> float:
        d2 = (xs - x) ** 2 + (ys - y) ** 2
        w = ws / (ws.mean() + 1e-9) / (1.0 + d2 / r2) ** 2
        v = (float(np.sum(w * vs)) + prior * med) / (float(np.sum(w)) + prior)
        return float(np.clip(v, vlo, vhi))
    return f


def space_quad(s: "_Space", k: float, sl: float) -> list[list[float]]:
    """The space as a ground parallelogram: its near edge follows the car's slope `k` through the lowest
    point of the box, its sides run into depth with slant `sl` (dx per pixel up)."""
    xl, xr, d = s.x1, s.x2, s.y2 - s.y1
    if k < 0:                       # edge rises to the right: the left end is the lowest point
        yl, yr = s.y2, s.y2 + k * (xr - xl)
    else:
        yl, yr = s.y2 - k * (xr - xl), s.y2
    return [[xl + sl * d, yl - d], [xr + sl * d, yr - d], [xr, yr], [xl, yl]]


def _poly_overlap(a: list[list[float]], b: list[list[float]]) -> float:
    try:
        inter, _ = cv2.intersectConvexConvex(np.array(a, np.float32), np.array(b, np.float32))
    except cv2.error:
        return 0.0
    small = min(polygon_area(a), polygon_area(b))
    return float(inter) / small if small > 0 else 0.0


# ------------------------------------------------------------------ assembly

def propose(frames: Sequence[np.ndarray], detections: Sequence[Iterable[Any]],
            params: AutoParams | None = None) -> AutoResult:
    """Parking spaces and a boundary for one camera.

    frames      BGR images of one camera, oldest first, taken over a few seconds (1..N)
    detections  per frame: Boxes / engine Detections / (x1, y1, x2, y2, conf, cls), in that frame's pixels
    """
    p = params or AutoParams()
    stats: dict = {"frames": len(frames), "detections": 0, "stationary": 0, "rows": 0,
                   "from_cars": 0, "from_gaps": 0, "capped": False}
    if not frames:
        return AutoResult([], NO_FRAME, stats)
    good = [f for f in frames if frame_issue(f, p) is None]
    if not good:
        return AutoResult([], frame_issue(frames[-1], p) or NO_FRAME, stats)
    H, W = good[-1].shape[:2]
    pairs = [(f, list(d)) for f, d in zip(frames, detections) if frame_issue(f, p) is None and f.shape[:2] == (H, W)]
    stats["frames"] = len(pairs)
    motion = camera_motion([f for f, _ in pairs])
    stats["motion"] = round(motion, 2)
    if motion > p.moving_diff:
        return AutoResult([], CAMERA_MOVING, stats)
    dets = [d for _, d in pairs]
    stats["detections"] = sum(len(d) for d in dets)
    cars = stationary_boxes(dets, W, H, p)
    stats["stationary"] = len(cars)
    if not cars:
        return AutoResult([], NO_VEHICLES if stats["detections"] == 0 else NO_STATIONARY, stats)

    rows = rows_of(cars, p)
    row_of = {id(c): ri for ri, r in enumerate(rows) for c in r}
    spaces = [footprint(c, p, W, H) for c in cars]
    for s in spaces:
        s.row = row_of[id(s.car)]
    for ri, r in enumerate(rows):
        for g in gap_slots(r, cars, p, W, H):
            g.row = ri
            spaces.append(g)
    spaces = resolve_overlaps(spaces, p)
    spaces = [s for s in spaces if s.area >= 0.0003 * W * H]
    if len(spaces) > p.max_spaces:
        stats["capped"] = True
        spaces = sorted(spaces, key=lambda s: -s.conf)[: p.max_spaces]
    if not spaces:
        return AutoResult([], NO_STATIONARY, stats)
    stats["from_cars"] = sum(s.source == "car" for s in spaces)
    stats["from_gaps"] = sum(s.source == "gap" for s in spaces)

    # perspective: slope of each space's near edge and slant of its sides, smooth over the picture
    grey = cv2.cvtColor(pairs[-1][0], cv2.COLOR_BGR2GRAY) if pairs[-1][0].ndim == 3 else pairs[-1][0]
    ks = [(c.cx, c.y2, *ax) for c in cars for ax in (axis_slope(grey, c),) if ax is not None]
    kf = fit_field(ks, W, H, -0.45, 0.45)
    sf = fit_field(stack_slant(cars), W, H, -1.0, 1.0)
    quads = {}
    for s in spaces:
        cx = (s.x1 + s.x2) / 2
        ref = s.car if s.car is not None else Box(s.x1, s.y1, s.x2, s.y2)
        # front / rear views keep upright sides: their depth runs along the car, not along the column
        quads[id(s)] = space_quad(s, kf(cx, s.y2), sf(cx, s.y2) if side_on(ref) or s.source == "gap" else 0.0)
    # sheared spaces may still clash: keep the better of two that overlap a lot
    kept: list[_Space] = []
    for s in sorted(spaces, key=lambda s: (s.source != "car", -s.conf)):
        if any(_poly_overlap(quads[id(s)], quads[id(k)]) > p.overlap_drop for k in kept):
            continue
        kept.append(s)
    spaces = [s for s in spaces if s in kept]
    stats["slope"] = round(kf(W / 2, H / 2), 3)
    stats["slant"] = round(sf(W / 2, H / 2), 3)

    # labels P-01, P-02, … in reading order: rows top to bottom, left to right inside a row
    row_y: dict[int, list[float]] = {}
    for s in spaces:
        row_y.setdefault(s.row, []).append(s.y2)
    order = sorted(row_y, key=lambda r: float(np.mean(row_y[r])))
    stats["rows"] = sum(1 for r in order if len(row_y[r]) >= 2)
    zones: list[Proposal] = []
    n = 0
    for r in order:
        for s in sorted((s for s in spaces if s.row == r), key=lambda s: s.x1):
            n += 1
            quad = [[min(float(W), max(0.0, x)), min(float(H), max(0.0, y))] for x, y in quads[id(s)]]
            zones.append(Proposal("space", f"P-{n:02d}", _norm(quad, W, H), min(1.0, s.conf), s.source,
                                  row_label(order.index(r))))
    pad = max(0.02 * W, 0.4 * float(np.median([c.h for c in cars])))
    bnd = boundary_polygon(spaces, [s.car for s in spaces if s.car is not None], W, H, pad)
    if bnd is not None:
        zones.append(Proposal("boundary", "", _norm(bnd, W, H),
                              round(float(np.mean([z.confidence for z in zones])), 3), "hull"))
    return AutoResult(zones, None, stats)


# ------------------------------------------------------------------ dividing a drawn row

def _row_frame(quad: Sequence[Sequence[float]]) -> tuple[np.ndarray, float, float]:
    """The row's corners ordered a, b, c, d with a→b and d→c the long sides (along the row), plus the
    mean row length and depth in pixels."""
    q = np.array([[float(x), float(y)] for x, y in quad[:4]], np.float32)
    e = [float(np.linalg.norm(q[(i + 1) % 4] - q[i])) for i in range(4)]
    if e[0] + e[2] < e[1] + e[3]:
        q = np.roll(q, -1, axis=0)
        e = e[1:] + e[:1]
    return q, (e[0] + e[2]) / 2, (e[1] + e[3]) / 2


def snap_dividers(Wr: int, n: int, prof: np.ndarray | None, spans: Sequence[tuple[float, float]]) -> list[float]:
    """Divider positions along the rectified row (0 and Wr included). Each inner divider starts at its
    even position and moves, within a third of a stall, to where a painted line actually is, and away
    from the middle of a parked car; stalls never get narrower than half the average."""
    p = Wr / n
    even = [i * p for i in range(n + 1)]
    if n < 2 or (prof is None and not spans):
        return even
    sm = None
    if prof is not None:
        k = max(3, int(0.06 * p) | 1)
        sm = cv2.GaussianBlur(prof.reshape(1, -1).astype(np.float32), (k, 1), 0).ravel()
    # car bodies, shrunk: their outer parts may overlap the line next to them in an oblique view
    cores = [(a + 0.25 * (b - a), b - 0.25 * (b - a)) for a, b in spans]
    cuts = [0.0]
    for i in range(1, n):
        lo = max(cuts[-1] + 0.5 * p, even[i] - 0.33 * p)
        hi = min(Wr - 0.5 * p * (n - i), even[i] + 0.33 * p)
        if hi <= lo:
            cuts.append(min(max(even[i], lo), Wr))
            continue
        xs = np.linspace(lo, hi, max(3, int(hi - lo) + 1))
        score = -0.8 * ((xs - even[i]) / (0.33 * p)) ** 2           # stay near the even split unless told otherwise
        if sm is not None:
            score += np.clip(sm[np.clip(xs.astype(int), 0, len(sm) - 1)], -1.0, 4.0)
        for a, b in cores:
            score -= 2.0 * ((xs > a) & (xs < b))
        cuts.append(float(xs[int(np.argmax(score))]))
    cuts.append(float(Wr))
    return cuts


def divide_row(img: np.ndarray, quad: Sequence[Sequence[float]], cars: Sequence[Any] = (),
               count: int | None = None, max_n: int = 60) -> dict:
    """Split a drawn row of parking stalls (4 corners, first stall to last) into equal stalls in true
    perspective: the row is rectified with a homography, divided evenly, and mapped back.

    The number of stalls, unless `count` is given, comes from the painted separators: inside the
    rectified row they are lines across it, and their brightness summed along the depth makes a
    periodic profile even when every single line is faint; its autocorrelation peak is the stall pitch.
    Parked cars inside the row give the expected pitch (and the answer when the lines are too weak).
    Returns {spaces: [[x, y] × 4 per stall], count, pitch_source: lines|cars|default|given}."""
    if len(quad) < 4:
        raise ValueError("a row needs 4 corners")
    q, Lr, Ld = _row_frame(quad)
    Wr = int(np.clip(Lr, 64, 1600))
    Hr = int(np.clip(Ld, 16, 400))
    dst = np.array([[0, 0], [Wr, 0], [Wr, Hr], [0, Hr]], np.float32)
    M = cv2.getPerspectiveTransform(q, dst)
    Minv = cv2.getPerspectiveTransform(dst, q)

    # cars standing in the row: where they are along it (rectified x) and how wide their footprint is
    centres, widths, spans = [], [], []
    for d in cars:
        b = as_box(d)
        foot = np.array([[[b.x1, b.y2], [b.x2, b.y2], [b.x1, b.y2 - 0.5 * b.h], [b.x2, b.y2 - 0.5 * b.h]]], np.float32)
        r = cv2.perspectiveTransform(foot, M)[0]
        cx, cy = float(r[:, 0].mean()), float(r[:, 1].mean())
        if 0 <= cx <= Wr and -0.25 * Hr <= cy <= 1.25 * Hr:
            centres.append(cx)
            x0, x1 = float(r[:, 0].min()), float(r[:, 0].max())
            widths.append(x1 - x0)
            spans.append((x0, x1))
    prior = 1.15 * float(np.median(widths)) if widths else 0.5 * Hr     # a stall is about half as wide as deep
    prior = float(np.clip(prior, 0.05 * Wr, Wr))

    # painted separators: lines across the rectified row → a brightness profile along it
    prof = None
    if img is not None and img.size:
        grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
        rect = cv2.warpPerspective(grey, M, (Wr, Hr), flags=cv2.INTER_LINEAR)
        k = max(3, (Wr // 60) | 1)
        th = cv2.morphologyEx(rect, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1)))
        prof = th.astype(np.float32).mean(axis=0)
        prof = prof - cv2.blur(prof.reshape(1, -1), (max(3, Wr // 8), 1)).ravel()
        sd = float(prof.std())
        prof = (prof - prof.mean()) / sd if sd > 1e-3 else None

    source = "given"
    if count is None:
        # try every plausible stall count: cars should sit in the middle of their stalls, painted lines on
        # the dividers, and the stall width should stay near what the cars suggest
        cents = np.array(centres, float)
        n_lo = max(1, int(Wr / (1.8 * prior)))
        n_hi = min(max_n, max(n_lo, int(math.ceil(Wr / (0.55 * prior)))))
        best, best_score, best_src = max(1, int(round(Wr / prior))), -1e9, "cars" if widths else "default"
        for n_try in range(n_lo, n_hi + 1):
            pt = Wr / n_try
            score = -0.6 * abs(math.log(pt / prior))
            src = "cars" if widths else "default"
            if len(cents) >= 2:
                score += float(np.mean(np.cos(2 * np.pi * (cents / pt - 0.5))))
            if prof is not None and n_try > 1:
                w = max(1, int(0.04 * pt))
                on = [float(prof[max(0, int(i * pt) - w):int(i * pt) + w + 1].max()) for i in range(1, n_try)]
                mid = [float(prof[max(0, int((i + 0.5) * pt) - w):int((i + 0.5) * pt) + w + 1].mean()) for i in range(n_try)]
                ls = (float(np.mean(on)) - float(np.mean(mid))) / 3.0
                if ls > 0.15:
                    src = "lines" if len(cents) < 2 else "cars+lines"
                score += max(0.0, ls)
            if score > best_score:
                best, best_score, best_src = n_try, score, src
        n, source = best, best_src
    else:
        n = int(count)
    n = int(np.clip(n, 1, max_n))

    cuts = snap_dividers(Wr, n, prof, spans)
    spaces = []
    for x0, x1 in zip(cuts, cuts[1:]):
        r = np.array([[[x0, 0], [x1, 0], [x1, Hr], [x0, Hr]]], np.float32)
        spaces.append([[round(float(x), 1), round(float(y), 1)] for x, y in cv2.perspectiveTransform(r, Minv)[0]])
    return {"spaces": spaces, "count": n, "pitch_source": source}
