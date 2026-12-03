"""Labels the server-side overlay puts on the video (MJPEG `overlay=1` and the testing-mode MP4).

The overlay stays quiet on purpose: only a car that matters gets a small chip — the yellow-zone timer,
or what a car standing in a paid space owes. Passing or irrelevant cars get a thin box and nothing else.
The only plate written on the video is the one of a car with a yellow-line violation ("5:12/5:00 · 123ABC02").

    {(camera_id, track_id): {"text": "2:16/5:00", "state": "counting"}, ..., "__zones__": {zone_id: "due"}}

`__zones__` carries the paid-space states (taken / due) for engine.drawing.draw_overlay.
"""
from __future__ import annotations


def _clock(s: float) -> str:
    s = int(max(0, s))
    return f"{s // 60}:{s % 60:02d}"


def _items(state, key: str) -> list:
    if isinstance(state, dict):
        return list(state.get(key) or state.get("items") or [])
    return list(state) if isinstance(state, list) else []


def yellow_extra(state, camera_id: int) -> dict:
    extra: dict = {}
    for it in _items(state, "timers"):
        if not isinstance(it, dict) or "track_id" not in it:
            continue
        el, lim = it.get("elapsed_s"), it.get("limit_s")
        text = f"{_clock(el)}/{_clock(lim)}" if el is not None and lim else ""
        plate = it.get("plate")
        if plate and it.get("state") == "violation":
            text = f"{text} · {plate}" if text else str(plate)
        extra[(camera_id, it["track_id"])] = {"text": text, "state": it.get("state", "")}
    return extra


def parking_extra(state, camera_id: int, grace_min: float | None = None) -> dict:
    extra: dict = {}
    zones: dict = {}
    for s in _items(state, "sessions"):
        if not isinstance(s, dict) or s.get("exit_ts") is not None:
            continue
        if s.get("camera_id") not in (None, camera_id):
            continue
        amount = int(s.get("amount_kzt") or 0)
        due = s.get("state") == "billable" and amount > 0
        tone = "due" if due else "taken"
        if s.get("space_zone_id") is not None:
            zones[s["space_zone_id"]] = tone
        if s.get("track_id") is None:
            continue
        if s.get("state") == "grace" and grace_min:
            text = _clock(grace_min * 60 - float(s.get("duration_s") or 0))
        else:
            text = f"{amount} KZT"
        extra[(camera_id, s["track_id"])] = {"text": text, "state": tone}
    if zones:
        extra["__zones__"] = zones
    return extra


def grace_of(module) -> float | None:
    try:
        return float(module.tariff.get("grace_min"))
    except Exception:  # noqa: BLE001
        return None
