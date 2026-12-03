"""Testing mode: uploaded clips run through the engine and fresh module instances in isolation.

Each job lives in data/jobs/{id}/ with its own SQLite file, so module tables written during a
test never mix with the live system. The clock is scaled: ts = t0 + video_t * speedup.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import cv2
from sqlmodel import Session, SQLModel

from engine.types import Event, Frame, Track, TrackUpdate, Zone

from . import dto
from .db import make_engine
from .engine_adapter import JobRun
from .locale import t as tr
from .models import JobRow
from .overlay_labels import grace_of, parking_extra, yellow_extra

log = logging.getLogger("jobs")


def probe_video(path: Path) -> dict:
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise ValueError("the file is not a readable video")
        ok, frame = cap.read()
        if not ok or frame is None:
            raise ValueError("the video has no frames")
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        return {"frame": frame, "width": frame.shape[1], "height": frame.shape[0], "fps": fps,
                "duration_s": n / fps if fps else 0.0}
    finally:
        cap.release()


class _JobState:
    def __init__(self, job_id: str, zones: list[Zone], speedup: float, t0: float, out_dir: Path, db):
        self.job_id = job_id
        self.zones = zones
        self.speedup = speedup
        self.t0 = t0
        self.clock = t0
        self.out_dir = out_dir
        self.db = db
        self.events: list[dict] = []
        self.snap_seq = 0
        self.last_update: TrackUpdate | None = None
        self.lock = threading.Lock()


class JobServices:
    """Services for a module instance inside a test job."""

    def __init__(self, ctx, st: _JobState, module: str, adapter):
        self._ctx = ctx
        self._st = st
        self._adapter = adapter
        self.module = module
        # module clocks run `speedup` times faster than the video; physical tolerances (jitter,
        # re-identification windows) must be stretched by the same factor, legal limits must not
        self.clock_scale = st.speedup

    def emit(self, event: Event) -> None:
        d = dto.event_dto(event)
        d["video_t"] = round((event.ts - self._st.t0) / self._st.speedup, 3)
        with self._st.lock:
            d["id"] = len(self._st.events) + 1
            self._st.events.append(d)

    def snapshot(self, update: TrackUpdate | None, track: Track | None, zone: Zone | None, reason: str) -> int:
        with self._st.lock:
            self._st.snap_seq += 1
            sid = self._st.snap_seq
            update = update or self._st.last_update
        if update is None:
            return sid
        try:
            self._adapter.save_snapshot(update, track, zone, self._st.zones, self._st.out_dir / "snapshots", str(sid))
        except Exception:  # noqa: BLE001
            log.exception("job snapshot failed")
        return sid

    def snapshot_image(self, snapshot_id: int, kind: str = "frame") -> bytes | None:
        p = self._st.out_dir / "snapshots" / f"{snapshot_id}_{kind}.jpg"
        return p.read_bytes() if p.exists() else None

    def camera_ids(self, module: str | None = None) -> list[int]:
        return [0]

    def setting(self, key: str, default=None):
        if key == "_db_engine":
            return self._st.db
        v = self._ctx.settings.get(key, None)
        if v is None:
            v = self._ctx.settings.get(f"{self.module}.{key}", None)
        return default if v is None else v

    def zones(self, camera_id: int) -> list[Zone]:
        return list(self._st.zones)

    def now(self) -> float:
        return self._st.clock

    @property
    def db_engine(self):
        return self._st.db

    @contextmanager
    def session(self) -> Iterator[Session]:
        with Session(self._st.db, expire_on_commit=False) as s:
            yield s

    @property
    def data_dir(self) -> Path:
        return self._st.out_dir

    def set_setting(self, key: str, value) -> None:
        pass  # a test run never changes live settings

    def broadcast(self, type_: str, data) -> None:
        pass

    def cameras(self) -> list[dict]:
        return [{"id": 0, "name": "test", "modules": [], "enabled": True}]

    def camera(self, camera_id: int) -> dict | None:
        return {"id": camera_id, "name": "test", "modules": [], "enabled": True}

    def language(self) -> str:
        return self._ctx.settings.get("language_default", "kk")


class JobManager:
    def __init__(self, ctx, adapter, factories: dict):
        self.ctx = ctx
        self.adapter = adapter
        self.factories = factories
        self._run_lock = threading.Lock()          # one job at a time on a small CPU
        self._threads: dict[str, threading.Thread] = {}
        self._cancel: set[str] = set()

    def job_dir(self, job_id: str) -> Path:
        return self.ctx.data_dir / "jobs" / job_id

    def _update(self, job_id: str, **fields) -> None:
        with Session(self.ctx.db) as s:
            row = s.get(JobRow, job_id)
            if row is None:
                return
            for k, v in fields.items():
                setattr(row, k, v)
            s.add(row)
            s.commit()

    def _progress(self, job_id: str, progress: float, state: str) -> None:
        self.ctx.hub.publish("test_progress", {"job_id": job_id, "progress": round(progress, 4), "state": state})

    def start(self, job_id: str) -> None:
        self._update(job_id, state="processing", progress=0.0, error=None, events_count=0)
        self._progress(job_id, 0.0, "processing")
        th = threading.Thread(target=self._run, args=(job_id,), name=f"job-{job_id}", daemon=True)
        self._threads[job_id] = th
        th.start()

    def cancel(self, job_id: str) -> None:
        self._cancel.add(job_id)

    def wait(self, job_id: str, timeout: float = 60) -> None:
        th = self._threads.get(job_id)
        if th:
            th.join(timeout)

    def _run(self, job_id: str) -> None:
        with self._run_lock:
            try:
                self._execute(job_id)
            except Exception as e:  # noqa: BLE001
                log.exception("job %s failed", job_id)
                self._update(job_id, state="error", error=f"{e.__class__.__name__}: {e}")
                self._progress(job_id, 0.0, "error")
            finally:
                self._cancel.discard(job_id)

    def _execute(self, job_id: str) -> None:
        with Session(self.ctx.db) as s:
            job = s.get(JobRow, job_id)
        out = self.job_dir(job_id)
        videos = sorted(out.glob("input.*"))
        if not videos:
            raise RuntimeError("uploaded video is missing")
        zones = [Zone(id=int(z["id"]), camera_id=0, kind=z["kind"], label=z.get("label", ""),
                      polygon=[(float(p[0]), float(p[1])) for p in z.get("polygon", [])], params=z.get("params") or {})
                 for z in job.zones or []]
        speedup = max(1.0, min(60.0, float(job.speedup or 1)))
        db_path = out / "job.db"
        if db_path.exists():
            for p in out.glob("job.db*"):
                p.unlink()
        jdb = make_engine(db_path)
        SQLModel.metadata.create_all(jdb)
        t0 = float(int(job.created_ts))
        st = _JobState(job_id, zones, speedup, t0, out, jdb)
        mods: dict[str, object] = {}
        for name in job.modules or []:
            f = self.factories.get(name)
            if f is None:
                continue
            m = f()
            m.start(JobServices(self.ctx, st, name, self.adapter))
            mods[name] = m
        last_tick = [t0]
        last_report = [0.0]

        def on_update(upd: TrackUpdate) -> None:
            st.clock = upd.frame.ts
            st.last_update = upd
            for m in mods.values():
                m.on_update(upd)
            # advance module timers on the scaled clock: at least once per scaled second
            while upd.frame.ts - last_tick[0] >= 1.0:
                last_tick[0] = min(upd.frame.ts, last_tick[0] + max(1.0, (upd.frame.ts - last_tick[0]) / 4))
                for m in mods.values():
                    m.on_tick(last_tick[0])

        def on_progress(p: float, fps: float) -> None:
            now = time.time()
            if p < 1.0 and now - last_report[0] < 0.5:
                return
            last_report[0] = now
            self._update(job_id, progress=float(p), fps=round(float(fps), 1), events_count=len(st.events))
            self._progress(job_id, p, "processing")

        def overlay_extra(upd: TrackUpdate) -> dict:
            cid = upd.frame.camera_id
            extra: dict = {}
            for name, fn in (("parking", parking_extra), ("yellow_line", yellow_extra)):
                m = mods.get(name)
                if m is None:
                    continue
                try:
                    state = m.live_state(cid)
                except Exception:  # noqa: BLE001
                    continue
                extra.update(fn(state, cid, grace_of(m)) if name == "parking" else fn(state, cid))
            return extra

        result = self.adapter.run_test(JobRun(video_path=videos[0], out_dir=out, zones=zones, speedup=speedup,
                                              t0=t0, on_update=on_update, on_progress=on_progress,
                                              overlay_extra=overlay_extra,
                                              should_stop=lambda: job_id in self._cancel))
        # The clip has ended: every car is gone. Advance the scaled clock past the parking release window
        # and the yellow-line re-id window so sessions close with their amount and violations end.
        end_clock = st.clock
        last = st.last_update
        for dt in (1.0, 15.0, 35.0, 65.0):
            st.clock = end_clock + dt
            for m in mods.values():
                try:
                    if last is not None:
                        f = last.frame
                        m.on_update(TrackUpdate(Frame(f.camera_id, st.clock, f.image, f.seq + 1), [], []))
                    m.on_tick(st.clock)
                except Exception:  # noqa: BLE001
                    log.exception("final tick failed")
        jdb.dispose()
        events = sorted(st.events, key=lambda e: e["video_t"])
        (out / "events.json").write_text(json.dumps(events, ensure_ascii=False, default=str), encoding="utf-8")
        cancelled = job_id in self._cancel
        self._update(job_id, state="error" if cancelled else "done", progress=1.0 if not cancelled else 0.0,
                     fps=round(float(result.get("fps", 0)), 1), events_count=len(events),
                     error="cancelled" if cancelled else None)
        self._progress(job_id, 1.0, "error" if cancelled else "done")


def events_csv(events: list[dict], lang: str) -> str:
    from engine.alerts.captions import fmt_ts

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([tr(lang, "export.video_t"), tr(lang, "export.ts"), tr(lang, "export.type"), tr(lang, "export.module"),
                tr(lang, "export.zone"), tr(lang, "export.track"),
                tr(lang, "export.vehicle"), "data"])
    for e in events:
        veh = " · ".join(x for x in (tr(lang, f"enum.cls.{e['cls']}", e["cls"]) if e.get("cls") else "",
                                     tr(lang, f"enum.body.{e['body']}", e["body"]) if e.get("body") not in (None, "unknown") else "",
                                     tr(lang, f"enum.colour.{e['colour']}", e["colour"]) if e.get("colour") not in (None, "unknown") else "")
                         if x)
        w.writerow([f"{e.get('video_t', 0):.2f}", fmt_ts(e.get("ts", 0)),
                    tr(lang, f"enum.event.{e['type']}", e["type"]), tr(lang, f"module.{e.get('module')}", e.get("module", "")),
                    e.get("zone_id") if e.get("zone_id") is not None else "",
                    e.get("track_id") if e.get("track_id") is not None else "", veh,
                    json.dumps(e.get("data") or {}, ensure_ascii=False, default=str)])
    return "﻿" + buf.getvalue()
