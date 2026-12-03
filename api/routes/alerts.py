from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from ..auth import admin, operator, viewer
from ..context import AppContext, get_ctx
from ..locale import t as tr
from ..models import AlertChannel, AlertEvent, AlertRule

router = APIRouter(prefix="/api", tags=["alerts"])

CHANNEL_TYPES = ("telegram", "webhook", "mqtt")
EVENT_TYPES = ("violation_candidate", "lot_almost_full", "camera_offline", "camera_online",
               "session_open", "session_close", "space_occupied", "space_freed", "zone_enter", "zone_exit",
               "stationary", "gate_cross")
SECRET_KEYS = ("bot_token", "password", "secret")
MASK = "***"


class ChannelIn(BaseModel):
    id: int | None = None
    type: str
    name: str = ""
    config: dict = Field(default_factory=dict)
    enabled: bool = True


class RuleIn(BaseModel):
    id: int | None = None
    event_type: str
    camera_ids: list[int] | None = None
    module: str | None = None
    channel_ids: list[int] = Field(default_factory=list)
    params: dict = Field(default_factory=dict)
    enabled: bool = True


def _mask(cfg: dict) -> dict:
    return {k: (MASK if k in SECRET_KEYS and v else v) for k, v in (cfg or {}).items()}


def _channel_dto(c: AlertChannel) -> dict:
    return {"id": c.id, "type": c.type, "name": c.name, "config": _mask(c.config), "enabled": c.enabled}


def _rule_dto(r: AlertRule) -> dict:
    return {"id": r.id, "event_type": r.event_type, "camera_ids": r.camera_ids or None, "module": r.module,
            "channel_ids": r.channel_ids or [], "params": r.params or {}, "enabled": r.enabled}


def _record_dto(a: AlertEvent) -> dict:
    return {"id": a.id, "ts": a.ts, "event_type": a.event_type, "channel_id": a.channel_id, "status": a.status,
            "message": a.message, "error": a.error, "attempts": a.attempts}


def _check_channel(body: ChannelIn) -> None:
    if body.type not in CHANNEL_TYPES:
        raise HTTPException(422, f"type must be one of {', '.join(CHANNEL_TYPES)}")
    c = body.config
    if body.type == "telegram" and not (c.get("bot_token") and c.get("chat_id")):
        raise HTTPException(422, "telegram needs bot_token and chat_id")
    if body.type == "webhook" and not str(c.get("url", "")).startswith(("http://", "https://")):
        raise HTTPException(422, "webhook needs an http(s) url")
    if body.type == "mqtt" and not c.get("host"):
        raise HTTPException(422, "mqtt needs a host")


@router.get("/alert-channels", dependencies=[Depends(viewer)])
def list_channels(ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        return [_channel_dto(c) for c in s.exec(select(AlertChannel).order_by(AlertChannel.id)).all()]


def _save_channel(ctx: AppContext, body: ChannelIn, cid: int | None) -> dict:
    with Session(ctx.db) as s:
        if cid is not None:
            c = s.get(AlertChannel, cid)
            if c is None:
                raise HTTPException(404, "channel not found")
            cfg = dict(body.config)
            for k in SECRET_KEYS:  # a masked secret means "keep the stored one"
                if cfg.get(k) == MASK:
                    cfg[k] = (c.config or {}).get(k, "")
            body = body.model_copy(update={"config": cfg})
        _check_channel(body)
        if cid is None:
            c = AlertChannel(type=body.type, name=body.name, config=dict(body.config), enabled=body.enabled)
        else:
            c.type, c.name, c.config, c.enabled = body.type, body.name, dict(body.config), body.enabled
        s.add(c)
        s.commit()
        s.refresh(c)
    ctx.runtime.alert_store.invalidate()
    return _channel_dto(c)


@router.post("/alert-channels", dependencies=[Depends(admin)], status_code=201)
def create_channel(body: ChannelIn, ctx: AppContext = Depends(get_ctx)):
    return _save_channel(ctx, body, None)


@router.put("/alert-channels/{cid}", dependencies=[Depends(admin)])
def update_channel(cid: int, body: ChannelIn, ctx: AppContext = Depends(get_ctx)):
    return _save_channel(ctx, body, cid)


@router.delete("/alert-channels/{cid}", dependencies=[Depends(admin)], status_code=204)
def delete_channel(cid: int, ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        c = s.get(AlertChannel, cid)
        if c is None:
            raise HTTPException(404, "channel not found")
        s.delete(c)
        for r in s.exec(select(AlertRule)).all():
            if cid in (r.channel_ids or []):
                r.channel_ids = [x for x in r.channel_ids if x != cid]
                s.add(r)
        s.commit()
    ctx.runtime.alert_store.invalidate()
    return Response(status_code=204)


@router.post("/alert-channels/{cid}/test", dependencies=[Depends(operator)])
async def test_channel(cid: int, ctx: AppContext = Depends(get_ctx)):
    lang = ctx.settings.get("language_default", "kk")
    ok, err = await run_in_threadpool(ctx.runtime.dispatcher.test, cid, tr(lang, "alert.test"))
    if err == "channel not found":
        raise HTTPException(404, err)
    return {"ok": ok, "error": err} if err else {"ok": ok}


def _check_rule(body: RuleIn) -> None:
    if body.event_type not in EVENT_TYPES:
        raise HTTPException(422, f"unknown event_type {body.event_type}")
    if body.module not in (None, "", "yellow_line", "parking", "core"):
        raise HTTPException(422, "module must be yellow_line, parking or empty")
    th = body.params.get("threshold_pct")
    if th is not None and not 0 < float(th) <= 100:
        raise HTTPException(422, "threshold_pct must be 1-100")


@router.get("/alert-rules", dependencies=[Depends(viewer)])
def list_rules(ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        return [_rule_dto(r) for r in s.exec(select(AlertRule).order_by(AlertRule.id)).all()]


def _save_rule(ctx: AppContext, body: RuleIn, rid: int | None) -> dict:
    _check_rule(body)
    with Session(ctx.db) as s:
        if rid is None:
            r = AlertRule(event_type=body.event_type)
        else:
            r = s.get(AlertRule, rid)
            if r is None:
                raise HTTPException(404, "rule not found")
        r.event_type = body.event_type
        r.camera_ids = list(body.camera_ids) if body.camera_ids else None
        r.module = body.module or None
        r.channel_ids = list(body.channel_ids)
        r.params = dict(body.params)
        r.enabled = body.enabled
        s.add(r)
        s.commit()
        s.refresh(r)
    ctx.runtime.alert_store.invalidate()
    return _rule_dto(r)


@router.post("/alert-rules", dependencies=[Depends(admin)], status_code=201)
def create_rule(body: RuleIn, ctx: AppContext = Depends(get_ctx)):
    return _save_rule(ctx, body, None)


@router.put("/alert-rules/{rid}", dependencies=[Depends(admin)])
def update_rule(rid: int, body: RuleIn, ctx: AppContext = Depends(get_ctx)):
    return _save_rule(ctx, body, rid)


@router.delete("/alert-rules/{rid}", dependencies=[Depends(admin)], status_code=204)
def delete_rule(rid: int, ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        r = s.get(AlertRule, rid)
        if r is None:
            raise HTTPException(404, "rule not found")
        s.delete(r)
        s.commit()
    ctx.runtime.alert_store.invalidate()
    return Response(status_code=204)


@router.get("/alerts", dependencies=[Depends(viewer)])
def history(limit: int = Query(100, ge=1, le=1000), status: str | None = None, ctx: AppContext = Depends(get_ctx)):
    q = select(AlertEvent)
    if status:
        q = q.where(AlertEvent.status == status)
    with Session(ctx.db) as s:
        return [_record_dto(a) for a in s.exec(q.order_by(col(AlertEvent.ts).desc(), col(AlertEvent.id).desc())
                                               .limit(limit)).all()]


@router.post("/alerts/{aid}/retry", dependencies=[Depends(operator)])
def retry(aid: int, ctx: AppContext = Depends(get_ctx)):
    if not ctx.runtime.dispatcher.retry(aid):
        raise HTTPException(404, "alert not found")
    with Session(ctx.db) as s:
        return _record_dto(s.get(AlertEvent, aid))
