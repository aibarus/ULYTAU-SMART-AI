"""Camera registry and ingest: one thread per camera, latest frame only, reconnect with backoff.

Platform API (what api/engine_adapter.py RealEngine calls):
    cm = CameraManager(on_update=cb(TrackUpdate), on_health=cb(cam_id, health_dict))
    cm.start() / cm.stop()         # start() loads the detector and starts the scheduler + worker pool
    cm.upsert(spec)                # CameraSpec (attrs id, source_type, url, ... + resolved_url()) or dict
    cm.remove(cam_id)
    cm.set_zones(cam_id, zones)    # zones drive the detection ROI and the motion-gate window
    cm.health(cam_id) -> dict      # {"state","fps","latency_ms","last_frame_ts","error"}
    cm.latest_frame(cam_id) -> np.ndarray | None
    cm.stats() -> {"workers":[{id,busy_pct,infer_ms}], "cpu_pct", "mem_mb", "cameras", ...}
    cm.last_update(cam_id) -> TrackUpdate | None

Lower-level:
    cm.add(camera_dict) / cm.update(camera_dict)   # contract camera object; update restarts ingest
                                                   # only if the source changed
    cm.latest(cam_id) -> Frame | None
    cm.latest_jpeg(cam_id, quality=80, max_width=None) -> bytes | None   (cached per frame)
    fit_width(img, width) / jpeg_bytes(img, quality)   # the cheap live-view downscale + encode
    cm.wait_frame(cam_id, after_seq, timeout) -> Frame | None           (for MJPEG streaming)
    cm.health(cam_id) -> {"state","fps","latency_ms","last_frame_ts","error"}
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Callable

import cv2

from engine.sources import Backoff, Source, SourceError, make_source, redact
from engine.types import Frame

log = logging.getLogger(__name__)

HealthCallback = Callable[[int, dict], None]

# Live view never sends more than this many pixels across (a 4K camera is shown at 1920 wide).
MAX_VIEW_WIDTH = 1920


def fit_width(img, width: int | None):
    """`img` downscaled to `width` px wide (aspect kept); never upscaled, returned as is when it already fits.

    Decoded frames keep the camera's native resolution; this is only for display. Cheap on purpose: exact 2x
    INTER_AREA halvings (OpenCV's fast integer path) while the image is at least twice too wide, then a single
    INTER_LINEAR step of less than 2x, where bilinear barely aliases. A plain INTER_AREA at a fractional factor
    (1920 -> 1280) costs about 5x more CPU for a difference nobody sees in a moving picture."""
    w = int(width or 0)
    if w <= 0 or img.shape[1] <= w:
        return img
    out = img
    while out.shape[1] >= 2 * w:
        out = cv2.resize(out, (out.shape[1] // 2, max(1, out.shape[0] // 2)), interpolation=cv2.INTER_AREA)
    if out.shape[1] != w:
        h = max(1, round(img.shape[0] * w / img.shape[1]))
        out = cv2.resize(out, (w, h), interpolation=cv2.INTER_LINEAR)
    return out


def _jpeg_params(quality: int) -> list[int]:
    # baseline, no Huffman optimisation (an extra pass for ~3 % smaller files), 4:2:0 chroma: libjpeg-turbo's
    # SIMD fast path
    p = [cv2.IMWRITE_JPEG_QUALITY, int(quality), cv2.IMWRITE_JPEG_OPTIMIZE, 0, cv2.IMWRITE_JPEG_PROGRESSIVE, 0]
    sf = getattr(cv2, "IMWRITE_JPEG_SAMPLING_FACTOR", None)
    sf420 = getattr(cv2, "IMWRITE_JPEG_SAMPLING_FACTOR_420", None)
    if sf is not None and sf420 is not None:
        p += [sf, sf420]
    return p


def jpeg_bytes(img, quality: int = 85) -> bytes | None:
    ok, buf = cv2.imencode(".jpg", img, _jpeg_params(quality))
    return buf.tobytes() if ok else None
_SOURCE_KEYS = ("source_type", "url", "username", "password", "preset", "channel", "options")


def _quiet_close(src) -> None:
    try:
        src.close()
    except Exception:
        pass


class _Camera:
    def __init__(self, mgr: "CameraManager", config: dict):
        self.mgr = mgr
        self.id = int(config["id"])
        self.config = dict(config)
        self.lock = threading.Condition()
        self.frame: Frame | None = None
        # JPEGs of the current frame by (quality, max_width): viewers at different tile sizes share
        # them; the dict is replaced when a new frame arrives, so it never outgrows one frame
        self._jpeg: tuple[int, dict[tuple[int, int], bytes]] | None = None
        # Frame seq is monotonic per camera across reconnects. Every new Source counts from 1 again,
        # and the scheduler / plate rationing / MJPEG streamers compare seq numbers, so a per-Source
        # seq would blank a camera after every reconnect. Per camera (not global) so seq gaps still
        # mean "frames of this camera that were skipped".
        self._seq = 0
        self.state = "disabled" if not config.get("enabled", True) else "connecting"
        self.error: str | None = None
        self.fps = 0.0
        self.last_frame_ts = 0.0
        self.latency_ms: float | None = None
        self.proc_latency_ms: float | None = None
        self.width = 0
        self.height = 0
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.source: Source | None = None
        self.reconnects = 0

    # ---------------------------------------------------------------- thread
    def start(self) -> None:
        if not self.config.get("enabled", True):
            self._set_state("disabled", None)
            return
        self.stop.clear()
        self.thread = threading.Thread(target=self._run, name=f"cam-{self.id}", daemon=True)
        self.thread.start()

    def halt(self, join: float = 3.0) -> None:
        """Stop the ingest thread without ever blocking the caller for more than ~`join` seconds.

        The thread closes its own source on exit. Closing a capture from another thread while it is
        inside read() can deadlock inside OpenCV/FFmpeg, so we only force a close (from a throwaway
        daemon thread) when the ingest thread is still stuck after a grace period, e.g. a hung network read."""
        self.stop.set()
        t = self.thread
        if t is None or t is threading.current_thread():
            self.thread = None
            return
        t.join(min(1.5, join))
        if t.is_alive():
            src = self.source
            if src is not None:
                threading.Thread(target=_quiet_close, args=(src,), daemon=True,
                                 name=f"close-cam-{self.id}").start()
            t.join(max(0.0, join - 1.5))
        self.thread = None

    def _run(self) -> None:
        backoff = Backoff(base=1.0, cap=30.0)
        stall_s = float(self.config.get("stall_s", 15.0))
        while not self.stop.is_set():
            self._set_state("connecting", self.error)
            try:
                self.source = make_source(self.config, self.id)
                self.source.open()
            except Exception as e:
                self._fail(f"{e}")
                if not backoff.wait(self.stop):
                    break
                continue
            got_first = False
            last_ok = time.time()
            try:
                while not self.stop.is_set():
                    f = self.source.read()
                    now = time.time()
                    if f is None:
                        if now - last_ok > stall_s:
                            raise SourceError(f"no frames for {stall_s:.0f}s")
                        continue
                    last_ok = now
                    if not got_first:
                        got_first = True
                        backoff.reset()
                    self._store(f)
            except Exception as e:
                if not self.stop.is_set():
                    self._fail(str(e))
            finally:
                try:
                    self.source.close()
                except Exception:
                    pass
            if self.stop.is_set():
                break
            self.reconnects += 1
            if not backoff.wait(self.stop):
                break
        if not self.config.get("enabled", True):
            self._set_state("disabled", None)

    def _store(self, f: Frame) -> None:
        self._seq += 1
        f.seq = self._seq
        with self.lock:
            self.frame = f
            self.height, self.width = f.image.shape[:2]
            self.last_frame_ts = f.ts
            self.fps = self.source.fps if self.source else 0.0
            self.latency_ms = self.source.latency_ms if self.source else None
            self.lock.notify_all()
        if self.state != "online":
            self._set_state("online", None)

    def _fail(self, err: str) -> None:
        err = redact(err) if "://" in err else err
        log.info("camera %s: %s", self.id, err)
        self._set_state("offline", err)

    def _set_state(self, state: str, error: str | None) -> None:
        changed = state != self.state
        self.state, self.error = state, error
        if changed and self.mgr._cams.get(self.id) is self:
            self.mgr._emit_health(self.id)

    # ---------------------------------------------------------------- views
    def health(self) -> dict:
        fps = self.fps
        if self.state == "online" and self.last_frame_ts and time.time() - self.last_frame_ts > 5:
            fps = 0.0
        lat = self.proc_latency_ms if self.proc_latency_ms is not None else self.latency_ms
        return {"state": self.state, "fps": round(fps, 1),
                "latency_ms": None if lat is None else int(round(lat)),
                "last_frame_ts": self.last_frame_ts, "error": self.error}


class CameraManager:
    def __init__(self, on_update: Callable | None = None, on_health: HealthCallback | None = None,
                 workers: int | None = None, cpu_budget_pct: float = 80.0, **engine_kw):
        self._cams: dict[int, _Camera] = {}
        self._lock = threading.RLock()
        self._health_cbs: list[HealthCallback] = [on_health] if on_health else []
        self._on_update = on_update
        self._zones: dict[int, list] = {}
        self._engine = None
        # one worker per 4 cores: on a 4-core CPU a single low-latency worker beats two half-speed ones
        self._workers = workers or int(os.environ.get("ENGINE_WORKERS", max(1, (os.cpu_count() or 4) // 4)))
        self._cpu_budget = cpu_budget_pct
        self._engine_kw = engine_kw

    # ---------------------------------------------------------------- platform API
    def start(self) -> None:
        """Start inference (detector + scheduler + worker pool). Ingest runs from add/upsert anyway."""
        if self._engine is not None:
            return
        from engine.workers import Engine  # local import: workers imports this module

        self._engine = Engine(self, zones_for=lambda cid: self._zones.get(int(cid), []),
                              on_update=self._on_update, workers=self._workers,
                              cpu_budget_pct=self._cpu_budget, **self._engine_kw)
        self._engine.start()

    @property
    def engine(self):
        return self._engine

    def upsert(self, spec) -> None:
        cfg = spec_to_config(spec)
        if int(cfg["id"]) in self._cams:
            self.update(cfg)
        else:
            self.add(cfg)
        self._sync_engine()

    def set_zones(self, cam_id: int, zones: list) -> None:
        self._zones[int(cam_id)] = list(zones or [])
        self._sync_engine()

    def zones(self, cam_id: int) -> list:
        return self._zones.get(int(cam_id), [])

    def last_update(self, cam_id: int):
        return self._engine.last_update(int(cam_id)) if self._engine else None

    def stats(self) -> dict:
        if self._engine is None:
            return {"workers": [], "cameras": {}, "cpu_pct": 0.0, "mem_mb": None}
        return self._engine.stats()

    def _sync_engine(self) -> None:
        if self._engine is not None:
            self._engine.sync_cameras()

    # ---------------------------------------------------------------- registry
    def add(self, config: dict) -> None:
        cid = int(config["id"])
        with self._lock:
            if cid in self._cams:
                self.update(config)
                return
            cam = _Camera(self, config)
            self._cams[cid] = cam
        cam.start()

    def update(self, config: dict) -> None:
        cid = int(config["id"])
        with self._lock:
            cam = self._cams.get(cid)
            if cam is None:
                self.add(config)
                return
            old = cam.config
            new = dict(old, **config)
            if config.get("password") == "***":
                new["password"] = old.get("password", "")
            restart = any(old.get(k) != new.get(k) for k in _SOURCE_KEYS) or \
                bool(old.get("enabled", True)) != bool(new.get("enabled", True)) or \
                (new.get("source_type") in ("snapshot", "file") and old.get("fps_cap") != new.get("fps_cap"))
            if not restart:
                cam.config = new
                return
            fresh = _Camera(self, new)
            fresh.state = cam.state
            self._cams[cid] = fresh
        cam.halt()  # outside the manager lock: a slow source must not freeze the whole registry
        fresh.start()

    def remove(self, cam_id: int) -> None:
        with self._lock:
            cam = self._cams.pop(int(cam_id), None)
        self._zones.pop(int(cam_id), None)
        if cam is not None:
            cam.halt()
        self._sync_engine()

    def sync(self, configs: list[dict]) -> None:
        """Make the running set match `configs` exactly."""
        want = {int(c["id"]): c for c in configs}
        for cid in list(self._cams):
            if cid not in want:
                self.remove(cid)
        for c in want.values():
            self.update(c) if int(c["id"]) in self._cams else self.add(c)

    def stop(self) -> None:
        if self._engine is not None:
            self._engine.stop()
            self._engine = None
        with self._lock:
            cams = list(self._cams.values())
            self._cams.clear()
        for c in cams:
            c.stop.set()
        for c in cams:
            c.halt()

    # ---------------------------------------------------------------- queries
    def camera_ids(self) -> list[int]:
        with self._lock:
            return list(self._cams)

    def config(self, cam_id: int) -> dict | None:
        cam = self._cams.get(int(cam_id))
        return dict(cam.config) if cam else None

    def latest(self, cam_id: int) -> Frame | None:
        """Latest Frame (image + ts + seq)."""
        cam = self._cams.get(int(cam_id))
        if cam is None:
            return None
        with cam.lock:
            return cam.frame

    def latest_frame(self, cam_id: int):
        """Latest raw BGR image (np.ndarray) or None."""
        f = self.latest(cam_id)
        return None if f is None else f.image

    def wait_frame(self, cam_id: int, after_seq: int = -1, timeout: float = 2.0) -> Frame | None:
        cam = self._cams.get(int(cam_id))
        if cam is None:
            return None
        with cam.lock:
            if cam.frame is None or cam.frame.seq <= after_seq:
                cam.lock.wait(timeout)
            f = cam.frame
        return f if f is not None and f.seq > after_seq else None

    def latest_jpeg(self, cam_id: int, quality: int = 80, max_width: int | None = None) -> bytes | None:
        cam = self._cams.get(int(cam_id))
        if cam is None:
            return None
        with cam.lock:
            f = cam.frame
            cached = cam._jpeg
        if f is None:
            return None
        mw = min(int(max_width or 0) or MAX_VIEW_WIDTH, MAX_VIEW_WIDTH)
        if f.image.shape[1] <= mw:
            mw = 0   # native size: every request that would not shrink the frame shares one encode
        if cached and cached[0] == f.seq and (int(quality), mw) in cached[1]:
            return cached[1][(int(quality), mw)]
        data = jpeg_bytes(fit_width(f.image, mw), int(quality))
        if data is None:
            return None
        with cam.lock:
            if cam._jpeg is None or cam._jpeg[0] != f.seq:
                cam._jpeg = (f.seq, {})
            if len(cam._jpeg[1]) < 8:
                cam._jpeg[1][(int(quality), mw)] = data
        return data

    def health(self, cam_id: int) -> dict | None:
        cam = self._cams.get(int(cam_id))
        return self._with_scene(int(cam_id), cam.health()) if cam else None

    def _with_scene(self, cam_id: int, h: dict) -> dict:
        """Flag a camera whose view has moved (PTZ turned): zones no longer match the picture."""
        pipe = getattr(self._engine, "_pipes", {}).get(cam_id) if self._engine is not None else None
        scene = getattr(pipe, "scene", None)
        h["view_moved"] = bool(scene is not None and scene.moved)
        if h["view_moved"] and h.get("state") == "online" and not h.get("error"):
            h["error"] = "camera view moved: zones do not match the picture"
        return h

    def all_health(self) -> dict[int, dict]:
        with self._lock:
            return {cid: self._with_scene(cid, c.health()) for cid, c in self._cams.items()}

    def frame_size(self, cam_id: int) -> tuple[int, int] | None:
        cam = self._cams.get(int(cam_id))
        return (cam.width, cam.height) if cam and cam.width else None

    def report_latency(self, cam_id: int, ms: float) -> None:
        """The scheduler reports capture→processed latency; health shows it instead of read latency."""
        cam = self._cams.get(int(cam_id))
        if cam is not None:
            cam.proc_latency_ms = ms if cam.proc_latency_ms is None else cam.proc_latency_ms * 0.8 + ms * 0.2

    # ---------------------------------------------------------------- callbacks
    def on_health_change(self, cb: HealthCallback) -> None:
        self._health_cbs.append(cb)

    def _emit_health(self, cam_id: int) -> None:
        cam = self._cams.get(cam_id)
        if cam is None:
            return
        h = cam.health()
        for cb in list(self._health_cbs):
            try:
                cb(cam_id, h)
            except Exception:
                log.exception("health callback failed")


def spec_to_config(spec) -> dict:
    """CameraSpec (platform dataclass) or contract dict → the config dict sources understand."""
    if isinstance(spec, dict):
        return dict(spec)
    g = lambda k, d=None: getattr(spec, k, d)  # noqa: E731
    url = spec.resolved_url() if hasattr(spec, "resolved_url") else g("url", "")
    cfg = {"id": int(g("id")), "name": g("name", ""), "source_type": g("source_type", "rtsp"), "url": url,
           "username": g("username", "") or "", "password": g("password", "") or "",
           "channel": g("channel", 1), "enabled": bool(g("enabled", True)), "fps_cap": g("fps_cap", 8),
           "infer_size": g("infer_size", 640), "modules": list(g("modules", []) or []),
           "preset": g("preset"), "options": dict(g("options", {}) or {})}
    return cfg
