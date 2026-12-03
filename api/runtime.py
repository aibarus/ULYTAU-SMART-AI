"""Runtime wiring: engine adapter → modules → events/DB/WS/alerts.

One worker thread delivers TrackUpdates to the modules and ticks them at about 1 Hz, so a
module never sees two of its callbacks at once (its HTTP routes run in FastAPI's threadpool).
"""
from __future__ import annotations

import importlib
import logging
import queue
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from sqlmodel import Session, SQLModel, select

from engine.alerts import AlertDispatcher, Rule, ThresholdLatch, caption
from engine.types import Event, Frame, Track, TrackUpdate, VehicleAttrs, Zone

from . import dto
from .engine_adapter import BaseAdapter, CameraSpec, offline_health
from .locale import translator
from .overlay_labels import grace_of, parking_extra, yellow_extra
from .models import AlertChannel, AlertEvent, AlertRule, Camera, EventRow, SnapshotRow, ZoneRow
from .telegram_bot import TelegramService

log = logging.getLogger("runtime")

MODULE_NAMES = ("yellow_line", "parking")
TRACKS_MIN_INTERVAL = 0.25          # ≤ 4 Hz per camera
HEALTH_INTERVAL = 2.0


def discover_modules(names: tuple[str, ...] = MODULE_NAMES) -> dict[str, Callable]:
    """name -> create_module, for every module package that imports cleanly."""
    found: dict[str, Callable] = {}
    for name in names:
        try:
            pkg = importlib.import_module(f"modules.{name}")
            factory = getattr(pkg, "create_module", None)
            if factory is None:
                factory = importlib.import_module(f"modules.{name}.module").create_module
            found[name] = factory
        except Exception as e:  # noqa: BLE001 - a missing or broken module must not stop the platform
            log.warning("module %s not loaded: %s: %s", name, e.__class__.__name__, e)
    return found


def _val(v):
    return getattr(v, "value", v)


# ------------------------------------------------------------------ Services

class PlatformServices:
    """modules.base.Services for the live system, bound to one module name.

    Beyond the protocol it offers: db_engine, session(), broadcast(type, data), set_setting(key, value),
    cameras(), camera(id), data_dir, language().
    """

    def __init__(self, rt: "Runtime", module: str):
        self._rt = rt
        self.module = module

    # protocol
    def emit(self, event: Event) -> None:
        self._rt.handle_event(event)

    def snapshot(self, update: TrackUpdate | None, track: Track | None, zone: Zone | None, reason: str) -> int:
        return self._rt.save_snapshot(update, track, zone, reason, self.module)

    def snapshot_image(self, snapshot_id: int, kind: str = "frame") -> bytes | None:
        return self._rt.snapshot_image(snapshot_id, kind)

    def camera_ids(self, module: str | None = None) -> list[int]:
        name = module or self.module
        return sorted(cid for cid, c in self._rt.cameras.items() if name in c.modules)

    def setting(self, key: str, default=None):
        if key == "_db_engine":                       # modules create their own tables on it
            return self._rt.ctx.db
        s = self._rt.ctx.settings
        v = s.get(key, None)
        if v is None:
            v = s.get(f"{self.module}.{key}", None)
        return default if v is None else v

    def zones(self, camera_id: int) -> list[Zone]:
        return self._rt.zones_for(camera_id)

    def now(self) -> float:
        return time.time()

    # extras
    @property
    def db_engine(self):
        return self._rt.ctx.db

    @contextmanager
    def session(self) -> Iterator[Session]:
        with Session(self._rt.ctx.db, expire_on_commit=False) as s:
            yield s

    @property
    def data_dir(self) -> Path:
        return self._rt.ctx.data_dir

    def set_setting(self, key: str, value) -> None:
        self._rt.ctx.settings.set(key, value)

    def broadcast(self, type_: str, data) -> None:
        self._rt.ctx.hub.publish(type_, data)

    def cameras(self) -> list[dict]:
        return [{"id": c.id, "name": c.name, "modules": list(c.modules), "enabled": c.enabled}
                for c in self._rt.cameras.values()]

    def camera(self, camera_id: int) -> dict | None:
        c = self._rt.cameras.get(camera_id)
        return None if c is None else {"id": c.id, "name": c.name, "modules": list(c.modules), "enabled": c.enabled}

    def language(self) -> str:
        return self._rt.ctx.settings.get("language_default", "kk")


# ------------------------------------------------------------------ alert store

class AlertDbStore:
    """engine.alerts.AlertStore over the platform DB, with cached rules and channels."""

    def __init__(self, ctx):
        self.ctx = ctx
        self._rules: list[Rule] | None = None
        self._channels: dict[int, dict] | None = None
        self._lock = threading.Lock()

    def invalidate(self) -> None:
        with self._lock:
            self._rules = None
            self._channels = None

    def rules(self) -> list[Rule]:
        with self._lock:
            if self._rules is None:
                with Session(self.ctx.db) as s:
                    self._rules = [Rule(id=r.id, event_type=r.event_type, channel_ids=list(r.channel_ids or []),
                                        camera_ids=list(r.camera_ids) if r.camera_ids else None, module=r.module,
                                        params=dict(r.params or {}), enabled=r.enabled)
                                   for r in s.exec(select(AlertRule)).all()]
            return list(self._rules)

    def channel(self, channel_id: int) -> dict | None:
        with self._lock:
            if self._channels is None:
                with Session(self.ctx.db) as s:
                    self._channels = {c.id: {"type": c.type, "config": dict(c.config or {}), "name": c.name,
                                             "enabled": c.enabled} for c in s.exec(select(AlertChannel)).all()}
            ch = self._channels.get(channel_id)
            return dict(ch) if ch and ch.get("enabled", True) else None

    def create_record(self, *, ts, event_type, channel_id, message, payload) -> int:
        with Session(self.ctx.db) as s:
            rec = AlertEvent(ts=ts, event_type=event_type, channel_id=channel_id, status="pending",
                             message=message, payload=payload)
            s.add(rec)
            s.commit()
            s.refresh(rec)
            return rec.id

    def update_record(self, record_id, *, status, error, attempts) -> None:
        with Session(self.ctx.db) as s:
            rec = s.get(AlertEvent, record_id)
            if rec is None:
                return
            rec.status, rec.error, rec.attempts = status, error, attempts
            s.add(rec)
            s.commit()

    def get_record(self, record_id) -> dict | None:
        with Session(self.ctx.db) as s:
            rec = s.get(AlertEvent, record_id)
            if rec is None:
                return None
            return {"channel_id": rec.channel_id, "message": rec.message, "payload": rec.payload or {},
                    "attempts": rec.attempts}

    def image_for(self, payload: dict) -> bytes | None:
        ids = payload.get("snapshot_ids") or []
        if not ids:
            return None
        with Session(self.ctx.db) as s:
            snap = s.get(SnapshotRow, ids[-1])
        if snap is None or not snap.frame_path:
            return None
        p = self.ctx.data_dir / snap.frame_path
        return p.read_bytes() if p.exists() else None


# ------------------------------------------------------------------ Runtime

class Runtime:
    def __init__(self, ctx, adapter: BaseAdapter, factories: dict[str, Callable]):
        self.ctx = ctx
        self.adapter = adapter
        self.factories = factories
        self.modules: dict[str, object] = {}
        self.services: dict[str, PlatformServices] = {}
        self.cameras: dict[int, CameraSpec] = {}
        self._zones: dict[int, list[Zone]] = {}
        self._zindex: dict[int, dto.ZoneIndex] = {}
        self.live: dict[int, dict] = {}                 # camera_id -> {ts, tracks: [Track], dtos: [dict]}
        self.health: dict[int, dict] = {}
        self._prev_state: dict[int, str] = {}
        self._q: queue.Queue[TrackUpdate] = queue.Queue(maxsize=64)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_tracks: dict[int, float] = {}
        self._occupied: dict[int, set[int]] = {}
        self._latch = ThresholdLatch(gap=5.0)
        self._had_live: dict[str, bool] = {}
        self._errors: dict[str, float] = {}
        self.alert_store = AlertDbStore(ctx)
        self.dispatcher = AlertDispatcher(self.alert_store, self._caption)
        self.telegram = TelegramService(ctx, self)          # subscription bot (fees, fines)
        self.started_ts = time.time()
        self.updates_seen = 0
        self._last_retention = 0.0

    # ---------------------------------------------------------------- setup
    def load(self) -> None:
        with Session(self.ctx.db) as s:
            cams = s.exec(select(Camera)).all()
            rows = s.exec(select(ZoneRow).order_by(ZoneRow.camera_id, ZoneRow.position, ZoneRow.id)).all()
        self.cameras = {c.id: dto.camera_spec(c) for c in cams}
        by_cam: dict[int, list[Zone]] = {}
        for r in rows:
            by_cam.setdefault(r.camera_id, []).append(dto.zone_from_row(r))
        for cid in set(self.cameras) | set(by_cam):
            self._set_zone_cache(cid, by_cam.get(cid, []))

    def init_modules(self) -> None:
        for name, factory in self.factories.items():
            try:
                m = factory()
                svc = PlatformServices(self, name)
                SQLModel.metadata.create_all(self.ctx.db)       # tables the module declared on import
                m.start(svc)
                self.modules[name] = m
                self.services[name] = svc
                log.info("module %s started", name)
            except Exception:  # noqa: BLE001
                log.exception("module %s failed to start", name)

    def start(self) -> None:
        self.adapter.subscribe(self._on_update, self._on_health)
        for cid, spec in self.cameras.items():
            self.adapter.set_zones(cid, self._zones.get(cid, []))
            self.adapter.upsert_camera(spec)
        self.adapter.start()
        self.dispatcher.start()
        self.telegram.start()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="runtime", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None
        try:
            self.adapter.stop()
        finally:
            self.dispatcher.stop()
            self.telegram.stop()

    # ---------------------------------------------------------------- registry
    def _set_zone_cache(self, cid: int, zones: list[Zone]) -> None:
        self._zones[cid] = list(zones)
        self._zindex[cid] = dto.ZoneIndex(zones)

    def zones_for(self, camera_id: int) -> list[Zone]:
        return list(self._zones.get(camera_id, []))

    def camera_changed(self, cam: Camera) -> None:
        spec = dto.camera_spec(cam)
        self.cameras[cam.id] = spec
        self._zones.setdefault(cam.id, [])
        self.adapter.set_zones(cam.id, self._zones[cam.id])
        self.adapter.upsert_camera(spec)
        if not cam.enabled:
            self.live.pop(cam.id, None)
        if "parking" not in spec.modules:
            self._module_hook("camera_removed", cam.id)   # its open parking sessions can no longer end by themselves

    def camera_removed(self, camera_id: int) -> None:
        self.cameras.pop(camera_id, None)
        self._zones.pop(camera_id, None)
        self._zindex.pop(camera_id, None)
        self.live.pop(camera_id, None)
        self.health.pop(camera_id, None)
        self.adapter.remove_camera(camera_id)
        self._module_hook("camera_removed", camera_id)

    def zones_changed(self, camera_id: int, zones: list[Zone]) -> None:
        self._set_zone_cache(camera_id, zones)
        self.adapter.set_zones(camera_id, zones)
        valid = {z.id for z in zones if z.kind == "space"}
        self._occupied[camera_id] = self._occupied.get(camera_id, set()) & valid
        self._module_hook("zones_changed", camera_id, zones)

    def _module_hook(self, hook: str, *args) -> None:
        """Optional module callbacks (`zones_changed(camera_id, zones)`, `camera_removed(camera_id)`)."""
        for name, m in list(self.modules.items()):
            fn = getattr(m, hook, None)
            if callable(fn):
                self._guard(f"{name}.{hook}", fn, *args)

    def camera_health(self, camera_id: int) -> dict:
        spec = self.cameras.get(camera_id)
        if spec is not None and not spec.enabled:
            return offline_health("disabled")
        try:
            h = self.adapter.health(camera_id)
        except Exception:  # noqa: BLE001
            h = None
        return h or self.health.get(camera_id) or offline_health()

    def active_modules(self, camera_id: int | None = None) -> list[tuple[str, object]]:
        enabled = set(self.ctx.settings.get("modules_enabled", list(MODULE_NAMES)) or [])
        out = []
        for name, m in self.modules.items():
            if name not in enabled:
                continue
            if camera_id is not None:
                spec = self.cameras.get(camera_id)
                if spec is None or name not in spec.modules:
                    continue
            out.append((name, m))
        return out

    # ---------------------------------------------------------------- engine callbacks
    def _on_update(self, upd: TrackUpdate) -> None:
        try:
            self._q.put_nowait(upd)
        except queue.Full:
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(upd)
            except queue.Full:
                pass

    def _on_health(self, camera_id: int, health: dict) -> None:
        spec = self.cameras.get(camera_id)
        if spec is not None and not spec.enabled:
            health = offline_health("disabled")
        self.health[camera_id] = health
        self.ctx.hub.publish("camera_health", {"camera_id": camera_id, "health": health})
        state = health.get("state")
        prev = self._prev_state.get(camera_id)
        self._prev_state[camera_id] = state
        if prev == state or spec is None:
            return
        if state == "offline" and prev in ("online", "connecting", None) and prev is not None:
            self.handle_event(Event(type="camera_offline", camera_id=camera_id, ts=time.time(), module="core",
                                    data={"camera_name": spec.name, "error": health.get("error")}))
        elif state == "online" and prev == "offline":
            self.handle_event(Event(type="camera_online", camera_id=camera_id, ts=time.time(), module="core",
                                    data={"camera_name": spec.name}))

    # ---------------------------------------------------------------- worker
    def _run(self) -> None:
        next_tick = time.time() + 1.0
        next_health = time.time() + HEALTH_INTERVAL
        while not self._stop.is_set():
            try:
                upd = self._q.get(timeout=max(0.01, min(next_tick, next_health) - time.time()))
                self._process(upd)
            except queue.Empty:
                pass
            except Exception:  # noqa: BLE001
                log.exception("update processing failed")
            now = time.time()
            if now >= next_tick:
                next_tick = now + 1.0
                try:
                    self._tick(now)
                except Exception:  # noqa: BLE001
                    log.exception("tick failed")
            if now >= next_health:
                next_health = now + HEALTH_INTERVAL
                for cid in list(self.cameras):
                    h = self.camera_health(cid)
                    self.ctx.hub.publish("camera_health", {"camera_id": cid, "health": h})

    def _guard(self, label: str, fn, *args) -> None:
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 - rate-limited so a broken module does not flood the log
            now = time.time()
            if now - self._errors.get(label, 0) > 10:
                self._errors[label] = now
                log.exception("%s failed", label)

    def _process(self, upd: TrackUpdate) -> None:
        cid = upd.frame.camera_id
        if cid not in self.cameras:
            return
        self.updates_seen += 1
        for name, m in self.active_modules(cid):
            self._guard(f"{name}.on_update", m.on_update, upd)
        zi = self._zindex.get(cid)
        ts = upd.frame.ts
        dtos = [dto.track_dto(t, zi, ts) for t in upd.tracks]
        self.live[cid] = {"ts": ts, "tracks": list(upd.tracks), "dtos": dtos}
        if ts - self._last_tracks.get(cid, 0) >= TRACKS_MIN_INTERVAL:
            self._last_tracks[cid] = ts
            self.ctx.hub.publish("tracks", {"camera_id": cid, "ts": ts, "tracks": dtos})

    def _tick(self, now: float) -> None:
        for name, m in self.active_modules():
            self._guard(f"{name}.on_tick", m.on_tick, now)
        self.broadcast_live_state()
        if now - self._last_retention > 3600:
            self._last_retention = now
            days = self.ctx.settings.get("retention_days", 14)
            if days and days > 0:
                try:
                    n = self.prune(days)
                    if n:
                        log.info("retention: removed %d snapshots older than %s days", n, days)
                except Exception:  # noqa: BLE001
                    log.exception("retention prune failed")

    # ---------------------------------------------------------------- live state
    @staticmethod
    def _items(state, *keys) -> list:
        if isinstance(state, list):
            return state
        if not isinstance(state, dict):
            return []
        for k in ("items", *keys):
            v = state.get(k)
            if isinstance(v, list):
                return v
        return []

    def module_state(self, name: str, camera_id: int | None) -> dict:
        m = self.modules.get(name)
        if m is None:
            return {}
        try:
            st = m.live_state(camera_id)
            return st if isinstance(st, (dict, list)) else {}
        except Exception:  # noqa: BLE001
            now = time.time()
            if now - self._errors.get(f"{name}.live_state", 0) > 10:
                self._errors[f"{name}.live_state"] = now
                log.exception("%s.live_state failed", name)
            return {}

    def broadcast_live_state(self) -> None:
        hub = self.ctx.hub
        if hub.client_count == 0:
            return
        active = dict(self.active_modules())
        yl_done: set[str] = set()
        if "yellow_line" in active:
            for cid, spec in self.cameras.items():
                if "yellow_line" not in spec.modules or not spec.enabled:
                    continue
                items = self._items(self.module_state("yellow_line", cid), "timers")
                key = f"yl:{cid}"
                yl_done.add(key)
                if items or self._had_live.get(key):
                    hub.publish("yl_timers", {"camera_id": cid, "items": items})
                self._had_live[key] = bool(items)
        # a camera that was disabled / removed / lost the module (or the module went off): clients
        # still show its last timers, so say once that there are none
        for key in [k for k, v in self._had_live.items() if k.startswith("yl:") and v and k not in yl_done]:
            hub.publish("yl_timers", {"camera_id": int(key[3:]), "items": []})
            self._had_live[key] = False
        if "parking" in active:
            items = self._items(self.module_state("parking", None), "sessions")
            if items or self._had_live.get("pk"):
                hub.publish("pk_sessions", {"items": items})
            self._had_live["pk"] = bool(items)
        for name in active:
            if name not in ("yellow_line", "parking"):
                hub.publish(f"{name}_state", self.module_state(name, None))

    def overlay_extra(self, camera_id: int) -> dict:
        extra: dict = {}
        # parking first: a car in a yellow zone shows its timer even if it also stands in a space
        if "parking" in self.modules:
            extra.update(parking_extra(self.module_state("parking", camera_id), camera_id,
                                       grace_of(self.modules["parking"])))
        if "yellow_line" in self.modules:
            extra.update(yellow_extra(self.module_state("yellow_line", camera_id), camera_id))
        return extra

    def live_snapshot(self) -> dict:
        cams = []
        for cid in sorted(self.cameras):
            entry = self.live.get(cid)
            fresh = entry and time.time() - entry["ts"] < 5
            try:
                size = self.adapter.frame_size(cid)
            except Exception:  # noqa: BLE001
                size = None
            cams.append({"id": cid, "health": self.camera_health(cid), "tracks": entry["dtos"] if fresh else [],
                         "frame_size": list(size) if size else None})
        modules = {name: self.module_state(name, None) for name, _ in self.active_modules()}
        return {"cameras": cams, "modules": modules}

    # ---------------------------------------------------------------- events
    def _caption(self, ev: dict) -> str:
        lang = self.ctx.settings.get("language_default", "kk")
        spec = self.cameras.get(ev.get("camera_id"))
        zone_label = ""
        if ev.get("zone_id") is not None:
            for z in self._zones.get(ev.get("camera_id"), []):
                if z.id == ev["zone_id"]:
                    zone_label = z.label
                    data = ev.setdefault("data", {})
                    data.setdefault("zone_kind", z.kind)
                    break
        return caption(ev, translator(lang), spec.name if spec else "", zone_label)

    def handle_event(self, event: Event) -> dict:
        d = dto.event_dto(event)
        attrs = event.attrs
        row = EventRow(type=event.type, camera_id=event.camera_id, ts=event.ts, module=event.module,
                       zone_id=event.zone_id, track_id=event.track_id,
                       vehicle_cls=_val(attrs.cls) if attrs else None, body=_val(attrs.body) if attrs else None,
                       colour=_val(attrs.colour) if attrs else None, data=d["data"],
                       snapshot_ids=d["snapshot_ids"])
        with Session(self.ctx.db) as s:
            s.add(row)
            s.commit()
            s.refresh(row)
        d["id"] = row.id
        self.ctx.hub.publish("event", d)
        try:
            self.dispatcher.handle_event(dict(d))
        except Exception:  # noqa: BLE001
            log.exception("alert evaluation failed")
        self.telegram.on_event(d)                        # queues only; never blocks this path
        self._after_event(event, d)
        return d

    def _after_event(self, event: Event, d: dict) -> None:
        # lot occupancy
        if event.type in ("space_occupied", "space_freed") and event.zone_id is not None:
            occ = self._occupied.setdefault(event.camera_id, set())
            if event.type == "space_occupied":
                occ.add(event.zone_id)
            else:
                occ.discard(event.zone_id)
            self._check_lot_full(event)

    def lot_occupancy(self, camera_ids: list[int] | None) -> tuple[int, int]:
        cams = camera_ids or [cid for cid, s in self.cameras.items() if "parking" in s.modules]
        total = occupied = 0
        for cid in cams:
            spaces = {z.id for z in self._zones.get(cid, []) if z.kind == "space"}
            total += len(spaces)
            occupied += len(self._occupied.get(cid, set()) & spaces)
        return occupied, total

    def _check_lot_full(self, event: Event) -> None:
        for r in self.alert_store.rules():
            if r.event_type != "lot_almost_full" or not r.enabled:
                continue
            if r.camera_ids and event.camera_id not in r.camera_ids:
                continue
            occupied, total = self.lot_occupancy(r.camera_ids)
            if not total:
                continue
            pct = 100.0 * occupied / total
            th = float(r.params.get("threshold_pct") or 90)
            if self._latch.update((r.id,), pct, th):
                ev = {"type": "lot_almost_full", "camera_id": event.camera_id, "ts": event.ts, "module": "parking",
                      "zone_id": None, "track_id": None, "snapshot_ids": [],
                      "data": {"occupied": occupied, "total": total, "occupancy_pct": round(pct, 1)}}
                with Session(self.ctx.db) as s:
                    row = EventRow(type="lot_almost_full", camera_id=event.camera_id, ts=event.ts, module="parking",
                                   data=ev["data"], snapshot_ids=[])
                    s.add(row)
                    s.commit()
                    s.refresh(row)
                ev["id"] = row.id
                self.ctx.hub.publish("event", ev)
                self.dispatcher.handle_event(ev, only_rules=[r])

    # ---------------------------------------------------------------- snapshots
    def update_from_latest(self, camera_id: int) -> TrackUpdate | None:
        """A TrackUpdate built from the camera's newest frame (for manual snapshots)."""
        img = self.adapter.latest_frame(camera_id)
        if img is None:
            return None
        live = self.live.get(camera_id)
        tracks = list(live["tracks"]) if live else []
        return TrackUpdate(Frame(camera_id, time.time(), img.copy(), -1), tracks, [])

    def save_snapshot(self, update: TrackUpdate | None, track: Track | None, zone: Zone | None, reason: str,
                      module: str) -> int:
        """Write the images, then insert the row, so a listed snapshot always has its files.
        `update` may be None: the newest frame of the zone's (or track's) camera is used."""
        if update is None:
            cid = zone.camera_id if zone is not None else (track.camera_id if track is not None else None)
            update = self.update_from_latest(cid) if cid is not None else None
        if update is None:
            cid = zone.camera_id if zone is not None else (track.camera_id if track is not None else 0)
            ts = time.time()
            paths: dict = {}
        else:
            cid = update.frame.camera_id
            ts = update.frame.ts
            day = time.strftime("%Y-%m-%d", time.localtime(ts))
            out = self.ctx.data_dir / "snapshots" / day
            stem = f"{int(ts)}_{uuid.uuid4().hex[:10]}"
            try:
                paths = self.adapter.save_snapshot(update, track, zone, self.zones_for(cid), out, stem)
            except Exception:  # noqa: BLE001
                log.exception("snapshot on camera %s could not be written", cid)
                paths = {}
        rel = {k: str(Path(v).resolve().relative_to(self.ctx.data_dir.resolve())) for k, v in paths.items()}
        attrs: VehicleAttrs | None = track.attrs if track else None
        row = SnapshotRow(camera_id=cid, ts=ts, reason=reason, track_id=track.track_id if track else None,
                          vehicle_cls=_val(attrs.cls) if attrs else (_val(track.cls) if track else "car"),
                          body=_val(attrs.body) if attrs else "unknown",
                          colour=_val(attrs.colour) if attrs else "unknown",
                          zone_id=zone.id if zone else None, module=module, frame_path=rel.get("frame", ""),
                          car_path=rel.get("car", ""))
        with Session(self.ctx.db) as s:
            s.add(row)
            s.commit()
            s.refresh(row)
            return row.id

    def snapshot_image(self, snapshot_id: int, kind: str = "frame") -> bytes | None:
        if kind not in ("frame", "car"):
            return None
        with Session(self.ctx.db) as s:
            row = s.get(SnapshotRow, snapshot_id)
        if row is None:
            return None
        rel = {"frame": row.frame_path, "car": row.car_path}[kind]
        if not rel:
            return None
        p = self.ctx.data_dir / rel
        return p.read_bytes() if p.exists() else None

    def prune(self, older_than_days: float) -> int:
        cut = time.time() - older_than_days * 86400
        # photos that evidence a violation are never pruned (the violation stays in the history)
        keep: set[int] = set()
        for name, m in list(self.modules.items()):
            fn = getattr(m, "protected_snapshot_ids", None)
            if callable(fn):
                keep |= set(fn())
        with Session(self.ctx.db) as s:
            rows = [r for r in s.exec(select(SnapshotRow).where(SnapshotRow.ts < cut)).all() if r.id not in keep]
            for r in rows:
                for p in (r.frame_path, r.car_path, r.plate_path):
                    if p:
                        try:
                            (self.ctx.data_dir / p).unlink(missing_ok=True)
                        except OSError:
                            pass
                s.delete(r)
            s.commit()
        snap_root = self.ctx.data_dir / "snapshots"
        if snap_root.exists():
            for d in snap_root.iterdir():
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
        return len(rows)
