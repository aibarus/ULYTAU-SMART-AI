"""Local licence-plate reading: a plate detector and an OCR model (the fast-alpr ONNX models).

    reader = PlateReader.shared()      # loads models/alpr/*; fetches them in the background if missing
    read = reader.read(car_crop)       # PlateRead | None; car_crop is BGR from the native-resolution frame

Both models run on onnxruntime's CPU provider with one thread each, so a read costs a few tens of
milliseconds of one core and never competes with the vehicle detector for all cores. The plate box
found by the detector is cut from the car crop at full resolution and, when small, upscaled
(INTER_CUBIC) before OCR. KZ formats are recognised and the usual O/0, I/1 ... confusions are fixed
only at positions where the format needs a digit or a letter.

Missing models never stop the engine: reads return None and a warning is logged once. Unless
PLATE_MODELS_DOWNLOAD=0, a background daemon thread downloads them (tools/fetch_models.py) and plate
reading switches on by itself when they arrive. Camera processing itself never waits for a download.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from engine.paths import MODELS_DIR, REPO_ROOT
from engine.types import PlateRead, Track, VehicleClass

log = logging.getLogger(__name__)

DETECTOR_REL = Path("yolo-v9-t-384-license-plate-end2end") / "yolo-v9-t-384-license-plates-end2end.onnx"
OCR_REL = Path("cct-xs-v2-global-model") / "cct_xs_v2_global.onnx"
CONFIG_REL = Path("cct-xs-v2-global-model") / "cct_xs_v2_global_plate_config.yaml"

MIN_OCR_CONF = 0.70          # mean per-character confidence; below it the read is noise
MIN_LEN, MAX_LEN = 5, 10
PLATE_MIN_H = 40             # plate crops lower than this are upscaled before OCR (model input is 64x128)
PLATE_MAX_UPSCALE = 4.0
DET_CONF = 0.35

# ---------------------------------------------------------------- KZ formats
# D = digit, L = letter. 2012+ format: 123 ABC 02 (private), 123 AB 02 (legal entities), the last
# two digits are the region (01..20). 1993 format: region letter + 3 digits + 3 letters (A 123 BCD).
KZ_TEMPLATES: tuple[tuple[str, bool], ...] = (
    ("DDDLLLDD", True), ("DDDLLDD", True), ("LDDDLLL", False),
)
KZ_REGIONS = range(1, 21)
_TO_DIGIT = {"O": "0", "Q": "0", "D": "0", "U": "0", "I": "1", "L": "1", "J": "1", "Z": "2",
             "S": "5", "B": "8", "G": "6", "T": "7"}
_TO_LETTER = {"0": "O", "1": "I", "2": "Z", "5": "S", "8": "B", "6": "G", "4": "A", "7": "T"}
MAX_FIXES = 2


def normalize_plate(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def _coerce(text: str, template: str) -> tuple[str, int] | None:
    out, fixes = [], 0
    for ch, kind in zip(text, template):
        if kind == "D":
            if ch.isdigit():
                out.append(ch)
            elif ch in _TO_DIGIT:
                out.append(_TO_DIGIT[ch]); fixes += 1
            else:
                return None
        else:
            if ch.isalpha():
                out.append(ch)
            elif ch in _TO_LETTER:
                out.append(_TO_LETTER[ch]); fixes += 1
            else:
                return None
    return "".join(out), fixes


def is_kz_plate(text: str | None) -> bool:
    """True for a text that already is a well-formed KZ plate (no fixing)."""
    t = normalize_plate(text or "")
    for template, regional in KZ_TEMPLATES:
        if len(t) == len(template) and (c := _coerce(t, template)) and c[1] == 0:
            return not regional or int(t[-2:]) in KZ_REGIONS
    return False


def kz_normalize(text: str) -> tuple[str, bool]:
    """(normalised text, valid KZ). OCR confusions are fixed only where a KZ format expects the
    other kind of character, at most MAX_FIXES of them; anything else is returned as read."""
    t = normalize_plate(text)
    best: tuple[int, int, str] | None = None
    for order, (template, regional) in enumerate(KZ_TEMPLATES):
        if len(t) != len(template):
            continue
        c = _coerce(t, template)
        if c is None or c[1] > MAX_FIXES:
            continue
        fixed, fixes = c
        if regional and int(fixed[-2:]) not in KZ_REGIONS:
            continue
        if best is None or (fixes, order) < best[:2]:
            best = (fixes, order, fixed)
    return (best[2], True) if best else (t, False)


def better_read(new: PlateRead | None, old: PlateRead | None) -> bool:
    """A valid KZ read beats an invalid one; otherwise the more confident read wins."""
    if new is None:
        return False
    if old is None:
        return True
    return (bool(new.valid_kz), float(new.conf)) > (bool(old.valid_kz), float(old.conf))


# ---------------------------------------------------------------- image helpers
def upscale_plate(img: np.ndarray, min_h: int = PLATE_MIN_H, max_scale: float = PLATE_MAX_UPSCALE) -> np.ndarray:
    """Plates a few pixels high lose their strokes in the OCR's linear resize: enlarge them first."""
    h = img.shape[0]
    if h == 0 or h >= min_h:
        return img
    import cv2

    s = min(max_scale, min_h / h)
    return cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)


def pad_box(box, pad_x: float, pad_y: float, w: int, h: int) -> tuple[int, int, int, int]:
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    return (max(0, int(x1 - bw * pad_x)), max(0, int(y1 - bh * pad_y)),
            min(w, int(round(x2 + bw * pad_x))), min(h, int(round(y2 + bh * pad_y))))


def _load_fetcher():
    """tools/fetch_models.py, loaded by path (tools/ is not a package)."""
    spec = importlib.util.spec_from_file_location("_cctv_fetch_models", REPO_ROOT / "tools" / "fetch_models.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PlateReader:
    _instance = None
    _init_lock = threading.Lock()

    def __init__(self, models_dir: Path | None = None, auto_download: bool | None = None):
        self.lock = threading.Lock()
        self.root = Path(models_dir or MODELS_DIR) / "alpr"
        self.detector = None
        self.ocr = None
        self.model = None            # truthy once both models are loaded (kept for older callers)
        self.error: str | None = None
        self.calls = 0
        self.total_ms = 0.0
        self.last_ms = 0.0
        self._download: threading.Thread | None = None
        if auto_download is None:
            auto_download = os.environ.get("PLATE_MODELS_DOWNLOAD", "1") != "0"
        if not self._load() and auto_download and self._missing():
            self._download = threading.Thread(target=self._fetch_then_load, name="plate-models", daemon=True)
            self._download.start()

    @classmethod
    def shared(cls) -> "PlateReader":
        with cls._init_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @property
    def ready(self) -> bool:
        return self.model is not None

    def _paths(self) -> tuple[Path, Path, Path]:
        return self.root / DETECTOR_REL, self.root / OCR_REL, self.root / CONFIG_REL

    def _missing(self) -> bool:
        return not all(p.is_file() for p in self._paths())

    def _load(self) -> bool:
        detector, ocr, config = self._paths()
        try:
            if self._missing():
                raise FileNotFoundError(f"plate models missing under {self.root} (python tools/fetch_models.py)")
            import onnxruntime as ort
            from fast_plate_ocr import LicensePlateRecognizer
            from open_image_models.detection.core.yolo_v9.inference import YoloV9Detector

            def opts():
                o = ort.SessionOptions()
                o.intra_op_num_threads = 1
                o.inter_op_num_threads = 1
                o.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
                o.add_session_config_entry("session.intra_op.allow_spinning", "0")
                o.log_severity_level = 3
                return o

            cpu = ["CPUExecutionProvider"]
            det = YoloV9Detector(detector, ("license_plate",), conf_thresh=DET_CONF, providers=cpu, sess_options=opts())
            rec = LicensePlateRecognizer(onnx_model_path=ocr, plate_config_path=config, device="cpu",
                                         providers=cpu, sess_options=opts())
            with self.lock:
                self.detector, self.ocr = det, rec
                self.model = (det, rec)
                self.error = None
            log.info("Plate reader ready (%s, %s)", detector.name, ocr.name)
            return True
        except Exception as exc:
            self.error = str(exc)
            log.warning("Plate reader unavailable: %s", exc)
            return False

    def _fetch_then_load(self) -> None:
        try:
            ok = _load_fetcher().ensure_alpr_models(self.root.parent)
        except Exception as exc:
            ok = False
            log.warning("Plate model download failed: %s", exc)
        if ok:
            self._load()

    # ------------------------------------------------------------ reading
    def _ocr(self, plate_bgr: np.ndarray) -> tuple[str, float] | None:
        import cv2

        mode = self.ocr.config.image_color_mode
        img = cv2.cvtColor(plate_bgr, cv2.COLOR_BGR2GRAY if mode == "grayscale" else cv2.COLOR_BGR2RGB)
        pred = self.ocr.run_one(img, return_confidence=True)
        text = normalize_plate(pred.plate)
        probs = [] if pred.char_probs is None else [float(x) for x in np.ravel(pred.char_probs)]
        probs = probs[:len(text)] if len(probs) >= len(text) > 0 else probs   # pad slots are always ~1.0
        return text, (sum(probs) / len(probs) if probs else 0.0)

    def read(self, image: np.ndarray) -> PlateRead | None:
        """Best plate in a vehicle crop (BGR, native resolution), or None."""
        if self.model is None or image is None or image.size == 0:
            return None
        t0 = time.perf_counter()
        try:
            with self.lock:
                if getattr(self, "detector", None) is None:      # test doubles: a fast-alpr-like `model.predict`
                    return self._read_legacy(image)
                dets = self.detector.predict(image)
                H, W = image.shape[:2]
                reads = []
                for d in sorted(dets, key=lambda d: -d.confidence)[:2]:
                    b = d.bounding_box
                    x1, y1, x2, y2 = pad_box((b.x1, b.y1, b.x2, b.y2), 0.04, 0.10, W, H)
                    if y2 - y1 < 6 or x2 - x1 < 14:
                        continue
                    plate = upscale_plate(image[y1:y2, x1:x2])
                    text, conf = self._ocr(plate)
                    if r := self._accept(text, conf, plate):
                        reads.append(r)
            return max(reads, key=lambda r: (r.valid_kz, r.conf), default=None)
        finally:
            self.last_ms = (time.perf_counter() - t0) * 1000
            self.calls = getattr(self, "calls", 0) + 1
            self.total_ms = getattr(self, "total_ms", 0.0) + self.last_ms

    @staticmethod
    def _accept(text: str, conf: float, crop: np.ndarray | None = None) -> PlateRead | None:
        fixed, valid = kz_normalize(text)
        if MIN_LEN <= len(fixed) <= MAX_LEN and conf >= MIN_OCR_CONF:
            return PlateRead(text=fixed, conf=float(conf), valid_kz=valid, crop=crop)
        return None

    def _read_legacy(self, image) -> PlateRead | None:
        reads = []
        for result in self.model.predict(image):
            if result.ocr is None:
                continue
            c = result.ocr.confidence
            conf = sum(c) / len(c) if isinstance(c, list) and c else float(c or 0)
            if r := self._accept(result.ocr.text, conf):
                reads.append(r)
        return max(reads, key=lambda r: (r.valid_kz, r.conf), default=None)

    def stats(self) -> dict:
        return {"ready": self.ready, "calls": self.calls, "last_ms": round(self.last_ms, 1),
                "avg_ms": round(self.total_ms / self.calls, 1) if self.calls else None, "error": self.error}


# ---------------------------------------------------------------- per-camera sampling and voting
@dataclass
class _Cand:
    score: float = 0.0
    count: int = 0
    best_conf: float = 0.0
    crop: np.ndarray | None = None


@dataclass
class PlateVoter:
    """Weighted vote over one track's reads, so one bad frame cannot flip a plate. Valid KZ reads win;
    a non-KZ read (foreign plate, partial read) is only kept as a fallback when it is very confident."""
    cands: dict[str, _Cand] = field(default_factory=dict)
    fallback: PlateRead | None = None
    total: float = 0.0

    def add(self, read: PlateRead, weight: float = 1.0) -> None:
        if not read.valid_kz:
            if read.conf >= 0.85 and better_read(read, self.fallback):
                self.fallback = PlateRead(read.text, read.conf, False, read.crop)
            return
        w = max(0.0, read.conf) * weight
        c = self.cands.setdefault(read.text, _Cand())
        c.score += w
        c.count += 1
        self.total += w
        if read.conf >= c.best_conf:
            c.best_conf, c.crop = read.conf, read.crop

    def best(self) -> PlateRead | None:
        if not self.cands:
            return self.fallback
        text, c = max(self.cands.items(), key=lambda kv: (kv[1].score, kv[1].count))
        support = c.score / self.total if self.total > 0 else 0.0
        conf = min(1.0, c.best_conf * (0.5 + 0.5 * support))
        return PlateRead(text, round(conf, 3), True, c.crop)

    def locked(self) -> bool:
        """Enough agreeing reads that reading this car again only wastes CPU."""
        if not self.cands:
            return False
        c = max(self.cands.values(), key=lambda c: c.score)
        support = c.score / self.total if self.total > 0 else 0.0
        avg = c.score / c.count
        return (c.count >= 3 and avg >= 0.80 and support > 0.7) or (c.count >= 2 and avg >= 0.92 and support > 0.9)


_PLATE_CLASSES = (VehicleClass.car, VehicleClass.truck, VehicleClass.bus)


class PlateSampler:
    """Decides which car gets the (single) plate read of a sampling frame and keeps each track's vote.

    Every `every_k` processed frames one car is read: cars never tried first (a car driving past
    must be read before it leaves), then cars without a valid plate, then cars whose plate is not yet
    certain. Within a tier: fewest failures, longest wait, parked cars, the biggest box. A car whose
    vote is locked is not read again; a car that keeps failing (plate hidden, too small) is retried
    4x, then 16x less often. Boxes smaller than `min_w` x `min_h` px are never read."""

    def __init__(self, reader, every_k: int = 3, min_w: int = 64, min_h: int = 40, max_failures: int = 6):
        self.reader = reader
        self.every_k = max(1, int(every_k))
        self.min_w, self.min_h = min_w, min_h
        self.max_failures = max_failures
        self.voters: dict[int, PlateVoter] = {}
        self.fails: dict[int, int] = {}
        self.last_try: dict[int, int] = {}
        self.n = 0
        self.reads = 0

    def forget(self, track_ids) -> None:
        for tid in track_ids:
            self.voters.pop(tid, None)
            self.fails.pop(tid, None)
            self.last_try.pop(tid, None)

    def _due(self, tid: int) -> bool:
        f = self.fails.get(tid, 0)
        gap = self.every_k * (1 if f < self.max_failures else 4 if f < 3 * self.max_failures else 16)
        return self.n - self.last_try.get(tid, -10**9) >= gap

    def _tier(self, tid: int) -> int:
        if tid not in self.last_try:
            return 0
        best = self.voters[tid].best() if tid in self.voters else None
        if best is None or not best.valid_kz:
            return 1 if self.fails.get(tid, 0) < self.max_failures else 3
        return 2

    def pick(self, tracks: list[Track]) -> Track | None:
        ok = []
        for t in tracks:
            x1, y1, x2, y2 = t.bbox
            v = self.voters.get(t.track_id)
            if t.cls in _PLATE_CLASSES and x2 - x1 >= self.min_w and y2 - y1 >= self.min_h \
                    and not (v and v.locked()) and self._due(t.track_id):
                ok.append(t)
        if not ok:
            return None
        return min(ok, key=lambda t: (self._tier(t.track_id), self.fails.get(t.track_id, 0),
                                      self.last_try.get(t.track_id, -1), t.stationary_since is None,
                                      -(t.bbox[3] - t.bbox[1])))

    def process(self, image: np.ndarray, tracks: list[Track], seen: list[Track] | None = None) -> Track | None:
        """`tracks`: every active track (their plate is refreshed from the vote); `seen`: those
        detected in this frame (only they can be read). Returns the track that was read, if any."""
        self.n += 1
        picked = None
        ready = getattr(self.reader, "ready", True)
        if ready and self.n % self.every_k == 0:
            picked = self.pick(tracks if seen is None else seen)
        if picked is not None:
            H, W = image.shape[:2]
            tid = picked.track_id
            # a little margin: the box edge often cuts through the bumper and its plate
            x1, y1, x2, y2 = pad_box(picked.bbox, 0.04, 0.06, W, H)
            self.last_try[tid] = self.n
            read = self.reader.read(image[y1:y2, x1:x2])
            self.reads += 1
            if read is not None and read.valid_kz:
                self.fails[tid] = 0
            else:
                self.fails[tid] = self.fails.get(tid, 0) + 1
            if read is not None:
                if read.crop is not None:
                    read.crop = np.ascontiguousarray(read.crop).copy()   # never pin the whole frame
                # bigger boxes give sharper plates
                self.voters.setdefault(tid, PlateVoter()).add(read, weight=min(2.0, (y2 - y1) / 120.0 + 0.5))
        for t in tracks:
            v = self.voters.get(t.track_id)
            if v is not None:
                t.plate = v.best()
        return picked
