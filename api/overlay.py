"""Fallback drawing of zones and tracks, used when the engine's drawing helpers are absent."""
from __future__ import annotations

import cv2
import numpy as np

from engine.types import Track, Zone

# BGR
KIND_COLOURS = {
    "yellow_1_4": (0, 200, 255),
    "yellow_1_10": (0, 215, 255),
    "yellow_1_17": (0, 170, 255),
    "space": (200, 160, 60),
    "gate": (220, 220, 220),
    "boundary": (150, 150, 150),
}
STATE_COLOURS = {"taken": (90, 200, 90), "due": (40, 40, 230),
                 "counting": (0, 190, 255), "paused": (180, 180, 180), "violation": (40, 40, 230),
                 "occupied": (60, 60, 220), "free": (90, 200, 90), "billable": (40, 40, 230), "grace": (0, 190, 255)}


def _poly(z: Zone) -> np.ndarray:
    return np.array([[int(x), int(y)] for x, y in z.polygon], dtype=np.int32)


def draw_zones(img: np.ndarray, zones: list[Zone], alpha: float = 0.22) -> None:
    if not zones:
        return
    layer = img.copy()
    for z in zones:
        if len(z.polygon) < 2:
            continue
        col = KIND_COLOURS.get(z.kind, (200, 200, 200))
        pts = _poly(z)
        if z.kind == "gate" or len(pts) == 2:
            cv2.line(img, tuple(pts[0]), tuple(pts[-1]), col, 3, cv2.LINE_AA)
        else:
            cv2.fillPoly(layer, [pts], col)
    cv2.addWeighted(layer, alpha, img, 1 - alpha, 0, dst=img)
    for z in zones:
        if len(z.polygon) < 3:
            continue
        col = KIND_COLOURS.get(z.kind, (200, 200, 200))
        pts = _poly(z)
        cv2.polylines(img, [pts], True, col, 2, cv2.LINE_AA)
        if z.label:
            x, y = pts.min(axis=0)
            _label(img, z.label, (int(x) + 4, int(y) + 18), col)


def _label(img: np.ndarray, text: str, org: tuple[int, int], col, scale: float = 0.5) -> None:
    (w, h), base = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, 1)
    x, y = org
    cv2.rectangle(img, (x - 2, y - h - 4), (x + w + 2, y + base), (20, 20, 20), -1)
    cv2.putText(img, text, (x, y - 2), cv2.FONT_HERSHEY_SIMPLEX, scale, col, 1, cv2.LINE_AA)


def _fmt(s: float) -> str:
    s = int(max(0, s))
    m, sec = divmod(s, 60)
    return f"{m}:{sec:02d}"


def draw_tracks(img: np.ndarray, tracks: list[Track], now: float, extra: dict | None = None) -> None:
    """`extra` = {(camera_id, track_id): {"text": str, "state": str}} from module live state.
    Thin boxes; a label only for a car a module cares about. Plates are never drawn on the video."""
    extra = extra or {}
    for t in tracks:
        x1, y1, x2, y2 = (int(v) for v in t.bbox)
        info = extra.get((t.camera_id, t.track_id)) or {}
        col = STATE_COLOURS.get(info.get("state", ""), (200, 200, 200))
        cv2.rectangle(img, (x1, y1), (x2, y2), col, 1, cv2.LINE_AA)
        if info.get("text"):
            _label(img, str(info["text"]), (x1, max(16, y1 - 2)), col, 0.45)


def draw_overlay(img: np.ndarray, zones: list[Zone], tracks: list[Track], now: float,
                 extra: dict | None = None) -> np.ndarray:
    out = img.copy()
    draw_zones(out, zones)
    draw_tracks(out, tracks, now, extra)
    return out
