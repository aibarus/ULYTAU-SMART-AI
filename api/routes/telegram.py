"""Telegram subscription bot: settings, status, subscribers and a test message."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from ..auth import admin, operator, viewer
from ..context import AppContext, get_ctx

router = APIRouter(prefix="/api/telegram", tags=["telegram"])


class TelegramIn(BaseModel):
    token: str | None = None            # "***" (masked) or omitted keeps the stored token, "" removes it
    password: str | None = None         # omitted / empty keeps the current password
    enabled: bool | None = None
    notify: dict[str, bool] | None = None
    drop_subscribers: bool = False      # with a new password: everybody has to subscribe again


@router.get("", dependencies=[Depends(viewer)])
def status(ctx: AppContext = Depends(get_ctx)):
    return ctx.runtime.telegram.status()


@router.put("", dependencies=[Depends(admin)])
async def update(body: TelegramIn, ctx: AppContext = Depends(get_ctx)):
    tg = ctx.runtime.telegram
    try:   # bcrypt and the poller restart stay off the event loop
        await run_in_threadpool(tg.update_config, token=body.token, password=body.password, enabled=body.enabled,
                                notify=body.notify, drop_subscribers=body.drop_subscribers)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    return tg.status()


@router.post("/test", dependencies=[Depends(admin)])
async def send_test(ctx: AppContext = Depends(get_ctx)):
    try:
        return await run_in_threadpool(ctx.runtime.telegram.send_test)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from None


@router.get("/subscribers", dependencies=[Depends(operator)])
def subscribers(ctx: AppContext = Depends(get_ctx)):
    return ctx.runtime.telegram.subscribers()


@router.delete("/subscribers/{sid}", dependencies=[Depends(admin)], status_code=204)
def remove_subscriber(sid: int, ctx: AppContext = Depends(get_ctx)):
    if not ctx.runtime.telegram.remove_subscriber(sid):
        raise HTTPException(404, "subscriber not found")
    return Response(status_code=204)
