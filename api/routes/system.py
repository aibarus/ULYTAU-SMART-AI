from __future__ import annotations

import os
import time

import psutil
from fastapi import APIRouter, Depends, HTTPException, Query

from ..auth import admin, viewer
from ..context import AppContext, get_ctx
from ..locale import LANGS
from ..settings_store import PUBLIC_KEYS

router = APIRouter(prefix="/api", tags=["system"])
_proc = psutil.Process(os.getpid())
_proc.cpu_percent(None)


@router.get("/settings", dependencies=[Depends(viewer)])
def get_settings(ctx: AppContext = Depends(get_ctx)):
    return ctx.settings.public()


@router.put("/settings", dependencies=[Depends(admin)])
def put_settings(body: dict, ctx: AppContext = Depends(get_ctx)):
    patch = {k: v for k, v in body.items() if k in PUBLIC_KEYS}
    if "language_default" in patch and patch["language_default"] not in LANGS:
        raise HTTPException(422, "language_default must be kk, ru or en")
    if "modules_enabled" in patch:
        mods = patch["modules_enabled"]
        if not isinstance(mods, list) or any(m not in ("yellow_line", "parking") for m in mods):
            raise HTTPException(422, "modules_enabled must list yellow_line and/or parking")
    for k in ("mrp_kzt", "retention_days"):
        if k in patch and (not isinstance(patch[k], (int, float)) or patch[k] < 0):
            raise HTTPException(422, f"{k} must be a non-negative number")
    for k in ("yl", "engine"):
        if k in patch and not isinstance(patch[k], dict):
            raise HTTPException(422, f"{k} must be an object")
    return ctx.settings.update(patch)


@router.get("/system/health", dependencies=[Depends(viewer)])
def health(ctx: AppContext = Depends(get_ctx)):
    rt = ctx.runtime
    try:
        workers = ctx.adapter.stats().get("workers", [])
    except Exception:  # noqa: BLE001
        workers = []
    cams = []
    for cid in sorted(rt.cameras):
        h = rt.camera_health(cid)
        cams.append({"id": cid, "fps": h.get("fps", 0), "latency_ms": h.get("latency_ms", 0), "state": h.get("state")})
    return {"cpu_pct": psutil.cpu_percent(None), "process_cpu_pct": _proc.cpu_percent(None),
            "mem_mb": round(_proc.memory_info().rss / 1e6, 1), "workers": workers, "cameras": cams,
            "uptime_s": round(time.time() - ctx.started_ts), "engine": ctx.adapter.kind,
            "engine_error": ctx.adapter.error, "modules": sorted(rt.modules), "ws_clients": ctx.hub.client_count}


@router.get("/system/logs", dependencies=[Depends(admin)])
def logs(lines: int = Query(200, ge=1, le=2000), ctx: AppContext = Depends(get_ctx)):
    return {"lines": list(ctx.log.lines)[-lines:]}
