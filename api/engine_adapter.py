"""The only place the API touches the vision engine.

`BaseAdapter` is the interface the platform needs, with working defaults (presets, ONVIF probe,
test-connect, snapshot files, overlay drawing); `RealEngine` binds it to the engine package.
When the engine cannot run (models missing, a broken install) `make_adapter` returns an
`UnavailableEngine` instead: the API and console stay up and every camera reports the reason.
There is no simulated engine in the product; tests bring their own adapter.
"""
from __future__ import annotations

import logging
import os
import re
import socket
import threading
import time
import uuid
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from engine.types import Track, TrackUpdate, Zone

from . import overlay

log = logging.getLogger("engine_adapter")
_ROOT = Path(__file__).resolve().parent.parent

UpdateCb = Callable[[TrackUpdate], None]
HealthCb = Callable[[int, dict], None]


@dataclass
class CameraSpec:
    id: int
    name: str
    source_type: str
    url: str
    username: str = ""
    password: str = ""
    channel: int = 1
    enabled: bool = True
    fps_cap: int = 8
    infer_size: int = 640
    modules: list[str] = field(default_factory=list)

    def resolved_url(self) -> str:
        """URL with credentials inserted for rtsp/http when they are not in it already."""
        u = self.url.strip()
        if self.username and re.match(r"^(rtsp|https?)://", u) and "@" not in u.split("/")[2]:
            scheme, rest = u.split("://", 1)
            from urllib.parse import quote
            u = f"{scheme}://{quote(self.username, safe='')}:{quote(self.password, safe='')}@{rest}"
        return u


@dataclass
class SourceTest:
    ok: bool
    frame: np.ndarray | None = None
    error: str | None = None


@dataclass
class JobRun:
    """Inputs of a testing-mode run. Timestamps handed to on_update are t0 + video_t * speedup."""
    video_path: Path
    out_dir: Path
    zones: list[Zone]
    speedup: float
    t0: float
    on_update: UpdateCb
    on_progress: Callable[[float, float], None]          # (progress 0..1, processing fps)
    overlay_extra: Callable[[TrackUpdate], dict] | None = None
    should_stop: Callable[[], bool] = lambda: False
    max_fps: float = 4.0


def offline_health(state: str = "connecting", error: str | None = None) -> dict:
    return {"state": state, "fps": 0.0, "latency_ms": 0, "last_frame_ts": 0, "error": error}


PRESETS = [
    {"key": "hikvision", "label": "Hikvision",
     "url_template": "rtsp://{username}:{password}@{ip}:{port}/Streaming/Channels/{channel}01",
     "fields": ["ip", "port", "username", "password", "channel"]},
    {"key": "dahua", "label": "Dahua",
     "url_template": "rtsp://{username}:{password}@{ip}:{port}/cam/realmonitor?channel={channel}&subtype=0",
     "fields": ["ip", "port", "username", "password", "channel"]},
    {"key": "uniview", "label": "Uniview",
     "url_template": "rtsp://{username}:{password}@{ip}:{port}/unicast/c{channel}/s0/live",
     "fields": ["ip", "port", "username", "password", "channel"]},
    {"key": "ezviz", "label": "Ezviz",
     "url_template": "rtsp://{username}:{password}@{ip}:{port}/h264/ch{channel}/main/av_stream",
     "fields": ["ip", "port", "username", "password", "channel"]},
]


class BaseAdapter:
    """Interface + defaults. Subclasses implement the camera runtime."""

    kind = "base"
    error: str | None = None          # why the vision engine is not running (None while it is fine)
    # (camera, variant, quality, width) entries, each pinning one frame; widths are snapped by the API
    JPEG_CACHE_MAX = 64

    def __init__(self) -> None:
        self._on_update: list[UpdateCb] = []
        self._on_health: list[HealthCb] = []
        # (camera, quality, max_width) -> (source frame, jpeg): one encode per frame and size, shared by all clients
        self._jpeg_cache: dict[tuple[int, int, int, int], tuple[weakref.ref, bytes]] = {}
        self._jpeg_lock = threading.Lock()
        self._sizes: dict[int, tuple[int, int]] = {}

    # ---- lifecycle / registry (subclasses) ------------------------------------
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def upsert_camera(self, spec: CameraSpec) -> None: ...
    def remove_camera(self, camera_id: int) -> None: ...
    def set_zones(self, camera_id: int, zones: list[Zone]) -> None: ...

    def health(self, camera_id: int) -> dict:
        return offline_health()

    def latest_frame(self, camera_id: int) -> np.ndarray | None:
        return None

    def frame_size(self, camera_id: int) -> tuple[int, int] | None:
        """Full-resolution (width, height) of the camera's frames; remembered while the camera is offline."""
        img = self.latest_frame(camera_id)
        if img is not None:
            self._sizes[camera_id] = (int(img.shape[1]), int(img.shape[0]))
        return self._sizes.get(camera_id)

    def encode_jpeg(self, camera_id: int, img: np.ndarray, quality: int = 80, max_width: int | None = None,
                    tag: int = 0, render: Callable[[np.ndarray], np.ndarray] | None = None) -> bytes | None:
        """JPEG of `img`, downscaled to `max_width`, cached per source frame so N viewers cost one encode.

        `render` (e.g. drawing the overlay at full resolution) runs on a cache miss only, before the downscale;
        `tag` keeps such variants of the same frame apart."""
        mw = int(max_width or 0)
        key = (camera_id, tag, int(quality), mw)
        with self._jpeg_lock:
            hit = self._jpeg_cache.get(key)
        if hit is not None and hit[0]() is img:
            return hit[1]
        out = render(img) if render is not None else img
        if mw and out.shape[1] > mw:
            s = mw / out.shape[1]
            out = cv2.resize(out, (mw, max(1, round(out.shape[0] * s))), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
        if not ok:
            return None
        data = buf.tobytes()
        with self._jpeg_lock:
            self._jpeg_cache.pop(key, None)
            # a weak reference: the cache must not keep old full-resolution frames alive
            self._jpeg_cache[key] = (weakref.ref(img), data)   # newest last: the dict doubles as an LRU
            while len(self._jpeg_cache) > self.JPEG_CACHE_MAX:
                self._jpeg_cache.pop(next(iter(self._jpeg_cache)))
        return data

    def forget_jpeg(self, camera_id: int) -> None:
        """Drop a removed camera's cached JPEGs (each entry pins a full-resolution frame)."""
        with self._jpeg_lock:
            for k in [k for k in self._jpeg_cache if k[0] == camera_id]:
                del self._jpeg_cache[k]

    def latest_jpeg(self, camera_id: int, quality: int = 80, max_width: int | None = None) -> bytes | None:
        img = self.latest_frame(camera_id)
        return None if img is None else self.encode_jpeg(camera_id, img, quality, max_width)

    def stats(self) -> dict:
        return {"workers": []}

    def subscribe(self, on_update: UpdateCb | None = None, on_health: HealthCb | None = None) -> None:
        if on_update:
            self._on_update.append(on_update)
        if on_health:
            self._on_health.append(on_health)

    def _emit_update(self, upd: TrackUpdate) -> None:
        for cb in self._on_update:
            try:
                cb(upd)
            except Exception:  # noqa: BLE001
                log.exception("update callback failed")

    def _emit_health(self, camera_id: int, health: dict) -> None:
        for cb in self._on_health:
            try:
                cb(camera_id, health)
            except Exception:  # noqa: BLE001
                log.exception("health callback failed")

    # ---- helpers with defaults --------------------------------------------------
    def presets(self) -> list[dict]:
        return [dict(p) for p in PRESETS]

    def draw_overlay(self, image: np.ndarray, zones: list[Zone], tracks: list[Track], now: float,
                     extra: dict | None = None) -> np.ndarray:
        return overlay.draw_overlay(image, zones, tracks, now, extra)

    def test_source(self, spec: CameraSpec, timeout: float = 6.0) -> SourceTest:
        url = spec.resolved_url()
        try:
            if spec.source_type == "snapshot":
                import requests
                auth = (spec.username, spec.password) if spec.username else None
                r = requests.get(spec.url, auth=auth, timeout=timeout)
                if r.status_code != 200:
                    return SourceTest(False, error=f"HTTP {r.status_code}")
                img = cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)
                return SourceTest(img is not None, img, None if img is not None else "not a JPEG/PNG image")
            src: int | str = url
            if spec.source_type == "usb":
                src = int(url) if url.strip().isdigit() else url
            elif spec.source_type == "file" and not Path(url).exists():
                return SourceTest(False, error=f"file not found: {url}")
            ms = int(timeout * 1000)
            if isinstance(src, int):
                cap = cv2.VideoCapture(src)
            else:
                cap = cv2.VideoCapture(src, cv2.CAP_FFMPEG,
                                       [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, ms, cv2.CAP_PROP_READ_TIMEOUT_MSEC, ms])
            try:
                if not cap.isOpened():
                    return SourceTest(False, error="could not open the stream (check URL, port and credentials)")
                ok, frame = cap.read()
                if not ok or frame is None:
                    return SourceTest(False, error="connected but no frame arrived")
                return SourceTest(True, frame)
            finally:
                cap.release()
        except Exception as e:  # noqa: BLE001
            return SourceTest(False, error=f"{e.__class__.__name__}: {e}")

    def discover(self, timeout: float = 3.0) -> list[dict]:
        return onvif_probe(timeout)

    def save_snapshot(self, update: TrackUpdate, track: Track | None, zone: Zone | None, zones: list[Zone],
                      out_dir: Path, stem: str) -> dict[str, str]:
        """Writes {stem}_frame.jpg (+ _car when possible). Returns absolute paths by kind."""
        out_dir.mkdir(parents=True, exist_ok=True)
        img = update.frame.image
        paths: dict[str, str] = {}
        frame = overlay.draw_overlay(img, zones, [track] if track else [], update.frame.ts)
        if zone is not None and len(zone.polygon) >= 3:
            pts = np.array([[int(x), int(y)] for x, y in zone.polygon], np.int32)
            cv2.polylines(frame, [pts], True, (0, 230, 255), 3, cv2.LINE_AA)
        p = out_dir / f"{stem}_frame.jpg"
        cv2.imwrite(str(p), frame, [cv2.IMWRITE_JPEG_QUALITY, 82])
        paths["frame"] = str(p)
        if track is not None:
            h, w = img.shape[:2]
            x1, y1, x2, y2 = track.bbox
            px, py = (x2 - x1) * 0.08, (y2 - y1) * 0.08
            a, b = max(0, int(x1 - px)), max(0, int(y1 - py))
            c, d = min(w, int(x2 + px)), min(h, int(y2 + py))
            if c - a > 4 and d - b > 4:
                p = out_dir / f"{stem}_car.jpg"
                cv2.imwrite(str(p), img[b:d, a:c], [cv2.IMWRITE_JPEG_QUALITY, 88])
                paths["car"] = str(p)
        return paths

    def run_test(self, job: JobRun) -> dict:
        raise NotImplementedError


# ------------------------------------------------------------------ ONVIF WS-Discovery

_PROBE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
    'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
    'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
    '<e:Header><w:MessageID>uuid:{mid}</w:MessageID>'
    '<w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>'
    '<w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>'
    '</e:Header><e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body></e:Envelope>'
)


def onvif_probe(timeout: float = 3.0) -> list[dict]:
    from urllib.parse import unquote, urlparse

    found: dict[str, dict] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.settimeout(0.3)
        sock.sendto(_PROBE.format(mid=uuid.uuid4()).encode(), ("239.255.255.250", 3702))
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, (ip, _port) = sock.recvfrom(65535)
            except socket.timeout:
                continue
            text = data.decode("utf-8", "replace")
            xm = re.search(r"<[^>]*XAddrs>([^<]+)<", text)
            xaddr = xm.group(1).split()[0] if xm else f"http://{ip}/onvif/device_service"
            host = urlparse(xaddr).hostname or ip
            sm = re.search(r"<[^>]*Scopes[^>]*>([^<]+)<", text)
            scopes = sm.group(1).split() if sm else []
            info = {"ip": host, "xaddr": xaddr}
            for s in scopes:
                if "/hardware/" in s:
                    info["model"] = unquote(s.rsplit("/", 1)[-1])
                elif "/name/" in s or "/mfr/" in s or "/manufacturer/" in s:
                    info.setdefault("manufacturer", unquote(s.rsplit("/", 1)[-1]))
            found[host] = info
    except OSError as e:
        log.info("ONVIF probe failed: %s", e)
    finally:
        sock.close()
    return list(found.values())


# ------------------------------------------------------------------ real engine binding

class RealEngine(BaseAdapter):
    """Binds the adapter to the engine package (engine-vision worker).

    Expected engine API, in one place so integration stays a one-file change:
      engine.camera_manager.CameraManager(on_update=cb(TrackUpdate), on_health=cb(camera_id, dict))
          .start() .stop() .upsert(spec) .remove(camera_id) .set_zones(camera_id, zones)
          .health(camera_id) -> dict   .latest_frame(camera_id) -> ndarray|None   .stats() -> {workers:[...]}
      engine.drawing.draw_overlay(image, zones, tracks, now, extra=None) -> ndarray      (optional)
      engine.snapshots.save(update, track, zone, zones, out_dir, stem) -> {kind: path}  (optional)
      engine.sources.onvif.discover(timeout) -> [{ip, xaddr, manufacturer?, model?}]   (optional)
      engine.sources.open_source(spec).read_one(timeout) -> ndarray|None                 (optional)
      engine.testing.runner.run(video_path, out_dir, zones, speedup, t0, on_update, on_progress,
                                 overlay_extra, should_stop, max_fps) -> {"frames", "fps", "annotated"}
    """

    kind = "real"

    def __init__(self) -> None:
        super().__init__()
        missing = missing_models()
        if missing:
            raise EngineUnavailable(missing)
        from engine.camera_manager import CameraManager

        self.cm = CameraManager(on_update=self._emit_update, on_health=self._engine_health)
        self._ids: set[int] = set()          # cameras known while failed (the manager is stopped then)

    def _engine_health(self, camera_id: int, health: dict) -> None:
        if self.error is None:               # after a failed start late reports from ingest must not win
            self._emit_health(camera_id, health)

    def start(self) -> None:
        try:
            self.cm.start()
        except Exception as e:  # noqa: BLE001 - e.g. the detector model is unreadable
            self._fail(e)

    def _fail(self, e: BaseException) -> None:
        """Detector could not start: stop the camera threads and report the reason on every camera."""
        self.error = describe_failure(e)
        self.kind = "unavailable"
        log.error("vision engine unavailable: %s (the console stays up; cameras show this error)", self.error,
                  exc_info=e)
        ids = self.cm.camera_ids()
        try:
            self.cm.stop()
        except Exception:  # noqa: BLE001
            log.exception("stopping the camera manager after the failed start")
        self._ids = set(ids)
        for cid in ids:
            self._emit_health(cid, self.health(cid))

    def stop(self) -> None:
        if self.error is None:
            self.cm.stop()

    def upsert_camera(self, spec: CameraSpec) -> None:
        if self.error is not None:
            self._ids.add(spec.id)
            self._emit_health(spec.id, self.health(spec.id))
            return
        self.cm.upsert(spec)

    def remove_camera(self, camera_id: int) -> None:
        self._ids.discard(camera_id)
        if self.error is None:
            self.cm.remove(camera_id)
        self.forget_jpeg(camera_id)
        self._sizes.pop(camera_id, None)

    def set_zones(self, camera_id: int, zones: list[Zone]) -> None:
        if self.error is None:
            self.cm.set_zones(camera_id, zones)

    def health(self, camera_id: int) -> dict:
        if self.error is not None:
            return offline_health("error", self.error)
        return self.cm.health(camera_id) or offline_health()

    def latest_frame(self, camera_id: int) -> np.ndarray | None:
        if self.error is not None:
            return None
        return self.cm.latest_frame(camera_id)

    def frame_size(self, camera_id: int) -> tuple[int, int] | None:
        fn = getattr(self.cm, "frame_size", None) if self.error is None else None
        size = fn(camera_id) if fn else None
        return tuple(size) if size else super().frame_size(camera_id)

    def latest_jpeg(self, camera_id: int, quality: int = 80, max_width: int | None = None) -> bytes | None:
        if self.error is not None:
            return None
        # the engine caches one encode per frame (by sequence number); fall back to ours if it has none
        fn = getattr(self.cm, "latest_jpeg", None)
        if fn is not None:
            return fn(camera_id, quality, max_width)
        return super().latest_jpeg(camera_id, quality, max_width)

    def stats(self) -> dict:
        if self.error is not None:
            return {"workers": [], "error": self.error}
        try:
            return self.cm.stats()
        except AttributeError:
            return {"workers": []}

    def test_source(self, spec: CameraSpec, timeout: float = 6.0) -> SourceTest:
        if self.error is not None:
            return SourceTest(False, error=unavailable_message(self.error))
        return super().test_source(spec, timeout)

    def draw_overlay(self, image, zones, tracks, now, extra=None):
        try:
            from engine import drawing
            return drawing.draw_overlay(image, zones, tracks, now, extra)
        except (ImportError, AttributeError):
            return super().draw_overlay(image, zones, tracks, now, extra)

    def save_snapshot(self, update, track, zone, zones, out_dir, stem):
        try:
            from engine import snapshots
            return snapshots.save(update, track, zone, zones, out_dir, stem)
        except (ImportError, AttributeError):
            return super().save_snapshot(update, track, zone, zones, out_dir, stem)

    def discover(self, timeout: float = 3.0) -> list[dict]:
        try:
            from engine.sources import onvif
            return onvif.discover(timeout)
        except (ImportError, AttributeError):
            return super().discover(timeout)

    def run_test(self, job: JobRun) -> dict:
        if self.error is not None:
            raise EngineUnavailable(self.error)
        from engine.testing import runner
        return runner.run(video_path=job.video_path, out_dir=job.out_dir, zones=job.zones, speedup=job.speedup,
                          t0=job.t0, on_update=job.on_update, on_progress=job.on_progress,
                          overlay_extra=job.overlay_extra, should_stop=job.should_stop, max_fps=job.max_fps)


# ------------------------------------------------------------------ engine unavailable

class EngineUnavailable(RuntimeError):
    """The vision engine cannot run; the message is the user-facing reason."""

    def __str__(self) -> str:
        return unavailable_message(super().__str__())


def unavailable_message(reason: str) -> str:
    return f"vision engine unavailable: {reason}"


def _short_path(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(_ROOT))
    except ValueError:
        return str(p)


def missing_models() -> str | None:
    """Why the detector cannot load, checked before any camera starts; None when a model is present.

    Mirrors engine.detector: an OpenVINO export (INT8 or FP32) or, failing that, the ONNX file."""
    try:
        from engine import paths
    except Exception:  # noqa: BLE001 - the engine import error is reported by RealEngine itself
        return None
    xmls = [d / f"{paths.YOLO_NAME}.xml" for d in (paths.YOLO_OPENVINO_INT8_DIR, paths.YOLO_OPENVINO_DIR)]
    if any(x.exists() for x in xmls) or paths.YOLO_ONNX.exists():
        return None
    return f"models missing: {_short_path(paths.YOLO_OPENVINO_DIR)} (or {_short_path(paths.YOLO_ONNX)})"


def describe_failure(e: BaseException) -> str:
    """One line for the console: what failed, without the repo's absolute path."""
    if isinstance(e, EngineUnavailable):
        return str(e.args[0]) if e.args else "unknown error"
    msg = (str(e).strip() or e.__class__.__name__).replace(str(_ROOT) + os.sep, "").splitlines()[0]
    if isinstance(e, FileNotFoundError):
        out = f"models missing: {msg}"
    elif isinstance(e, ImportError):
        out = f"engine not installed ({e.__class__.__name__}: {msg})"
    else:
        out = f"{e.__class__.__name__}: {msg}"
    return out if len(out) <= 300 else out[:297] + "..."


class UnavailableEngine(BaseAdapter):
    """Stands in when the real engine cannot be built: no frames, no tracks, every camera in state
    "error" with the reason, source tests and testing jobs refused. The API and console keep working
    so the operator sees what is wrong (and can still manage cameras, zones, history and settings)."""

    kind = "unavailable"

    def __init__(self, reason: str) -> None:
        super().__init__()
        self.error = reason
        self._ids: set[int] = set()

    def start(self) -> None:
        for cid in sorted(self._ids):
            self._emit_health(cid, self.health(cid))

    def upsert_camera(self, spec: CameraSpec) -> None:
        self._ids.add(spec.id)
        self._emit_health(spec.id, self.health(spec.id))

    def remove_camera(self, camera_id: int) -> None:
        self._ids.discard(camera_id)

    def health(self, camera_id: int) -> dict:
        return offline_health("error", self.error)

    def stats(self) -> dict:
        return {"workers": [], "error": self.error}

    def test_source(self, spec: CameraSpec, timeout: float = 6.0) -> SourceTest:
        return SourceTest(False, error=unavailable_message(self.error or ""))

    def run_test(self, job: JobRun) -> dict:
        raise EngineUnavailable(self.error or "")


def make_adapter() -> BaseAdapter:
    """The real engine, or an `UnavailableEngine` carrying the reason it cannot run. Never a simulation."""
    try:
        return RealEngine()
    except Exception as e:  # noqa: BLE001 - models missing, engine import failure, ...
        reason = describe_failure(e)
        log.error("vision engine unavailable: %s (the console stays up; cameras show this error)", reason,
                  exc_info=not isinstance(e, EngineUnavailable))
        return UnavailableEngine(reason)
