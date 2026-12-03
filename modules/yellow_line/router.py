"""HTTP API mounted at /api/yellow_line (docs/contracts.md)."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel
from sqlmodel import Session, func, select

from modules.common.i18n import lang_of, tr
from modules.common.appearance import CATEGORIES
from modules.common import plates as pl
from modules.common.runtime import ALMATY, csv_bytes, fmt_dt, fmt_duration

from .models import YLViolation
from .reports import evidence_pdf


class RejectBody(BaseModel):
    reason: str


class CategoryBody(BaseModel):
    category: str | None = None


def _filtered(q, status, camera_id, from_, to, plate=None):
    if status:
        q = q.where(YLViolation.status == status)
    if camera_id is not None:
        q = q.where(YLViolation.camera_id == camera_id)
    if from_ is not None:
        q = q.where(YLViolation.flagged_ts >= from_)
    if to is not None:
        q = q.where(YLViolation.flagged_ts <= to)
    p = pl.normalize(plate)
    if p:
        q = q.where(YLViolation.plate.contains(p))
    return q


def build_router(mod) -> APIRouter:
    r = APIRouter(tags=["yellow_line"])

    def get_or_404(s: Session, vid: int) -> YLViolation:
        v = s.get(YLViolation, vid)
        if v is None:
            raise HTTPException(404, "violation not found")
        return v

    @r.get("/violations")
    def list_violations(status: str | None = None, camera_id: int | None = None,
                        from_: float | None = Query(None, alias="from"), to: float | None = None,
                        plate: str | None = None,
                        limit: int = Query(200, ge=1, le=5000),
                        offset: int = Query(0, ge=0)):
        with Session(mod.engine) as s:
            total = s.exec(_filtered(select(func.count()).select_from(YLViolation),
                                     status, camera_id, from_, to, plate)).one()
            rows = s.exec(_filtered(select(YLViolation), status, camera_id, from_, to, plate)
                          .order_by(YLViolation.flagged_ts.desc()).offset(offset).limit(limit)).all()
            return {"items": [v.dto() for v in rows], "total": total}

    @r.post("/violations/{vid}/confirm")
    def confirm(vid: int):
        with mod._lock, Session(mod.engine) as s:
            v = get_or_404(s, vid)
            v.status, v.reject_reason, v.decided_ts = "confirmed", None, mod.services.now()
            s.add(v)
            s.commit()
            s.refresh(v)
            return v.dto()

    @r.post("/violations/{vid}/reject")
    def reject(vid: int, body: RejectBody):
        reason = body.reason.strip()
        if not reason:
            raise HTTPException(422, "a reject reason is required")
        with mod._lock, Session(mod.engine) as s:
            v = get_or_404(s, vid)
            v.status, v.reject_reason, v.decided_ts = "rejected", reason[:500], mod.services.now()
            s.add(v)
            s.commit()
            s.refresh(v)
            return v.dto()

    @r.get("/categories")
    def categories():
        return {"items": list(CATEGORIES)}

    @r.put("/violations/{vid}/category")
    def set_category(vid: int, body: CategoryBody):
        cat = (body.category or "").strip().lower() or None
        if cat is not None and cat not in CATEGORIES:
            raise HTTPException(422, f"unknown category: {body.category}")
        dto = mod.set_category(vid, cat)
        if dto is None:
            raise HTTPException(404, "violation not found")
        return dto

    @r.get("/violations/export.csv")
    def export_csv(status: str | None = None, camera_id: int | None = None,
                   from_: float | None = Query(None, alias="from"), to: float | None = None,
                   plate: str | None = None, lang: str | None = None):
        lg = lang_of(lang)
        with Session(mod.engine) as s:
            rows = s.exec(_filtered(select(YLViolation), status, camera_id, from_, to, plate)
                          .order_by(YLViolation.flagged_ts.desc())).all()
        header = ["id", tr(lg, "camera"), tr(lg, "yl.zone"), tr(lg, "plate"), "plate_conf", tr(lg, "yl.started"),
                  tr(lg, "yl.flagged"), tr(lg, "yl.ended"), tr(lg, "duration"), "duration_s",
                  tr(lg, "yl.fine_ref") + " (MRP)", tr(lg, "yl.fine_ref") + " (₸)", tr(lg, "yl.repeat"),
                  tr(lg, "category"), tr(lg, "status"), tr(lg, "yl.reject_reason")]
        data = [[v.id, v.camera_id, f"{tr(lg, 'enum.zone.' + v.zone_kind)} · {v.zone_label}",
                 v.plate if pl.is_known(v.plate) else "", round(v.plate_conf or 0.0, 2) if pl.is_known(v.plate) else "",
                 fmt_dt(v.started_ts), fmt_dt(v.flagged_ts), fmt_dt(v.ended_ts) if v.ended_ts else "",
                 fmt_duration(v.duration_s), round(v.duration_s), v.fine_mrp, v.fine_kzt,
                 tr(lg, "yes") if v.repeat else tr(lg, "no"),
                 v.category or "", tr(lg, f"enum.vstatus.{v.status}"),
                 v.reject_reason or ""] for v in rows]
        return Response(csv_bytes(header, data), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="violations.csv"'})

    @r.get("/violations/{vid}/evidence.pdf")
    def evidence(vid: int, lang: str | None = None):
        with Session(mod.engine) as s:
            v = get_or_404(s, vid)
            pdf = evidence_pdf(mod, v, lang_of(lang))
        return Response(pdf, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="violation-{vid}.pdf"'})

    @r.get("/stats")
    def stats(from_: float | None = Query(None, alias="from"), to: float | None = None):
        with Session(mod.engine) as s:
            rows = s.exec(_filtered(select(YLViolation), None, None, from_, to)).all()
        by_kind: dict[str, int] = {}
        by_hour = [0] * 24
        counts = {"confirmed": 0, "rejected": 0, "pending": 0}
        for v in rows:
            by_kind[v.zone_kind] = by_kind.get(v.zone_kind, 0) + 1
            by_hour[datetime.fromtimestamp(v.flagged_ts, ALMATY).hour] += 1
            if v.status in counts:
                counts[v.status] += 1
        return {"by_zone_kind": by_kind, "by_hour": by_hour, **counts}

    return r
