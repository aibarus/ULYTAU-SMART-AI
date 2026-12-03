from __future__ import annotations

import asyncio
import base64
import os
import re
import threading
import time
import uuid
import weakref
from pathlib import Path

import cv2
import numpy as np
from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from engine.camera_manager import MAX_VIEW_WIDTH, fit_width, jpeg_bytes
from engine.drawing import scale_geometry
from engine.types import Zone

from .. import dto
from ..auth import operator, viewer
from ..context import AppContext, get_ctx
from ..engine_adapter import CameraSpec
from ..jobs import probe_video
from ..models import Camera, ZoneRow

router = APIRouter(prefix="/api", tags=["cameras"])

SOURCE_TYPES = ("rtsp", "mjpeg", "snapshot", "usb", "file")
MODULES = ("yellow_line", "parking")
ZONE_KINDS = ("yellow_1_4", "yellow_1_10", "yellow_1_17", "space", "gate", "boundary")


class CameraIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    location: str = ""
    group: str = ""
    source_type: str = "rtsp"
    url: str = ""
    username: str = ""
    password: str = ""
    preset: str | None = None
    channel: int = 1
    modules: list[str] = Field(default_factory=list)
    enabled: bool = True
    fps_cap: int = 8
    infer_size: int = 640


class CameraTestIn(CameraIn):
    """The wizard tests the stream before the camera has a name."""
    name: str = ""


class CameraPatch(BaseModel):
    name: str | None = None
    location: str | None = None
    group: str | None = None
    source_type: str | None = None
    url: str | None = None
    username: str | None = None
    password: str | None = None
    preset: str | None = None
    channel: int | None = None
    modules: list[str] | None = None
    enabled: bool | None = None
    fps_cap: int | None = None
    infer_size: int | None = None


class ZoneIn(BaseModel):
    id: int = 0
    camera_id: int | None = None
    kind: str
    label: str = ""
    polygon: list[list[float]]
    params: dict = Field(default_factory=dict)


class CopyIn(BaseModel):
    to_camera_id: int
    transform: list[list[float]] | None = None


def _validate(source_type: str | None, modules: list[str] | None, fps_cap: int | None, infer_size: int | None):
    if source_type is not None and source_type not in SOURCE_TYPES:
        raise HTTPException(422, f"source_type must be one of {', '.join(SOURCE_TYPES)}")
    if modules is not None and any(m not in MODULES for m in modules):
        raise HTTPException(422, f"modules must be among {', '.join(MODULES)}")
    if fps_cap is not None and not 1 <= fps_cap <= 30:
        raise HTTPException(422, "fps_cap must be 1-30")
    if infer_size is not None and not 160 <= infer_size <= 1920:
        raise HTTPException(422, "infer_size must be 160-1920")


def _get(s: Session, cid: int) -> Camera:
    cam = s.get(Camera, cid)
    if cam is None:
        raise HTTPException(404, "camera not found")
    return cam


def _camera_out(ctx: AppContext, c: Camera) -> dict:
    """Camera DTO plus the full-resolution frame size (null until a frame was seen): the console draws zones
    over a possibly downscaled stream in that coordinate space."""
    try:
        size = ctx.adapter.frame_size(c.id)
    except Exception:  # noqa: BLE001
        size = None
    return {**dto.camera_dto(c, ctx.runtime.camera_health(c.id)), "frame_size": list(size) if size else None}


@router.get("/cameras", dependencies=[Depends(viewer)])
def list_cameras(ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        cams = s.exec(select(Camera).order_by(Camera.id)).all()
    return [_camera_out(ctx, c) for c in cams]


@router.get("/cameras/presets", dependencies=[Depends(viewer)])
def presets(ctx: AppContext = Depends(get_ctx)):
    return ctx.adapter.presets()


@router.post("/cameras/discover", dependencies=[Depends(operator)])
async def discover(ctx: AppContext = Depends(get_ctx)):
    return await run_in_threadpool(ctx.adapter.discover, 3.0)


@router.post("/cameras/test", dependencies=[Depends(operator)])
async def test_camera(body: CameraTestIn, ctx: AppContext = Depends(get_ctx)):
    _validate(body.source_type, None, None, None)
    password = body.password
    spec = CameraSpec(id=0, name=body.name, source_type=body.source_type, url=body.url, username=body.username,
                      password=password, channel=body.channel)
    res = await run_in_threadpool(ctx.adapter.test_source, spec, 6.0)
    if not res.ok or res.frame is None:
        return {"ok": False, "error": res.error or "no frame"}
    h, w = res.frame.shape[:2]
    small = res.frame
    if w > 960:
        small = cv2.resize(res.frame, (960, int(h * 960 / w)))
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return {"ok": True, "width": w, "height": h, "snapshot_b64": base64.b64encode(buf).decode() if ok else None}


VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".mpg", ".mpeg", ".ts"}
MAX_VIDEO = 1024 * 1024 * 1024


@router.post("/cameras/upload-video", dependencies=[Depends(operator)], status_code=201)
async def upload_video(video: UploadFile = File(...), ctx: AppContext = Depends(get_ctx)):
    """Store a clip on the server so a `file` camera can play it; returns the server path for `url`."""
    name = Path(video.filename or "clip.mp4").name
    ext = Path(name).suffix.lower() or ".mp4"
    if ext not in VIDEO_EXT:
        raise HTTPException(422, f"unsupported video type {ext}")
    stem = re.sub(r"[^\w.-]+", "_", Path(name).stem).strip("._")[:60] or "clip"
    d = ctx.data_dir / "videos"
    d.mkdir(parents=True, exist_ok=True)
    dst = d / f"{uuid.uuid4().hex[:8]}_{stem}{ext}"

    def _save() -> int:
        size = 0
        with dst.open("wb") as f:
            while chunk := video.file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_VIDEO:
                    raise HTTPException(413, "video is larger than 1 GB")
                f.write(chunk)
        return size

    try:
        size = await run_in_threadpool(_save)
        info = await run_in_threadpool(probe_video, dst)
    except HTTPException:
        dst.unlink(missing_ok=True)
        raise
    except ValueError as e:
        dst.unlink(missing_ok=True)
        raise HTTPException(422, str(e)) from None
    return {"path": str(dst.resolve()), "filename": name, "size": size,
            "width": info["width"], "height": info["height"], "duration_s": info["duration_s"]}


@router.post("/cameras", dependencies=[Depends(operator)], status_code=201)
def create_camera(body: CameraIn, ctx: AppContext = Depends(get_ctx)):
    _validate(body.source_type, body.modules, body.fps_cap, body.infer_size)
    data = body.model_dump()
    if data["password"] == "***":
        data["password"] = ""
    cam = Camera(**data)
    with Session(ctx.db) as s:
        s.add(cam)
        s.commit()
        s.refresh(cam)
    ctx.runtime.camera_changed(cam)
    return _camera_out(ctx, cam)


@router.put("/cameras/{cid}", dependencies=[Depends(operator)])
def update_camera(cid: int, body: CameraPatch, ctx: AppContext = Depends(get_ctx)):
    patch = body.model_dump(exclude_unset=True)
    patch.pop("id", None)
    _validate(patch.get("source_type"), patch.get("modules"), patch.get("fps_cap"), patch.get("infer_size"))
    if patch.get("password") == "***":
        patch.pop("password")
    with Session(ctx.db) as s:
        cam = _get(s, cid)
        for k, v in patch.items():
            if k == "name" and not v:
                raise HTTPException(422, "name cannot be empty")
            setattr(cam, k, list(v) if isinstance(v, list) else v)
        s.add(cam)
        s.commit()
        s.refresh(cam)
    ctx.runtime.camera_changed(cam)
    return _camera_out(ctx, cam)


@router.delete("/cameras/{cid}", dependencies=[Depends(operator)], status_code=204)
def delete_camera(cid: int, ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        cam = _get(s, cid)
        for z in s.exec(select(ZoneRow).where(ZoneRow.camera_id == cid)).all():
            s.delete(z)
        s.delete(cam)
        s.commit()
    ctx.runtime.camera_removed(cid)
    _live.forget(cid)
    return Response(status_code=204)


@router.get("/camera-groups", dependencies=[Depends(viewer)])
def camera_groups(ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        cams = s.exec(select(Camera).order_by(Camera.id)).all()
    groups: dict[str, list[int]] = {}
    for c in cams:
        groups.setdefault(c.group or "", []).append(c.id)
    return [{"name": k, "camera_ids": v} for k, v in groups.items()]


# ------------------------------------------------------------------ frames

def _last_frame_path(ctx: AppContext, cid: int):
    return ctx.data_dir / "cameras" / f"{cid}_last.jpg"


def _jpeg(img: np.ndarray, quality: int = 80) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise HTTPException(500, "cannot encode frame")
    return buf.tobytes()


def _overlayed(ctx: AppContext, cid: int, img: np.ndarray, scale: float = 1.0) -> np.ndarray:
    """`img` with zones and tracks drawn on it. `scale` = img width / full-resolution width: on a resized live
    image the geometry is scaled down and drawn at display resolution, so lines and text stay crisp."""
    rt = ctx.runtime
    live = rt.live.get(cid)
    tracks = live["tracks"] if live and time.time() - live["ts"] < 3 else []
    zones, tracks = scale_geometry(rt.zones_for(cid), tracks, scale)
    return ctx.adapter.draw_overlay(img, zones, tracks, time.time(), rt.overlay_extra(cid))


@router.get("/cameras/{cid}/snapshot", dependencies=[Depends(viewer)])
def snapshot(cid: int, overlay: int = 0, ctx: AppContext = Depends(get_ctx)):
    if cid not in ctx.runtime.cameras:
        raise HTTPException(404, "camera not found")
    img = ctx.adapter.latest_frame(cid)
    path = _last_frame_path(ctx, cid)
    if img is None:
        if path.exists():
            return Response(path.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store",
                                                                                 "X-Frame-Stale": "1"})
        raise HTTPException(503, "no frame from this camera yet")
    raw = _jpeg(img, 85)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or time.time() - path.stat().st_mtime > 30:
            path.write_bytes(raw)
    except OSError:
        pass
    body = _jpeg(_overlayed(ctx, cid, img)) if overlay else raw
    return Response(body, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# Live view JPEG quality: 85 keeps edges and plates clean at about 1.3x the bytes of 75 for the same encode CPU.
# Override per request (?quality=), with the `video.live_jpeg_quality` setting, or CCTV_LIVE_JPEG_QUALITY.
LIVE_QUALITY = _env_int("CCTV_LIVE_JPEG_QUALITY", 85)
_WIDTH_STEPS = (320, 480, 640, 960, 1280, 1920)


def _snap_width(max_width: int) -> int:
    """Round a requested width up to a few fixed steps, capped at 1920 (0 = full size, itself capped at 1920
    when encoding), so viewers share encodes and a client cannot fill the JPEG cache with hundreds of sizes."""
    if max_width <= 0:
        return 0
    return next((w for w in _WIDTH_STEPS if w >= max_width), MAX_VIEW_WIDTH)


def _view_width(img_w: int, snapped: int) -> int:
    """The width actually encoded for a source `img_w` wide: 0 (native) whenever the request would not shrink the
    frame, so every viewer of a small camera shares one encode."""
    target = min(snapped or MAX_VIEW_WIDTH, MAX_VIEW_WIDTH)
    return 0 if img_w <= target else target


def _live_quality(ctx: AppContext, quality: int) -> int:
    q = int(quality or 0)
    if q <= 0:
        try:
            q = int(ctx.settings.get("video.live_jpeg_quality", None) or LIVE_QUALITY)
        except Exception:  # noqa: BLE001 - no settings store (tests) or a junk value
            q = LIVE_QUALITY
    return int(round(max(40, min(95, q)) / 5) * 5)   # a few steps only: viewers share encodes


class _LiveJpegs:
    """JPEGs of each camera's latest frames by (overlay, quality, width): N viewers of a frame cost one encode
    (a viewer arriving while it runs waits for it instead of encoding again). Keyed by the frame object, held
    weakly, and only the last two frames per camera are kept, so the cache never pins old full-size frames."""

    MAX_VARIANTS = 16
    FRAMES = 2

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cams: dict[int, list[tuple[weakref.ref, dict, dict]]] = {}

    def get(self, cid: int, img: np.ndarray, key: tuple, make) -> bytes | None:
        with self._lock:
            slots = self._cams.setdefault(cid, [])
            ent = next((e for e in slots if e[0]() is img), None)
            if ent is None:
                ent = (weakref.ref(img), {}, {})
                slots.insert(0, ent)
                del slots[self.FRAMES:]
            data = ent[1].get(key)
            if data is not None:
                return data
            busy = ent[2].setdefault(key, threading.Lock())
        with busy:
            with self._lock:
                data = ent[1].get(key)
            if data is not None:
                return data
            data = make()
            if data is not None:
                with self._lock:
                    if len(ent[1]) < self.MAX_VARIANTS:
                        ent[1][key] = data
        return data

    def forget(self, cid: int) -> None:
        with self._lock:
            self._cams.pop(cid, None)

    def size(self) -> int:
        with self._lock:
            return sum(len(e[1]) for slots in self._cams.values() for e in slots)


_live = _LiveJpegs()


def _stream_part(ctx: AppContext, cid: int, img: np.ndarray, overlay: int, max_width: int,
                 quality: int = LIVE_QUALITY) -> bytes | None:
    """One MJPEG part: `img` resized to the viewer's (snapped) width, the overlay drawn at that display size,
    encoded once per frame and variant and shared by every viewer of the camera."""
    width = _view_width(img.shape[1], max_width)
    q = int(quality)

    def make() -> bytes | None:
        out = fit_width(img, width)
        if overlay:
            out = _overlayed(ctx, cid, out, out.shape[1] / img.shape[1])
        return jpeg_bytes(out, q)

    return _live.get(cid, img, (1 if overlay else 0, q, width), make)


@router.get("/cameras/{cid}/stream", dependencies=[Depends(viewer)])
async def stream(cid: int, request: Request, overlay: int = 1, fps: float = 10.0, max_width: int = 0,
                 quality: int = 0, ctx: AppContext = Depends(get_ctx)):
    """MJPEG. `fps` caps the rate (0.5..15); `max_width` (px, 0 = full, at most 1920) sizes the picture for the
    viewer's tile; `quality` (40..95, 0 = the live default, 85). Nothing is encoded while nobody watches, a frame
    is never sent twice, and viewers of the same camera and size share each encode."""
    if cid not in ctx.runtime.cameras:
        raise HTTPException(404, "camera not found")
    period = 1.0 / max(0.5, min(fps, 15.0))
    mw = _snap_width(max_width)
    q = _live_quality(ctx, quality)
    boundary = "frame"

    def part(data: bytes) -> bytes:
        return (f"--{boundary}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(data)}\r\n\r\n").encode() + data + b"\r\n"

    async def gen():
        last = None  # the source frame object itself: identity tells a new frame from a repeat
        sent_placeholder = False
        due = 0.0    # earliest time of the next part: the rate holds whatever the encode took
        while True:
            if await request.is_disconnected():
                return
            img = ctx.adapter.latest_frame(cid)
            if img is None:
                last = None
                if not sent_placeholder:
                    sent_placeholder = True
                    ph = np.full((270, 480, 3), 40, np.uint8)
                    cv2.putText(ph, "no signal", (170, 140), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (200, 200, 200), 2,
                                cv2.LINE_AA)
                    yield part(await run_in_threadpool(_jpeg, ph, 70))
                await asyncio.sleep(0.5)
                continue
            sent_placeholder = False
            now = time.monotonic()
            if img is last:               # no new frame yet
                await asyncio.sleep(period / 2)
                continue
            if now < due:                 # a new frame, but too soon: take whatever is newest when due
                await asyncio.sleep(due - now)
                continue
            last = img
            due = now + period
            data = await run_in_threadpool(_stream_part, ctx, cid, img, overlay, mw, q)
            if data:
                yield part(data)

    return StreamingResponse(gen(), media_type=f"multipart/x-mixed-replace; boundary={boundary}",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ zones

def _zones(s: Session, cid: int) -> list[ZoneRow]:
    return s.exec(select(ZoneRow).where(ZoneRow.camera_id == cid).order_by(ZoneRow.position, ZoneRow.id)).all()


def _check_zone(z: ZoneIn) -> None:
    if z.kind not in ZONE_KINDS:
        raise HTTPException(422, f"zone kind must be one of {', '.join(ZONE_KINDS)}")
    if any(len(p) != 2 for p in z.polygon):
        raise HTTPException(422, "each polygon point must be [x, y]")
    need = 2 if z.kind == "gate" else 3
    if len(z.polygon) < need:
        raise HTTPException(422, f"a {z.kind} zone needs at least {need} points")
    if z.kind == "gate" and len(z.polygon) != 2:
        raise HTTPException(422, "a gate is a line of exactly 2 points")


def replace_zones(ctx: AppContext, cid: int, items: list[ZoneIn]) -> list[dict]:
    for z in items:
        _check_zone(z)
    with Session(ctx.db) as s:
        _get(s, cid)
        existing = {r.id: r for r in _zones(s, cid)}
        keep: list[ZoneRow] = []
        for pos, z in enumerate(items):
            row = existing.pop(z.id, None) if z.id and z.id > 0 else None
            if row is None:
                row = ZoneRow(camera_id=cid, kind=z.kind)
            row.kind, row.label, row.position = z.kind, z.label, pos
            row.polygon = [[float(x), float(y)] for x, y in z.polygon]
            row.params = dict(z.params or {})
            s.add(row)
            keep.append(row)
        for r in existing.values():
            s.delete(r)
        s.commit()
        for r in keep:
            s.refresh(r)
        zones = [dto.zone_from_row(r) for r in keep]
    ctx.runtime.zones_changed(cid, zones)
    return [dto.zone_dto(z) for z in zones]


@router.get("/cameras/{cid}/zones", dependencies=[Depends(viewer)])
def get_zones(cid: int, ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        _get(s, cid)
        return [dto.zone_dto(dto.zone_from_row(r)) for r in _zones(s, cid)]


@router.put("/cameras/{cid}/zones", dependencies=[Depends(operator)])
def put_zones(cid: int, items: list[ZoneIn], ctx: AppContext = Depends(get_ctx)):
    return replace_zones(ctx, cid, items)


def _apply(h: np.ndarray, pts: list[list[float]]) -> list[list[float]]:
    a = np.array(pts, np.float64).reshape(-1, 1, 2)
    out = cv2.perspectiveTransform(a, h).reshape(-1, 2)
    return [[round(float(x), 1), round(float(y), 1)] for x, y in out]


@router.post("/cameras/{cid}/zones/copy", dependencies=[Depends(operator)])
def copy_zones(cid: int, body: CopyIn, ctx: AppContext = Depends(get_ctx)):
    if body.to_camera_id == cid:
        raise HTTPException(422, "pick another camera")
    h = None
    if body.transform is not None:
        h = np.array(body.transform, np.float64)
        if h.shape != (3, 3):
            raise HTTPException(422, "transform must be a 3x3 matrix")
    with Session(ctx.db) as s:
        _get(s, body.to_camera_id)
        src = [dto.zone_from_row(r) for r in _zones(s, _get(s, cid).id)]
    items = [ZoneIn(id=0, kind=z.kind, label=z.label,
                    polygon=_apply(h, [list(p) for p in z.polygon]) if h is not None else [list(p) for p in z.polygon],
                    params=dict(z.params)) for z in src]
    return replace_zones(ctx, body.to_camera_id, items)


def zone_objects(ctx: AppContext, cid: int) -> list[Zone]:
    return ctx.runtime.zones_for(cid)
