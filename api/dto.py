"""Conversions between DB rows, engine types and the JSON shapes in docs/contracts.md."""
from __future__ import annotations

import time

import cv2
import numpy as np

from engine.types import Event, Track, Zone

from .engine_adapter import CameraSpec
from .models import Camera, EventRow, SnapshotRow, ZoneRow


def camera_spec(c: Camera) -> CameraSpec:
    return CameraSpec(id=c.id, name=c.name, source_type=c.source_type, url=c.url, username=c.username,
                      password=c.password, channel=c.channel, enabled=c.enabled, fps_cap=c.fps_cap,
                      infer_size=c.infer_size, modules=list(c.modules or []))


def camera_dto(c: Camera, health: dict) -> dict:
    return {"id": c.id, "name": c.name, "location": c.location, "group": c.group, "source_type": c.source_type,
            "url": c.url, "username": c.username, "password": "***" if c.password else "", "preset": c.preset,
            "channel": c.channel, "modules": list(c.modules or []), "enabled": c.enabled, "fps_cap": c.fps_cap,
            "infer_size": c.infer_size, "health": health}


def zone_from_row(r: ZoneRow) -> Zone:
    return Zone(id=r.id, camera_id=r.camera_id, kind=r.kind, label=r.label,
                polygon=[(float(p[0]), float(p[1])) for p in (r.polygon or [])], params=dict(r.params or {}))


def zone_dto(z: Zone) -> dict:
    return {"id": z.id, "camera_id": z.camera_id, "kind": z.kind, "label": z.label,
            "polygon": [[float(x), float(y)] for x, y in z.polygon], "params": dict(z.params or {})}


def snapshot_dto(s: SnapshotRow) -> dict:
    base = f"/api/snapshots/{s.id}"
    return {"id": s.id, "camera_id": s.camera_id, "ts": s.ts, "reason": s.reason, "track_id": s.track_id,
            "cls": s.vehicle_cls, "body": s.body, "colour": s.colour, "zone_id": s.zone_id,
            "module": s.module, "frame_url": f"{base}/frame.jpg",
            "car_url": f"{base}/car.jpg" if s.car_path else ""}


def _val(v):
    return getattr(v, "value", v)


def event_dto(e: Event, event_id: int | None = None) -> dict:
    d = {"type": e.type, "camera_id": e.camera_id, "ts": e.ts, "module": e.module, "zone_id": e.zone_id,
         "track_id": e.track_id, "data": dict(e.data or {}),
         "snapshot_ids": list(e.snapshot_ids or [])}
    if e.attrs is not None:
        d["cls"] = _val(e.attrs.cls)
        d["body"] = _val(e.attrs.body)
        d["colour"] = _val(e.attrs.colour)
    if event_id is not None:
        d["id"] = event_id
    return d


def event_row_dto(r: EventRow) -> dict:
    d = {"id": r.id, "type": r.type, "camera_id": r.camera_id, "ts": r.ts, "module": r.module,
         "zone_id": r.zone_id, "track_id": r.track_id, "data": r.data or {},
         "snapshot_ids": r.snapshot_ids or []}
    for k, attr in (("cls", "vehicle_cls"), ("body", "body"), ("colour", "colour")):
        if getattr(r, attr):
            d[k] = getattr(r, attr)
    return d


class ZoneIndex:
    """Point-in-polygon lookup for one camera's zones."""

    def __init__(self, zones: list[Zone]):
        self.items = [(z.id, np.array(z.polygon, np.float32).reshape(-1, 1, 2)) for z in zones
                      if len(z.polygon) >= 3]

    def containing(self, pt: tuple[float, float]) -> list[int]:
        return [zid for zid, poly in self.items if cv2.pointPolygonTest(poly, (float(pt[0]), float(pt[1])), False) >= 0]


def track_dto(t: Track, zindex: ZoneIndex | None, now: float | None = None) -> dict:
    now = now if now is not None else time.time()
    attrs = t.attrs
    return {"camera_id": t.camera_id, "track_id": t.track_id, "bbox": [round(float(v), 1) for v in t.bbox],
            "cls": _val(t.cls),
            "plate": t.plate.text if t.plate else None,
            "plate_conf": round(t.plate.conf, 3) if t.plate else None,
            "body": _val(attrs.body) if attrs else "unknown", "colour": _val(attrs.colour) if attrs else "unknown",
            "speed": round(float(t.speed_px_s), 1),
            "stationary_s": round(max(0.0, now - t.stationary_since), 1) if t.stationary_since is not None else 0.0,
            "zone_ids": zindex.containing(t.anchor) if zindex else []}
