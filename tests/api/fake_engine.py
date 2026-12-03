"""Test double for the vision engine: generated street frames with cars that drive, park in zones
and leave, so the API and module tests run end to end with no models and no cameras.

Test-only. It is not part of the shipped app and cannot be selected at runtime; tests pass an
instance explicitly: create_app(..., engine=FakeEngine(fast=True)).
"""
from __future__ import annotations

import logging
import random
import threading
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

from engine.types import BodyType, Colour, Frame, Track, TrackUpdate, VehicleAttrs, VehicleClass, Zone

from api.engine_adapter import BaseAdapter, CameraSpec, JobRun, SourceTest, offline_health

log = logging.getLogger("fake_engine")

W, H = 960, 540
PAINT = {  # BGR body paint per colour name
    "white": (235, 235, 235), "black": (30, 30, 32), "grey": (120, 120, 120), "silver": (190, 190, 195),
    "red": (40, 40, 190), "blue": (160, 80, 30), "green": (60, 130, 50), "yellow": (40, 200, 230),
    "brown": (40, 70, 110), "beige": (150, 190, 210), "orange": (30, 130, 240),
}


def background(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.zeros((H, W, 3), np.uint8)
    # sky/buildings band, pavement, road
    img[:150] = (150, 140, 125)
    for i in range(6):
        x = int(rng.integers(0, W - 120))
        cv2.rectangle(img, (x, int(rng.integers(20, 90))), (x + int(rng.integers(80, 180)), 150),
                      tuple(int(v) for v in rng.integers(90, 170, 3)), -1)
    img[150:200] = (165, 170, 172)
    grad = np.linspace(85, 70, H - 200).astype(np.uint8)[:, None]
    img[200:] = np.repeat(np.repeat(grad, W, axis=1)[:, :, None], 3, axis=2)
    noise = rng.integers(-6, 7, (H - 200, W, 1)).astype(np.int16)
    img[200:] = np.clip(img[200:].astype(np.int16) + noise, 0, 255).astype(np.uint8)
    cv2.line(img, (0, 200), (W, 200), (0, 200, 240), 4)                  # kerb marking
    for x in range(0, W, 80):                                            # lane divider
        cv2.line(img, (x, 380), (x + 40, 380), (230, 230, 230), 3)
    return img


def anchor_of(z: Zone) -> tuple[float, float]:
    pts = np.array(z.polygon, dtype=np.float32)
    cx, cy = pts.mean(axis=0)
    return float(cx), float(cy)


@dataclass
class Car:
    track_id: int
    cls: VehicleClass
    body: BodyType
    colour: Colour
    x: float                      # anchor (bottom-centre)
    y: float
    vx: float
    vy: float = 0.0
    target: tuple[float, float] | None = None
    zone_id: int | None = None
    park_for: float = 0.0
    state: str = "drive"          # drive | approach | parked | leave
    first_ts: float = 0.0
    stationary_since: float | None = None
    speed: float = 0.0
    hist: list = field(default_factory=list)

    def size(self) -> tuple[float, float]:
        s = 0.55 + 0.75 * max(0.0, min(1.0, (self.y - 200) / (H - 200)))
        w = (210 if self.cls == VehicleClass.bus else 120) * s
        h = w * (0.55 if self.cls == VehicleClass.bus else 0.68)
        return w, h

    def bbox(self) -> tuple[float, float, float, float]:
        w, h = self.size()
        return (self.x - w / 2, self.y - h, self.x + w / 2, self.y)


class CameraSim:
    def __init__(self, spec: CameraSpec, fast: bool = False):
        self.spec = spec
        self.rng = random.Random(spec.id * 7919)
        self.bg = background(spec.id)
        self.zones: list[Zone] = []
        self.cars: list[Car] = []
        self.next_track = 1
        self.next_spawn = 0.0
        self.seq = 0
        self.fast = fast
        self.image = self.bg.copy()
        self.last_ts = 0.0
        self.fps = 0.0

    def _spawn(self, now: float) -> None:
        rng = self.rng
        targets = [z for z in self.zones if z.kind not in ("gate", "boundary") and len(z.polygon) >= 3]
        busy = {c.zone_id for c in self.cars}
        free = [z for z in targets if z.id not in busy]
        cls = VehicleClass.bus if rng.random() < 0.08 else VehicleClass.car
        body = rng.choice([BodyType.sedan, BodyType.sedan, BodyType.hatchback, BodyType.suv, BodyType.crossover,
                           BodyType.minivan]) if cls == VehicleClass.car else BodyType.unknown
        colour = rng.choice([Colour.white, Colour.white, Colour.black, Colour.grey, Colour.silver, Colour.blue,
                             Colour.red, Colour.beige])
        lane_y = rng.choice((330.0, 470.0))
        car = Car(self.next_track, cls, body,
                  colour, x=-80.0, y=lane_y, vx=rng.uniform(90, 150), first_ts=now)
        self.next_track += 1
        if free and rng.random() < 0.65:
            z = rng.choice(free)
            car.target = anchor_of(z)
            car.zone_id = z.id
            scale = 0.1 if self.fast else 1.0
            car.park_for = rng.choice((25, 45, 90, 200, 330, 420)) * scale
            car.state = "approach"
        self.cars.append(car)

    def step(self, now: float, dt: float) -> TrackUpdate:
        if now >= self.next_spawn and len(self.cars) < 6:
            self._spawn(now)
            self.next_spawn = now + self.rng.uniform(2, 5) * (0.3 if self.fast else 1.0)
        ended: list[Track] = []
        keep: list[Car] = []
        for c in self.cars:
            px, py = c.x, c.y
            if c.state == "approach" and c.target:
                tx, ty = c.target
                dx, dy = tx - c.x, ty - c.y
                d = (dx * dx + dy * dy) ** 0.5
                step = 120 * dt
                if d <= step:
                    c.x, c.y = tx, ty
                    c.state = "parked"
                    c.stationary_since = now
                    c.hist = [now + c.park_for]
                else:
                    c.x += dx / d * step
                    c.y += dy / d * step
            elif c.state == "parked":
                if now >= c.hist[0]:
                    c.state = "leave"
                    c.stationary_since = None
                    c.vx = 130.0
            elif c.state == "leave":
                c.x += c.vx * dt
                c.y += (470.0 - c.y) * min(1.0, dt)
            else:
                c.x += c.vx * dt
            c.speed = 0.0 if c.state == "parked" else ((c.x - px) ** 2 + (c.y - py) ** 2) ** 0.5 / max(dt, 1e-3)
            if c.x > W + 120:
                ended.append(self.track_of(c, now))
            else:
                keep.append(c)
        self.cars = keep
        self.seq += 1
        img = self.render(now)
        frame = Frame(self.spec.id, now, img, self.seq)
        return TrackUpdate(frame, [self.track_of(c, now) for c in self.cars], ended)

    def render(self, now: float) -> np.ndarray:
        img = self.bg.copy()
        for c in sorted(self.cars, key=lambda c: c.y):
            x1, y1, x2, y2 = (int(v) for v in c.bbox())
            col = PAINT.get(c.colour.value, (120, 120, 120))
            cv2.rectangle(img, (x1, y1 + (y2 - y1) // 4), (x2, y2 - 6), col, -1)
            cv2.rectangle(img, (x1 + (x2 - x1) // 6, y1), (x2 - (x2 - x1) // 6, y1 + (y2 - y1) // 3), col, -1)
            cv2.rectangle(img, (x1 + (x2 - x1) // 5, y1 + 4), (x2 - (x2 - x1) // 5, y1 + (y2 - y1) // 4),
                          (70, 60, 50), -1)
            for wx in (x1 + (x2 - x1) // 6, x2 - (x2 - x1) // 6):
                cv2.circle(img, (wx, y2 - 6), max(4, (x2 - x1) // 12), (20, 20, 20), -1)
            pw, ph = max(30, (x2 - x1) // 3), max(9, (y2 - y1) // 7)
            pxa, pya = (x1 + x2) // 2 - pw // 2, y2 - ph - 10
            cv2.rectangle(img, (pxa, pya), (pxa + pw, pya + ph), (245, 245, 245), -1)
            cv2.rectangle(img, (pxa, pya), (pxa + pw, pya + ph), (40, 40, 40), 1)
        cv2.putText(img, time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(now)), (W - 240, 24),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
        self.image = img
        return img

    def track_of(self, c: Car, now: float) -> Track:
        return Track(camera_id=self.spec.id, track_id=c.track_id, bbox=c.bbox(), cls=c.cls, conf=0.9,
                     first_ts=c.first_ts, last_ts=now, speed_px_s=c.speed, stationary_since=c.stationary_since,
                     attrs=VehicleAttrs(c.cls, c.body, c.colour))


class FakeEngine(BaseAdapter):
    kind = "fake"

    def __init__(self, fast: bool = False, max_fps: float = 5.0):
        super().__init__()
        self.fast = fast
        self.max_fps = max_fps
        self.sims: dict[int, CameraSim] = {}
        self.zones: dict[int, list[Zone]] = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._infer_ms = 0.0
        self._busy = 0.0

    def start(self) -> None:
        if self._thread:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="fake-engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None

    def upsert_camera(self, spec: CameraSpec) -> None:
        with self._lock:
            sim = self.sims.get(spec.id)
            if sim is None:
                sim = CameraSim(spec, self.fast)
                sim.zones = self.zones.get(spec.id, [])
                self.sims[spec.id] = sim
            else:
                sim.spec = spec
        self._emit_health(spec.id, self.health(spec.id))

    def remove_camera(self, camera_id: int) -> None:
        with self._lock:
            self.sims.pop(camera_id, None)
            self.zones.pop(camera_id, None)
        self.forget_jpeg(camera_id)

    def set_zones(self, camera_id: int, zones: list[Zone]) -> None:
        with self._lock:
            self.zones[camera_id] = list(zones)
            if camera_id in self.sims:
                self.sims[camera_id].zones = list(zones)

    def health(self, camera_id: int) -> dict:
        sim = self.sims.get(camera_id)
        if sim is None:
            return offline_health("offline", "unknown camera")
        if not sim.spec.enabled:
            return offline_health("disabled")
        if "offline" in sim.spec.url:
            return offline_health("offline", "connection refused (simulated)")
        if not sim.last_ts:
            return offline_health("connecting")
        return {"state": "online", "fps": round(sim.fps, 1), "latency_ms": 60 + sim.spec.id * 7,
                "last_frame_ts": sim.last_ts, "error": None}

    def latest_frame(self, camera_id: int) -> np.ndarray | None:
        sim = self.sims.get(camera_id)
        if sim is None or not sim.spec.enabled or "offline" in sim.spec.url:
            return None
        return sim.image

    def stats(self) -> dict:
        return {"workers": [{"id": 0, "busy_pct": round(self._busy, 1), "infer_ms": round(self._infer_ms, 1)}]}

    def _run(self) -> None:
        last: dict[int, float] = {}
        prev_state: dict[int, str] = {}
        while not self._stop.is_set():
            t_loop = time.time()
            with self._lock:
                sims = list(self.sims.values())
            work = 0.0
            for sim in sims:
                state = self.health(sim.spec.id)["state"]
                if state in ("disabled", "offline"):
                    if prev_state.get(sim.spec.id) != state:
                        prev_state[sim.spec.id] = state
                        self._emit_health(sim.spec.id, self.health(sim.spec.id))
                    last.pop(sim.spec.id, None)
                    continue
                fps = max(0.5, min(float(sim.spec.fps_cap or 5), self.max_fps))
                now = time.time()
                lt = last.get(sim.spec.id)
                if lt is not None and now - lt < 1.0 / fps:
                    continue
                dt = 1.0 / fps if lt is None else now - lt
                last[sim.spec.id] = now
                t0 = time.perf_counter()
                with self._lock:
                    upd = sim.step(now, dt)
                work += time.perf_counter() - t0
                if sim.last_ts:
                    sim.fps = 0.8 * sim.fps + 0.2 * (1.0 / max(dt, 1e-3))
                else:
                    sim.fps = fps
                sim.last_ts = now
                if prev_state.get(sim.spec.id) != "online":
                    prev_state[sim.spec.id] = "online"
                    self._emit_health(sim.spec.id, self.health(sim.spec.id))
                self._emit_update(upd)
            elapsed = time.time() - t_loop
            self._infer_ms = 0.9 * self._infer_ms + 0.1 * (work * 1000 / max(1, len(sims)))
            self._busy = 0.9 * self._busy + 0.1 * min(100.0, work / 0.05 * 100)
            self._stop.wait(max(0.01, 0.05 - elapsed))

    # ---- helpers that do not need a real source ------------------------------------
    def test_source(self, spec: CameraSpec, timeout: float = 6.0) -> SourceTest:
        if any(w in spec.url for w in ("fail", "offline")) or not spec.url.strip():
            return SourceTest(False, error="could not open the stream (simulated failure)")
        if spec.source_type == "file" and not spec.url.startswith(("rtsp", "http")):
            real = super().test_source(spec, timeout)
            if real.ok:
                return real
        sim = CameraSim(CameraSpec(id=99, name="", source_type="rtsp", url=""))
        return SourceTest(True, sim.render(time.time()))

    def discover(self, timeout: float = 3.0) -> list[dict]:
        found = super().discover(min(timeout, 1.5))
        return found or [{"ip": "192.168.1.64", "xaddr": "http://192.168.1.64/onvif/device_service",
                          "manufacturer": "Simulated", "model": "fake-cam"}]

    def run_test(self, job: JobRun) -> dict:
        """Reads the clip, parks one synthetic car in each zone, writes annotated.mp4."""
        from api.video import Mp4Writer

        cap = cv2.VideoCapture(str(job.video_path))
        if not cap.isOpened():
            raise RuntimeError("cannot open the uploaded video")
        vfps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        duration = total / vfps if total else 0.0
        step = max(1, int(round(vfps / job.max_fps)))
        out_fps = vfps  # like the real runner: every source frame is written, overlays held between processed frames
        writer = None
        last_tracks: list = []
        last_extra = None
        rng = random.Random(42)
        targets = [z for z in job.zones if z.kind not in ("gate", "boundary") and len(z.polygon) >= 3]
        plan = []
        for i, z in enumerate(targets):
            a = 0.08 + 0.04 * i
            plan.append((z, a, 0.8, rng.choice(list(PAINT))))
        idx = processed = 0
        started = time.time()
        while not job.should_stop():
            ok, img = cap.read()
            if not ok:
                break
            if idx % step:
                idx += 1
                if writer is not None:
                    writer.write(self.draw_overlay(img, job.zones, last_tracks, job.t0 + (idx / vfps) * job.speedup, last_extra))
                continue
            video_t = idx / vfps
            idx += 1
            scale = 1.0  # zones were drawn on the native first frame
            ts = job.t0 + video_t * job.speedup
            frac = video_t / duration if duration else 0.0
            tracks = []
            for n, (z, a, b, colour) in enumerate(plan):
                if not a <= frac <= b:
                    continue
                cx, cy = anchor_of(z)
                cx, cy = cx * scale, cy * scale
                bw = max(40.0, 0.12 * img.shape[1])
                bh = bw * 0.68
                since = job.t0 + a * duration * job.speedup
                tracks.append(Track(camera_id=0, track_id=n + 1, bbox=(cx - bw / 2, cy - bh, cx + bw / 2, cy),
                                    cls=VehicleClass.car, conf=0.9, first_ts=since, last_ts=ts, speed_px_s=0.0,
                                    stationary_since=since,
                                    attrs=VehicleAttrs(VehicleClass.car, BodyType.sedan, Colour(colour))))
            upd = TrackUpdate(Frame(0, ts, img, processed), tracks, [])
            job.on_update(upd)
            extra = job.overlay_extra(upd) if job.overlay_extra else None
            last_tracks, last_extra = tracks, extra
            frame = self.draw_overlay(img, job.zones, tracks, ts, extra)
            if writer is None:
                writer = Mp4Writer(job.out_dir / "annotated.mp4", out_fps, frame.shape[1], frame.shape[0])
            writer.write(frame)
            processed += 1
            if processed % 5 == 0:
                job.on_progress(min(0.99, frac), processed / max(1e-3, time.time() - started))
        cap.release()
        if writer:
            writer.close()
        fps = processed / max(1e-3, time.time() - started)
        job.on_progress(1.0, fps)
        return {"frames": processed, "fps": fps, "annotated": str(job.out_dir / "annotated.mp4"),
                "duration_s": duration}
