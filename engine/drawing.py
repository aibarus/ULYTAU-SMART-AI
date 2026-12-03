"""Platform-facing overlay entry point (the renderer itself lives in engine/draw.py).

    draw_overlay(image, zones, tracks, now, extra=None, zone_states=None) -> new image
    scale_geometry(zones, tracks, s) -> (zones, tracks)   # full-resolution coordinates -> a resized image's

`extra` is the platform's per-track label map (api/overlay_labels.py):
{(camera_id, track_id): {"text": "1:05/5:00", "state": "counting"}} (plain track_id keys are accepted too),
plus an optional "__zones__": {zone_id: state} entry with the paid-space states.
Only tracks that have a label get a chip; every other car is just a thin box (no plate, no "still" timer).
"""
from __future__ import annotations

from dataclasses import replace

import numpy as np

from engine.draw import draw_overlay as _draw
from engine.types import Track, Zone

ZONES_KEY = "__zones__"


def scale_geometry(zones: list[Zone], tracks: list[Track], s: float) -> tuple[list[Zone], list[Track]]:
    """Copies of `zones` and `tracks` with coordinates multiplied by `s`, so the overlay can be drawn on the
    resized live image (crisp lines and text at display resolution) instead of drawn at full resolution and
    then shrunk. Ids, kinds, labels and params are kept, so per-track / per-zone states still match."""
    if s == 1.0:
        return list(zones), list(tracks)
    zs = [replace(z, polygon=[(x * s, y * s) for x, y in z.polygon]) for z in zones]
    ts = [replace(t, bbox=tuple(v * s for v in t.bbox)) for t in tracks]
    return zs, ts


def _labels(tracks: list[Track], now: float, extra: dict | None) -> tuple[dict, dict]:
    labels: dict[int, str] = {}
    states: dict[int, str] = {}
    extra = extra or {}
    for t in tracks:
        e = extra.get((t.camera_id, t.track_id), extra.get(t.track_id))
        if isinstance(e, dict):
            if e.get("text"):
                labels[t.track_id] = str(e["text"])
            if e.get("state"):
                states[t.track_id] = str(e["state"])
        elif isinstance(e, str) and e:
            labels[t.track_id] = e
    return labels, states


def overlay_info(tracks: list[Track], now: float, extra: dict | None) -> dict:
    """Keyword arguments for engine.draw.draw_overlay: track labels / states and zone states."""
    labels, states = _labels(list(tracks), now, extra)
    zs = (extra or {}).get(ZONES_KEY)
    return {"track_labels": labels, "track_states": states, "zone_states": dict(zs) if isinstance(zs, dict) else None}


def draw_overlay(image: np.ndarray, zones: list[Zone], tracks: list[Track], now: float,
                 extra: dict | None = None, zone_states: dict | None = None) -> np.ndarray:
    info = overlay_info(list(tracks), now, extra)
    if zone_states:
        info["zone_states"] = {**(info["zone_states"] or {}), **zone_states}
    return _draw(image, zones, tracks, **info)
