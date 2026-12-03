"""Evidence photos on disk: full frame with overlay and car crop.

    save_snapshot(image, ts, camera_id, reason, zones=(), track=None, zone=None, base_dir=None) -> SnapshotFiles
    prune(older_than_days, base_dir=None, now=None) -> number of files removed

Files go to <base>/YYYY/MM/DD/ (date in Asia/Almaty). The DB row is the platform's job; it stores
the returned paths (relative to base_dir in `rel`).
"""
from __future__ import annotations

import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo

import cv2
import numpy as np

from engine import paths
from engine.draw import draw_overlay
from engine.types import Track, Zone

TZ = ZoneInfo("Asia/Almaty")


@dataclass
class SnapshotFiles:
    frame_path: str
    car_path: str | None
    rel: dict = field(default_factory=dict)     # same, relative to base_dir

    def as_dict(self) -> dict:
        return {"frame_path": self.frame_path, "car_path": self.car_path, "rel": self.rel}


def _crop(img: np.ndarray, bbox, pad: float = 0.08) -> np.ndarray | None:
    H, W = img.shape[:2]
    x1, y1, x2, y2 = bbox
    pw, ph = (x2 - x1) * pad, (y2 - y1) * pad
    x1, y1 = max(0, int(x1 - pw)), max(0, int(y1 - ph))
    x2, y2 = min(W, int(x2 + pw)), min(H, int(y2 + ph))
    if x2 - x1 < 4 or y2 - y1 < 4:
        return None
    return img[y1:y2, x1:x2]


def _write(path: Path, img: np.ndarray, quality: int) -> None:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise IOError(f"jpeg encode failed for {path}")
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(buf.tobytes())
    os.replace(tmp, path)


def save_snapshot(image: np.ndarray, ts: float, camera_id: int, reason: str, zones: Iterable[Zone] = (),
                  track: Track | None = None, zone: Zone | None = None, base_dir: str | Path | None = None,
                  overlay: bool = True, quality: int = 85, max_width: int = 1920,
                  track_label: str | None = None) -> SnapshotFiles:
    base = Path(base_dir) if base_dir else paths.SNAPSHOT_DIR
    dt = datetime.fromtimestamp(ts, TZ)
    day = base / f"{dt:%Y}" / f"{dt:%m}" / f"{dt:%d}"
    day.mkdir(parents=True, exist_ok=True)
    stem = f"{dt:%H%M%S}_c{camera_id}_t{track.track_id if track else 0}_{reason}_{uuid.uuid4().hex[:6]}"

    zs = list(zones)
    if zone is not None and all(z.id != zone.id for z in zs):
        zs.append(zone)
    full = draw_overlay(image, zs, [track] if track else [],
                        track_labels={track.track_id: track_label} if (track and track_label) else None) \
        if overlay else image
    if full.shape[1] > max_width:
        s = max_width / full.shape[1]
        full = cv2.resize(full, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    fp = day / f"{stem}_frame.jpg"
    _write(fp, full, quality)

    cp = None
    if track is not None:
        car = _crop(image, track.bbox)
        if car is not None:
            cp = day / f"{stem}_car.jpg"
            _write(cp, car, quality)

    def rel(p):
        return None if p is None else str(p.relative_to(base))

    return SnapshotFiles(str(fp), str(cp) if cp else None, {"frame": rel(fp), "car": rel(cp)})


def prune(older_than_days: float, base_dir: str | Path | None = None, now: float | None = None) -> int:
    """Delete snapshot day folders older than the cutoff (and stray old files). Returns files removed."""
    base = Path(base_dir) if base_dir else paths.SNAPSHOT_DIR
    if not base.exists():
        return 0
    now = now or time.time()
    cutoff = datetime.fromtimestamp(now, TZ) - timedelta(days=float(older_than_days))
    cutoff_day = cutoff.date()
    removed = 0
    for ydir in sorted(base.iterdir()):
        if not (ydir.is_dir() and ydir.name.isdigit()):
            continue
        for mdir in sorted(ydir.iterdir()):
            if not (mdir.is_dir() and mdir.name.isdigit()):
                continue
            for ddir in sorted(mdir.iterdir()):
                if not (ddir.is_dir() and ddir.name.isdigit()):
                    continue
                try:
                    d = datetime(int(ydir.name), int(mdir.name), int(ddir.name)).date()
                except ValueError:
                    continue
                if d < cutoff_day:
                    removed += sum(1 for f in ddir.iterdir() if f.is_file())
                    shutil.rmtree(ddir, ignore_errors=True)
                elif d == cutoff_day:
                    for f in ddir.iterdir():
                        if f.is_file() and f.stat().st_mtime < cutoff.timestamp():
                            f.unlink(missing_ok=True)
                            removed += 1
            if mdir.exists() and not any(mdir.iterdir()):
                mdir.rmdir()
        if ydir.exists() and not any(ydir.iterdir()):
            ydir.rmdir()
    return removed


def save(update, track: Track | None, zone: Zone | None, zones: list[Zone], out_dir: str | Path,
         stem: str) -> dict[str, str]:
    """Platform entry point: write {stem}_frame.jpg (+ _car.jpg) into out_dir.

    Returns {"frame": path, "car": path?} (absolute paths, missing kinds omitted).
    The frame has the zones (the event's zone highlighted) and the track drawn on it.
    """
    from engine.drawing import draw_overlay as _platform_draw

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    img = update.frame.image
    zs = list(zones or [])
    if zone is not None and all(z.id != zone.id for z in zs):
        zs.append(zone)
    states = {zone.id: "violation"} if zone is not None and zone.kind != "space" else None
    full = _platform_draw(img, zs, [track] if track else [], update.frame.ts, zone_states=states)
    if full.shape[1] > 1920:
        s = 1920 / full.shape[1]
        full = cv2.resize(full, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    res: dict[str, str] = {}
    fp = out / f"{stem}_frame.jpg"
    _write(fp, full, 85)
    res["frame"] = str(fp.resolve())
    if track is not None:
        car = _crop(img, track.bbox)
        if car is not None:
            cp = out / f"{stem}_car.jpg"
            _write(cp, car, 88)
            res["car"] = str(cp.resolve())
    return res
