"""POST /api/cameras/{id}/zones/auto: propose parking spaces + a boundary from a few live frames.

One-shot: 3 frames over ~2 s, each detected whole and in 2x2 tiles with the shared vehicle detector
(~5 inferences a frame, a few seconds of CPU once per click), then pure geometry in engine.autozones. Nothing is saved: the console shows the proposal and the user confirms it through
the normal zone save. One run per camera at a time (409 while busy), at most two cameras at once.
"""
from __future__ import annotations

import logging
import threading
import time

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from engine import autozones

from ..auth import operator
from ..context import AppContext, get_ctx

log = logging.getLogger("autozones")
router = APIRouter(prefix="/api", tags=["zones"])

FRAMES = 3
INTERVAL_S = 1.0
_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()
_global = threading.BoundedSemaphore(2)


def _detector():
    """The engine's shared detector (tests replace this function)."""
    from engine.detector import Detector
    return Detector.shared()


def _grab(ctx: AppContext, cid: int) -> list:
    frames, last = [], None
    deadline = time.monotonic() + FRAMES * INTERVAL_S + 2.0
    while len(frames) < FRAMES and time.monotonic() < deadline:
        img = ctx.adapter.latest_frame(cid)
        if img is not None and img is not last:
            frames.append(img.copy())
            last = img
        if len(frames) < FRAMES:
            time.sleep(INTERVAL_S if img is not None else 0.25)
    return frames


def _run(ctx: AppContext, cid: int) -> dict:
    frames = _grab(ctx, cid)
    if not frames:
        return {"zones": [], "reason": autozones.NO_FRAME, "stats": {}, "width": 0, "height": 0}
    H, W = frames[-1].shape[:2]
    if getattr(ctx.adapter, "kind", "") == "unavailable":
        return {"zones": [], "reason": autozones.NO_DETECTOR, "stats": {}, "width": W, "height": H}
    try:
        det = _detector()
        dets = [autozones.detect_frame(det.detect, f) for f in frames]
    except Exception as e:  # noqa: BLE001 - models missing / unreadable
        log.warning("auto zones: detector unavailable: %s", e)
        return {"zones": [], "reason": autozones.NO_DETECTOR, "stats": {}, "width": W, "height": H}
    res = autozones.propose(frames, dets, autozones.AutoParams()).to_dict()
    # the zone API stores pixel coordinates of the camera frame
    for z in res["zones"]:
        z["polygon"] = [[round(x * W, 1), round(y * H, 1)] for x, y in z["polygon"]]
    res.update(width=W, height=H)
    return res


@router.post("/cameras/{cid}/zones/auto", dependencies=[Depends(operator)])
async def auto_zones(cid: int, ctx: AppContext = Depends(get_ctx)):
    if cid not in ctx.runtime.cameras:
        raise HTTPException(404, "camera not found")
    with _locks_guard:
        lock = _locks.setdefault(cid, threading.Lock())
    if not lock.acquire(blocking=False):
        raise HTTPException(409, "auto zones already running for this camera")
    try:
        if not _global.acquire(blocking=False):
            raise HTTPException(429, "auto zones busy, try again")
        try:
            return await run_in_threadpool(_run, ctx, cid)
        finally:
            _global.release()
    finally:
        lock.release()


class DivideIn(BaseModel):
    polygon: list[list[float]]
    count: int | None = Field(default=None, ge=1, le=60)


def _divide(ctx: AppContext, cid: int, body: DivideIn) -> dict:
    img = ctx.adapter.latest_frame(cid)
    if img is None:
        raise HTTPException(409, "no picture from this camera yet")
    cars = []
    if body.count is None and getattr(ctx.adapter, "kind", "") != "unavailable":
        try:   # parked cars hint the stall width; without the detector the painted lines still count
            cars = _detector().detect(img, size=960, conf=0.3)
        except Exception as e:  # noqa: BLE001
            log.warning("divide row: detector unavailable: %s", e)
    return autozones.divide_row(img, body.polygon, cars, body.count)


@router.post("/cameras/{cid}/zones/divide", dependencies=[Depends(operator)])
async def divide_row(cid: int, body: DivideIn, ctx: AppContext = Depends(get_ctx)):
    """Split a drawn row of stalls (4 corners) into equal stalls in perspective. Nothing is saved."""
    if cid not in ctx.runtime.cameras:
        raise HTTPException(404, "camera not found")
    if len(body.polygon) != 4 or any(len(p) != 2 for p in body.polygon):
        raise HTTPException(422, "draw the row with exactly 4 corners")
    with _locks_guard:
        lock = _locks.setdefault(cid, threading.Lock())
    if not lock.acquire(blocking=False):
        raise HTTPException(409, "auto zones already running for this camera")
    try:
        return await run_in_threadpool(_divide, ctx, cid, body)
    finally:
        lock.release()
