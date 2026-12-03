"""Shared inference worker pool and the `Engine` facade the platform drives.

    engine = Engine(camera_manager, zones_for=lambda cam_id: [...Zone], on_update=fan_out,
                    workers=2, cpu_budget_pct=80)
    engine.start()
    engine.sync_cameras()          # after cameras/zones change (also picks up fps_cap / infer_size)
    engine.last_update(cam_id)     # latest TrackUpdate, e.g. for stream?overlay=1
    engine.stats()                 # {cpu_pct, mem_mb, workers:[{id,busy_pct,infer_ms}], cameras:{...}}
    engine.stop()

Workers are threads: OpenVINO / onnxruntime release the GIL while inferring, and every camera
shares one detector and one CLIP model.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Callable

from engine.camera_manager import CameraManager
from engine.detector import Detector
from engine.pipeline import CameraPipeline, PipelineOptions, roi_for
from engine.scheduler import Scheduler
from engine.types import Track, TrackUpdate, Zone

log = logging.getLogger(__name__)

UpdateCallback = Callable[[TrackUpdate], None]
ZonesFor = Callable[[int], list[Zone]]


class _Worker(threading.Thread):
    def __init__(self, idx: int, pool: "WorkerPool"):
        super().__init__(name=f"infer-{idx}", daemon=True)
        self.idx = idx
        self.pool = pool
        self.busy_s = 0.0
        self.infer_ms = 0.0
        self.window_start = time.time()
        self.stop_ev = threading.Event()

    def run(self) -> None:
        p = self.pool
        while not self.stop_ev.is_set():
            job = p.scheduler.acquire(timeout=0.5)
            if job is None:
                continue
            cam_id, frame = job
            t0 = time.perf_counter()
            try:
                p.process(cam_id, frame)
            except Exception:
                log.exception("worker %d failed on camera %d", self.idx, cam_id)
            finally:
                p.scheduler.release(cam_id)
            dt = time.perf_counter() - t0
            self.busy_s += dt
            self.infer_ms = dt * 1000 if self.infer_ms == 0 else self.infer_ms * 0.8 + dt * 200

    def busy_pct(self) -> float:
        now = time.time()
        span = max(1e-3, now - self.window_start)
        pct = min(100.0, self.busy_s / span * 100)
        if span > 10:  # rolling-ish window
            self.busy_s, self.window_start = 0.0, now
        return round(pct, 1)


class WorkerPool:
    """N threads pulling from a Scheduler and running `process(cam_id, frame)`."""

    def __init__(self, scheduler: Scheduler, process: Callable, n: int = 2):
        self.scheduler = scheduler
        self.process = process
        self.n = max(1, n)
        self.workers: list[_Worker] = []

    def start(self) -> None:
        for i in range(self.n):
            w = _Worker(i, self)
            w.start()
            self.workers.append(w)

    def stop(self) -> None:
        for w in self.workers:
            w.stop_ev.set()
        self.scheduler.close()
        for w in self.workers:
            w.join(3)
        self.workers.clear()

    def stats(self) -> list[dict]:
        return [{"id": w.idx, "busy_pct": w.busy_pct(), "infer_ms": round(w.infer_ms, 1)} for w in self.workers]


class Engine:
    def __init__(self, cameras: CameraManager, zones_for: ZonesFor, on_update: UpdateCallback | None = None,
                 workers: int = 2, cpu_budget_pct: float = 80.0, idle_fps: float = 1.0,
                 detector: Detector | None = None, motion_gate: bool = True,
                 roi: bool = True, attributes: bool = True):
        self.cameras = cameras
        self.zones_for = zones_for
        self._callbacks: list[UpdateCallback] = [on_update] if on_update else []
        self.n_workers = workers
        self._detector = detector
        self.roi = roi
        self.attributes = attributes
        self.scheduler = Scheduler(cameras.latest, idle_fps=idle_fps, cpu_budget_pct=cpu_budget_pct,
                                   motion_gate=motion_gate)
        self.pool = WorkerPool(self.scheduler, self._process, workers)
        self._pipes: dict[int, CameraPipeline] = {}
        self._last: dict[int, TrackUpdate] = {}
        self._lock = threading.Lock()
        self._started = False
        self.t_start = time.time()

    # ------------------------------------------------------------ lifecycle
    @property
    def detector(self) -> Detector:
        if self._detector is None:
            self._detector = Detector.shared(streams=self.n_workers)
        return self._detector

    def on_update(self, cb: UpdateCallback) -> None:
        self._callbacks.append(cb)

    def start(self) -> None:
        if self._started:
            return
        _ = self.detector  # load the model before the first frame arrives
        if os.environ.get("ENABLE_PLATES", "1") != "0":
            try:   # loads the plate models, or starts their background download; never blocks long
                from engine.plates import PlateReader

                PlateReader.shared()
            except Exception:
                log.exception("plate reader init failed; plates stay off")
        self.sync_cameras()
        self.pool.start()
        self._started = True

    def stop(self) -> None:
        self.pool.stop()
        self._started = False

    def set_cpu_budget(self, pct: float) -> None:
        self.scheduler.cpu_budget_pct = float(pct)

    def sync_cameras(self) -> None:
        """Mirror the camera manager: add/remove schedule entries, refresh fps cap, ROI, infer size."""
        ids = set(self.cameras.camera_ids())
        for cid in list(self._pipes):
            if cid not in ids:
                self.scheduler.remove_camera(cid)
                with self._lock:
                    self._pipes.pop(cid, None)
                    self._last.pop(cid, None)
        for cid in ids:
            cfg = self.cameras.config(cid) or {}
            if not cfg.get("enabled", True):
                self.scheduler.remove_camera(cid)
                continue
            size = self.cameras.frame_size(cid)
            roi = roi_for(self.zones_for(cid), size) if (self.roi and size) else None
            self.scheduler.set_camera(cid, fps_cap=float(cfg.get("fps_cap") or 8), roi=roi)
            with self._lock:
                pipe = self._pipes.get(cid)
                if pipe is None:
                    pipe = self._pipes[cid] = CameraPipeline(
                        cid, self.detector,
                        options=PipelineOptions(infer_size=int(cfg.get("infer_size") or 640), roi=self.roi,
                                                attributes=self.attributes,
                                                plates=os.environ.get("ENABLE_PLATES", "1") != "0"))
                else:
                    pipe.opts.infer_size = int(cfg.get("infer_size") or 640)

    # ------------------------------------------------------------ processing
    def _process(self, cam_id: int, frame) -> None:
        pipe = self._pipes.get(cam_id)
        if pipe is None:
            return
        zones = self.zones_for(cam_id)   # always: the boundary mask applies even when the ROI crop is off
        upd = pipe.process(frame, zones)
        self.scheduler.set_roi(cam_id, pipe.last_roi)  # the motion gate watches the same window
        self.scheduler.report_tracks(cam_id, any(_moving(t) for t in upd.tracks))
        self.cameras.report_latency(cam_id, (time.time() - frame.ts) * 1000)
        with self._lock:
            self._last[cam_id] = upd
        for cb in list(self._callbacks):
            try:
                cb(upd)
            except Exception:
                log.exception("update callback failed")

    # ------------------------------------------------------------ queries
    def last_update(self, cam_id: int) -> TrackUpdate | None:
        with self._lock:
            return self._last.get(cam_id)

    def pipeline(self, cam_id: int) -> CameraPipeline | None:
        return self._pipes.get(cam_id)

    def stats(self) -> dict:
        mem_mb = None
        try:
            import psutil

            mem_mb = round(psutil.Process(os.getpid()).memory_info().rss / 2**20)
        except Exception:
            pass
        s = self.scheduler.stats()
        return {"cpu_pct": s["cpu_pct"], "mem_mb": mem_mb, "budget_factor": s["factor"],
                "workers": self.pool.stats(), "cameras": s["cameras"],
                "detector": {"backend": self.detector.backend, "last_ms": round(self.detector.last_ms, 1)},
                "uptime_s": round(time.time() - self.t_start)}


def _moving(t: Track) -> bool:
    return t.stationary_since is None and t.speed_px_s > 5.0
