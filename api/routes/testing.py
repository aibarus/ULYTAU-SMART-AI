from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path

import cv2
from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from ..auth import operator, viewer
from ..context import AppContext, get_ctx
from ..engine_adapter import unavailable_message
from ..jobs import events_csv, probe_video
from ..models import JobRow
from .cameras import ZONE_KINDS

router = APIRouter(prefix="/api/testing", tags=["testing"])

VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".mpg", ".mpeg", ".ts"}
MAX_VIDEO = 1024 * 1024 * 1024


class JobZone(BaseModel):
    id: int = 0
    camera_id: int | None = None
    kind: str
    label: str = ""
    polygon: list[list[float]]
    params: dict = Field(default_factory=dict)


def _job(ctx: AppContext, job_id: str) -> JobRow:
    with Session(ctx.db) as s:
        j = s.get(JobRow, job_id)
    if j is None:
        raise HTTPException(404, "job not found")
    return j


def _dto(j: JobRow) -> dict:
    return {"id": j.id, "state": j.state, "progress": round(j.progress, 4), "fps": j.fps,
            "events_count": j.events_count, "error": j.error, "modules": j.modules, "speedup": j.speedup,
            "width": j.width, "height": j.height, "duration_s": round(j.duration_s, 2), "created_ts": j.created_ts,
            "filename": j.filename, "zones": j.zones}


def _norm_zones(raw: list) -> list[dict]:
    zones = [JobZone.model_validate(z) for z in raw]
    out, used = [], {z.id for z in zones if z.id > 0}
    nxt = 1
    for z in zones:
        if z.kind not in ZONE_KINDS:
            raise HTTPException(422, f"zone kind must be one of {', '.join(ZONE_KINDS)}")
        if len(z.polygon) < (2 if z.kind == "gate" else 3):
            raise HTTPException(422, f"zone {z.label or z.kind} has too few points")
        zid = z.id
        if zid <= 0:
            while nxt in used:
                nxt += 1
            zid = nxt
            used.add(zid)
        out.append({"id": zid, "camera_id": 0, "kind": z.kind, "label": z.label,
                    "polygon": [[float(x), float(y)] for x, y in z.polygon], "params": z.params})
    return out


def _parse_modules(raw: str) -> list[str]:
    raw = (raw or "").strip()
    if raw.startswith("["):
        try:
            items = json.loads(raw)
        except ValueError:
            raise HTTPException(422, "modules must be a list") from None
    else:
        items = [m.strip() for m in raw.split(",") if m.strip()]
    mods = [m for m in items if m in ("yellow_line", "parking")]
    if not mods:
        raise HTTPException(422, "choose at least one module")
    return mods


@router.get("/jobs", dependencies=[Depends(viewer)])
def list_jobs(ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        return [_dto(j) for j in s.exec(select(JobRow).order_by(col(JobRow.created_ts).desc())).all()]


@router.post("/jobs", dependencies=[Depends(operator)], status_code=201)
async def create_job(video: UploadFile = File(...), modules: str = Form("yellow_line,parking"),
                     speedup: float = Form(1.0), zones: str | None = Form(None), ctx: AppContext = Depends(get_ctx)):
    mods = _parse_modules(modules)
    if not 1 <= speedup <= 60:
        raise HTTPException(422, "speedup must be 1-60")
    ext = Path(video.filename or "clip.mp4").suffix.lower() or ".mp4"
    if ext not in VIDEO_EXT:
        raise HTTPException(422, f"unsupported video type {ext}")
    zlist = []
    if zones:
        try:
            zlist = _norm_zones(json.loads(zones))
        except ValueError:
            raise HTTPException(422, "zones must be a JSON list") from None
    job_id = uuid.uuid4().hex[:12]
    d = ctx.data_dir / "jobs" / job_id
    d.mkdir(parents=True, exist_ok=True)
    dst = d / f"input{ext}"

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
        await run_in_threadpool(_save)
        info = await run_in_threadpool(probe_video, dst)
    except HTTPException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    except ValueError as e:
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(422, str(e)) from None
    cv2.imwrite(str(d / "first_frame.jpg"), info["frame"], [cv2.IMWRITE_JPEG_QUALITY, 88])
    job = JobRow(id=job_id, filename=video.filename or "", state="ready" if zlist else "uploaded", modules=mods,
                 speedup=speedup, zones=zlist, width=info["width"], height=info["height"],
                 duration_s=info["duration_s"], video_fps=info["fps"])
    with Session(ctx.db) as s:
        s.add(job)
        s.commit()
    return {"job_id": job_id, "width": info["width"], "height": info["height"], "duration_s": info["duration_s"]}


@router.get("/jobs/{job_id}", dependencies=[Depends(viewer)])
def get_job(job_id: str, ctx: AppContext = Depends(get_ctx)):
    return _dto(_job(ctx, job_id))


@router.put("/jobs/{job_id}/zones", dependencies=[Depends(operator)])
def put_job_zones(job_id: str, zones: list[dict], ctx: AppContext = Depends(get_ctx)):
    j = _job(ctx, job_id)
    if j.state == "processing":
        raise HTTPException(409, "the job is processing")
    z = _norm_zones(zones)
    with Session(ctx.db) as s:
        row = s.get(JobRow, job_id)
        row.zones = z
        if row.state == "uploaded":
            row.state = "ready"
        s.add(row)
        s.commit()
    return z


@router.post("/jobs/{job_id}/start", dependencies=[Depends(operator)])
def start_job(job_id: str, ctx: AppContext = Depends(get_ctx)):
    j = _job(ctx, job_id)
    if j.state == "processing":
        raise HTTPException(409, "the job is already processing")
    if ctx.adapter.error:
        raise HTTPException(503, unavailable_message(ctx.adapter.error))
    ctx.jobs.start(job_id)
    return {"ok": True, "state": "processing"}


@router.post("/jobs/{job_id}/cancel", dependencies=[Depends(operator)])
def cancel_job(job_id: str, ctx: AppContext = Depends(get_ctx)):
    _job(ctx, job_id)
    ctx.jobs.cancel(job_id)
    return {"ok": True}


@router.delete("/jobs/{job_id}", dependencies=[Depends(operator)], status_code=204)
def delete_job(job_id: str, ctx: AppContext = Depends(get_ctx)):
    j = _job(ctx, job_id)
    if j.state == "processing":
        raise HTTPException(409, "cancel the job first")
    with Session(ctx.db) as s:
        s.delete(s.get(JobRow, job_id))
        s.commit()
    shutil.rmtree(ctx.data_dir / "jobs" / job_id, ignore_errors=True)
    return Response(status_code=204)


def _file(ctx: AppContext, job_id: str, name: str) -> Path:
    _job(ctx, job_id)
    p = ctx.data_dir / "jobs" / job_id / name
    if not p.exists():
        raise HTTPException(404, f"{name} is not ready")
    return p


@router.get("/jobs/{job_id}/first_frame.jpg", dependencies=[Depends(viewer)])
def first_frame(job_id: str, ctx: AppContext = Depends(get_ctx)):
    return FileResponse(_file(ctx, job_id, "first_frame.jpg"), media_type="image/jpeg")


@router.get("/jobs/{job_id}/annotated.mp4", dependencies=[Depends(viewer)])
def annotated(job_id: str, ctx: AppContext = Depends(get_ctx)):
    # FileResponse answers Range requests with 206, so <video> can seek
    return FileResponse(_file(ctx, job_id, "annotated.mp4"), media_type="video/mp4",
                        headers={"Cache-Control": "no-cache"})


def _events(ctx: AppContext, job_id: str) -> list[dict]:
    j = _job(ctx, job_id)
    p = ctx.data_dir / "jobs" / job_id / "events.json"
    if not p.exists():
        if j.state in ("done",):
            return []
        raise HTTPException(404, "events are not ready")
    return json.loads(p.read_text(encoding="utf-8"))


@router.get("/jobs/{job_id}/events.json", dependencies=[Depends(viewer)])
def events_json(job_id: str, ctx: AppContext = Depends(get_ctx)):
    return _events(ctx, job_id)


@router.get("/jobs/{job_id}/events.csv", dependencies=[Depends(viewer)])
def events_csv_route(job_id: str, lang: str = "kk", ctx: AppContext = Depends(get_ctx)):
    body = events_csv(_events(ctx, job_id), lang)
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="events-{job_id}.csv"'})
