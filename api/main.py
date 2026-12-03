"""FastAPI application factory."""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse

from . import auth
from .context import AppContext
from .db import create_all, make_engine
from .engine_adapter import BaseAdapter, make_adapter
from .jobs import JobManager
from .routes import alerts, cameras, history, system
from .routes import testing as testing_routes
from .routes import auth as auth_routes
from .routes import telegram as telegram_routes
from .routes import autozones as autozones_routes
from .runtime import Runtime, discover_modules

log = logging.getLogger("api")
ROOT = Path(__file__).resolve().parent.parent


def create_app(data_dir: str | Path = "data", testing: bool = False, *,
               engine: BaseAdapter | None = None,
               module_factories: dict[str, Callable] | None = None,
               console_dir: str | Path | None = None) -> FastAPI:
    """Build the app.

    data_dir   where app.db, snapshots/, jobs/ and secret.key live
    testing    fast password hashing, no static console
    engine     an adapter instance (tests pass their own); default: the real engine, or an
               UnavailableEngine with the reason when it cannot run (models missing, ...)
    module_factories  override module discovery (tests)
    """
    data_dir = Path(data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    auth.set_fast_hashing(testing)

    db = make_engine(data_dir / "app.db")
    factories = discover_modules() if module_factories is None else module_factories
    create_all(db)                                   # platform tables + module tables registered on import

    ctx = AppContext(data_dir, db, testing)
    root_logger = logging.getLogger()
    root_logger.addHandler(ctx.log)
    if root_logger.level > logging.INFO or root_logger.level == logging.NOTSET:
        root_logger.setLevel(logging.INFO)

    # the real engine, or an "unavailable" stand-in that reports why on every camera (never a simulation)
    adapter = engine if engine is not None else make_adapter()
    ctx.adapter = adapter
    rt = Runtime(ctx, adapter, factories)
    ctx.runtime = rt
    ctx.jobs = JobManager(ctx, adapter, factories)
    rt.load()
    rt.init_modules()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ctx.hub.bind(asyncio.get_running_loop())
        rt.start()
        log.info("platform started: engine=%s modules=%s cameras=%d", adapter.kind, sorted(rt.modules),
                 len(rt.cameras))
        try:
            yield
        finally:
            rt.stop()
            root_logger.removeHandler(ctx.log)

    app = FastAPI(title="CCTV platform", version="0.1.0", lifespan=lifespan)
    app.state.ctx = ctx

    for r in (auth_routes.router, cameras.router, history.router, testing_routes.router, alerts.router,
              system.router, telegram_routes.router, autozones_routes.router):
        app.include_router(r)

    for name, m in rt.modules.items():
        try:
            app.include_router(m.router(), prefix=f"/api/{name}", dependencies=[Depends(auth.module_guard)],
                               tags=[name])
        except Exception:  # noqa: BLE001
            log.exception("router of module %s could not be mounted", name)

    @app.get("/api/modules")
    def modules_info(_: auth.Principal = Depends(auth.viewer)):
        enabled = ctx.settings.get("modules_enabled", [])
        return [{"name": n, "loaded": n in rt.modules, "enabled": n in enabled} for n in ("yellow_line", "parking")]

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        p = auth.resolve(ctx, auth.extract_token(websocket))
        if p is None:
            await websocket.close(code=4401)
            return
        await websocket.accept()
        hello = [("camera_health", {"camera_id": cid, "health": rt.camera_health(cid)}) for cid in sorted(rt.cameras)]
        await ctx.hub.serve(websocket, hello)

    @app.exception_handler(HTTPException)
    async def http_error(_req: Request, exc: HTTPException):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    dist = Path(console_dir) if console_dir else ROOT / "console" / "dist"
    if not testing or console_dir:
        mount_console(app, dist)
    return app


def mount_console(app: FastAPI, dist: Path) -> None:
    """Serve the built console with an SPA fallback, if it has been built."""
    index = dist / "index.html"
    if not index.exists():
        log.info("console not built (%s missing); serving the API only", index)
        return
    root = dist.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith(("api/", "ws")):
            raise HTTPException(404, "not found")
        if path:
            f = (root / path).resolve()
            if f.is_file() and root in f.parents:
                headers = {"Cache-Control": "public, max-age=31536000, immutable"} if path.startswith("assets/") else {}
                return FileResponse(f, headers=headers)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


def app_from_env() -> FastAPI:
    """uvicorn entry point: `uvicorn api.main:app_from_env --factory`."""
    return create_app(os.environ.get("DATA_DIR", str(ROOT / "data")))
