"""Vehicle description: colour (body pixels, scene white balance) and body type (zero-shot CLIP, ONNX).

Public:
    colour_of(crop_bgr, tone=None) -> (Colour, confidence)  pure, cheap
    scene_tone(frame_bgr) -> SceneTone                      the camera's colour cast and brightness
    BodyClassifier.shared().classify(crop) -> (BodyType, conf)   lazy, skipped if the model is missing
    AttributeManager                                         per camera, once per track on its best crop
"""
from __future__ import annotations

import json
import logging
import queue
import threading

import cv2
import numpy as np

from engine import paths
from engine.types import BodyType, Colour, Track, VehicleAttrs, VehicleClass

log = logging.getLogger(__name__)

# ------------------------------------------------------------------ colour

class SceneTone:
    """The camera's colour cast and brightness, measured on the whole frame.

    Dusk, LED or sodium light and cheap sensors tint the whole picture (often blue); without
    correcting that, every white, silver and grey car reads as "blue". `gains` (B, G, R) is a
    grey-world white balance; `l_ref` is the frame's bright end (98th percentile of LAB lightness),
    so white / silver / grey are judged relative to the scene, not to an absolute 255."""

    __slots__ = ("gains", "l_ref")

    def __init__(self, gains=(1.0, 1.0, 1.0), l_ref: float = 242.0):
        self.gains = np.asarray(gains, np.float32)
        self.l_ref = float(l_ref)

    def blend(self, other: "SceneTone", a: float = 0.3) -> "SceneTone":
        return SceneTone(self.gains * (1 - a) + other.gains * a, self.l_ref * (1 - a) + other.l_ref * a)


NEUTRAL_TONE = SceneTone()


def scene_tone(frame: np.ndarray) -> SceneTone:
    """Grey-world gains and bright-end lightness of a frame (~0.2 ms on a 96x54 thumbnail)."""
    if frame is None or frame.size == 0 or frame.ndim != 3:
        return NEUTRAL_TONE
    small = cv2.resize(frame, (96, 54), interpolation=cv2.INTER_AREA)
    px = small.reshape(-1, 3).astype(np.float32)
    v = px.mean(1)
    keep = px[(v > 25) & (v < 235)]              # ignore black and blown-out pixels
    if len(keep) < 50:
        return NEUTRAL_TONE
    m = keep.mean(0)
    gains = np.clip(m.mean() / np.maximum(m, 1.0), 0.65, 1.5)
    balanced = np.clip(small.astype(np.float32) * gains, 0, 255).astype(np.uint8)
    l98 = float(np.percentile(cv2.cvtColor(balanced, cv2.COLOR_BGR2LAB)[..., 0], 98))
    return SceneTone(gains, float(np.clip(l98, 120.0, 255.0)))


_ACHROMATIC_CHROMA = 12.0  # LAB chroma below this (after white balance) is white/silver/grey/black


def _achromatic_name(l_rel: float) -> Colour:
    if l_rel >= 0.8:
        return Colour.white
    if l_rel >= 0.56:
        return Colour.silver
    if l_rel >= 0.2:
        return Colour.grey
    return Colour.black


_CHROMATIC_WEIGHT = 1.6   # coloured pixels are rarer (reflections grey a car out), so count them more


def _pixel_names(h: np.ndarray, s: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Vectorised HSV → colour index (index into _NAMES). h in 0..180, s/v in 0..1."""
    out = np.full(h.shape, _IDX[Colour.unknown], dtype=np.int8)
    achrom = s < (0.22 - 0.08 * v)               # darker pixels need less saturation to look coloured
    dark = v < 0.22
    out[dark] = _IDX[Colour.black]
    a = achrom & ~dark
    out[a & (v >= 0.78)] = _IDX[Colour.white]
    out[a & (v >= 0.52) & (v < 0.78)] = _IDX[Colour.silver]
    out[a & (v < 0.52)] = _IDX[Colour.grey]
    c = ~achrom & ~dark
    red = c & ((h < 8) | (h >= 160))
    orange = c & (h >= 8) & (h < 20)
    yellow = c & (h >= 20) & (h < 34)
    green = c & (h >= 34) & (h < 88)
    blue = c & (h >= 88) & (h < 160)
    out[red] = _IDX[Colour.red]
    out[orange] = _IDX[Colour.orange]
    out[yellow] = _IDX[Colour.yellow]
    out[green] = _IDX[Colour.green]
    out[blue] = _IDX[Colour.blue]
    # warm hues split by brightness/saturation: dull dark → brown, pale bright → beige
    warm = c & (h >= 5) & (h < 30)
    out[warm & (v < 0.55)] = _IDX[Colour.brown]
    out[warm & (v >= 0.6) & (s < 0.42)] = _IDX[Colour.beige]
    out[red & (v < 0.35) & (s < 0.6)] = _IDX[Colour.brown]
    return out


_NAMES = list(Colour)
_IDX = {c: i for i, c in enumerate(_NAMES)}


def body_region(crop: np.ndarray) -> np.ndarray:
    """Central body area: drop the top (windows/roof glare), bottom (wheels/road) and the sides."""
    h, w = crop.shape[:2]
    return crop[int(h * 0.30):int(h * 0.78), int(w * 0.18):int(w * 0.82)]


def _background_mask(crop: np.ndarray, centre: np.ndarray) -> np.ndarray:
    """True for centre pixels that do NOT look like the background ring of the crop."""
    h, w = crop.shape[:2]
    bw = max(1, int(min(h, w) * 0.06))
    ring = np.concatenate([crop[:bw].reshape(-1, 3), crop[-bw:].reshape(-1, 3),
                           crop[:, :bw].reshape(-1, 3), crop[:, -bw:].reshape(-1, 3)])
    lab_ring = cv2.cvtColor(ring.reshape(-1, 1, 3), cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    lab_c = cv2.cvtColor(centre, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    # a few background prototypes (cheap k-means on the ring)
    k = 3 if len(lab_ring) >= 30 else 1
    crit = (cv2.TERM_CRITERIA_MAX_ITER + cv2.TERM_CRITERIA_EPS, 10, 1.0)
    _, _, protos = cv2.kmeans(lab_ring, k, None, crit, 1, cv2.KMEANS_PP_CENTERS)
    d = np.min(np.linalg.norm(lab_c[:, None, :] - protos[None, :, :], axis=2), axis=1)
    return (d > 14.0).reshape(centre.shape[:2])


def colour_of(crop: np.ndarray, mask_background: bool = True,
              tone: SceneTone | None = None) -> tuple[Colour, float]:
    """Dominant body colour of a vehicle crop (BGR). Returns (Colour, share of the winning name).
    `tone` (from scene_tone of the whole frame) removes the camera's colour cast first."""
    if crop is None or crop.size == 0 or min(crop.shape[:2]) < 8:
        return Colour.unknown, 0.0
    if max(crop.shape[:2]) > 160:  # speed: colour does not need resolution
        s = 160 / max(crop.shape[:2])
        crop = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    tone = tone or NEUTRAL_TONE
    if not np.allclose(tone.gains, 1.0):
        crop = np.clip(crop.astype(np.float32) * tone.gains, 0, 255).astype(np.uint8)
    centre = body_region(crop)
    if centre.size == 0:
        return Colour.unknown, 0.0
    mask = np.ones(centre.shape[:2], bool)
    if mask_background and min(crop.shape[:2]) >= 24:
        m = _background_mask(crop, centre)
        if m.mean() > 0.2:  # if the car looks like the road, the mask would remove the car: keep all
            mask = m
    # grey-ish body (low LAB chroma): a white / silver / grey / black car, named by lightness relative
    # to the scene. HSV saturation alone is unreliable here: a slight tint on a grey car reads as blue.
    lab = cv2.cvtColor(centre, cv2.COLOR_BGR2LAB)[mask].astype(np.float32)
    if lab.size == 0:
        return Colour.unknown, 0.0
    chroma = np.hypot(lab[:, 1] - 128.0, lab[:, 2] - 128.0)
    if float(np.percentile(chroma, 60)) < _ACHROMATIC_CHROMA:
        l_rel = lab[:, 0] / tone.l_ref
        name = _achromatic_name(float(np.median(l_rel)))
        share = float(np.mean([_achromatic_name(float(x)) == name for x in np.percentile(l_rel, (30, 40, 50, 60, 70))]))
        return name, round(max(0.5, share), 3)
    hsv = cv2.cvtColor(centre, cv2.COLOR_BGR2HSV)
    hh = hsv[..., 0][mask].astype(np.float32)
    ss = hsv[..., 1][mask].astype(np.float32) / 255.0
    vv = hsv[..., 2][mask].astype(np.float32) / 255.0
    if hh.size == 0:
        return Colour.unknown, 0.0
    names = _pixel_names(hh, ss, vv)
    counts = np.bincount(names.astype(np.int64), minlength=len(_NAMES)).astype(np.float64)
    counts[_IDX[Colour.unknown]] = 0
    for c in (Colour.red, Colour.blue, Colour.green, Colour.yellow, Colour.orange, Colour.brown, Colour.beige):
        counts[_IDX[c]] *= _CHROMATIC_WEIGHT
    total = counts.sum()
    if total <= 0:
        return Colour.unknown, 0.0
    best = int(counts.argmax())
    share = float(counts[best] / total)
    if share < 0.22:
        return Colour.unknown, share
    return _NAMES[best], round(share, 3)


# ------------------------------------------------------------------ body type (CLIP)

class BodyClassifier:
    """Zero-shot body type from a CLIP image embedding vs precomputed text embeddings."""

    _shared: "BodyClassifier | None" = None
    _slock = threading.Lock()

    def __init__(self, threads: int = 1):
        self.threads = threads
        self._sess = None
        self._failed: str | None = None
        self._lock = threading.Lock()

    @classmethod
    def shared(cls) -> "BodyClassifier":
        with cls._slock:
            if cls._shared is None:
                cls._shared = BodyClassifier()
            return cls._shared

    @property
    def available(self) -> bool:
        return self._ensure()

    def _ensure(self) -> bool:
        if self._sess is not None:
            return True
        if self._failed:
            return False
        with self._lock:
            if self._sess is not None or self._failed:
                return self._sess is not None
            try:
                import onnxruntime as ort

                model = paths.CLIP_IMAGE_ONNX_INT8 if paths.CLIP_IMAGE_ONNX_INT8.exists() else paths.CLIP_IMAGE_ONNX
                if not model.exists() or not paths.CLIP_TEXT_NPY.exists() or not paths.CLIP_LABELS_JSON.exists():
                    raise FileNotFoundError("CLIP files missing in MODELS_DIR; run tools/export_models.py")
                meta = json.loads(paths.CLIP_LABELS_JSON.read_text())
                self.labels = [BodyType(x) for x in meta["labels"]]
                self.size = int(meta.get("size", 224))
                self.mean = np.array(meta["mean"], np.float32).reshape(3, 1, 1)
                self.std = np.array(meta["std"], np.float32).reshape(3, 1, 1)
                self.scale = float(meta.get("logit_scale", 100.0))
                self.text = np.load(paths.CLIP_TEXT_NPY).astype(np.float32)
                so = ort.SessionOptions()
                so.intra_op_num_threads = self.threads
                so.inter_op_num_threads = 1
                self._sess = ort.InferenceSession(str(model), so, providers=["CPUExecutionProvider"])
                self._in = self._sess.get_inputs()[0].name
                log.info("CLIP body classifier loaded (%s)", model.name)
            except Exception as e:
                self._failed = str(e)
                log.warning("body type classifier disabled: %s", e)
                return False
        return True

    def _prep(self, crop: np.ndarray) -> np.ndarray:
        h, w = crop.shape[:2]
        s = self.size / min(h, w)
        img = cv2.resize(crop, (max(self.size, round(w * s)), max(self.size, round(h * s))), interpolation=cv2.INTER_CUBIC)
        h, w = img.shape[:2]
        y0, x0 = (h - self.size) // 2, (w - self.size) // 2
        img = cv2.cvtColor(img[y0:y0 + self.size, x0:x0 + self.size], cv2.COLOR_BGR2RGB)
        x = img.transpose(2, 0, 1).astype(np.float32) / 255.0
        return ((x - self.mean) / self.std)[None]

    def classify(self, crop: np.ndarray, min_conf: float = 0.3) -> tuple[BodyType, float]:
        if crop is None or crop.size == 0 or not self._ensure():
            return BodyType.unknown, 0.0
        emb = self._sess.run(None, {self._in: self._prep(crop)})[0][0]
        emb = emb / (np.linalg.norm(emb) + 1e-9)
        logits = self.scale * (self.text @ emb)
        p = np.exp(logits - logits.max())
        p /= p.sum()
        i = int(p.argmax())
        if p[i] < min_conf:
            return BodyType.unknown, float(p[i])
        return self.labels[i], round(float(p[i]), 3)


class _BodyQueue:
    """One background thread runs CLIP so a slow crop never stalls detection."""

    def __init__(self, maxsize: int = 8):
        self.q: queue.Queue = queue.Queue(maxsize=maxsize)
        self._t: threading.Thread | None = None
        self._lock = threading.Lock()

    def submit(self, crop: np.ndarray, attrs: VehicleAttrs) -> bool:
        with self._lock:
            if self._t is None or not self._t.is_alive():
                self._t = threading.Thread(target=self._run, name="clip-body", daemon=True)
                self._t.start()
        try:
            self.q.put_nowait((crop, attrs))
            return True
        except queue.Full:
            return False

    def _run(self) -> None:
        clf = BodyClassifier.shared()
        while True:
            crop, attrs = self.q.get()
            try:
                attrs.body = clf.classify(crop)[0]
            except Exception as e:  # pragma: no cover
                log.debug("body classify failed: %s", e)


_BODY_Q = _BodyQueue()


def _crop_quality(bbox, frame_wh) -> float:
    x1, y1, x2, y2 = bbox
    W, H = frame_wh
    area = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    edge = 4
    truncated = x1 <= edge or y1 <= edge or x2 >= W - edge or y2 >= H - edge
    return area * (0.35 if truncated else 1.0)


class AttributeManager:
    """Per camera. Keeps each track's best crop; colour follows the best crop, body type runs once.

    sync=True runs CLIP inline (used by the testing runner for determinism).
    """

    def __init__(self, mature_frames: int = 6, min_box_h: int = 40, sync: bool = False, use_clip: bool = True,
                 resample_every: int = 8, vote_n: int = 5):
        self.mature_frames = mature_frames
        # after the first pass, colour is re-sampled every `resample_every` frames and decided by a
        # vote over the last `vote_n` samples: a different car standing under the same track id (a
        # swap in a parking space) then shows up as a colour change instead of keeping the old look
        self.resample_every = resample_every
        self.vote_n = vote_n
        self.min_box_h = min_box_h
        self.sync = sync
        self.use_clip = use_clip
        self._st: dict[int, dict] = {}
        self.tone: SceneTone | None = None
        self._tone_n = 0

    def _update_tone(self, image: np.ndarray) -> None:
        """Re-measure the scene's colour cast every 10 frames (light changes slowly), smoothed."""
        self._tone_n += 1
        if self.tone is None or self._tone_n % 10 == 0:
            t = scene_tone(image)
            self.tone = t if self.tone is None else self.tone.blend(t)

    def process(self, image: np.ndarray, tracks: list[Track]) -> None:
        H, W = image.shape[:2]
        self._update_tone(image)
        for t in tracks:
            st = self._st.get(t.track_id)
            if st is None:
                st = self._st[t.track_id] = {"n": 0, "q": -1.0, "crop": None, "body_done": False,
                                             "attrs": VehicleAttrs(cls=t.cls), "votes": []}
            st["n"] += 1
            attrs: VehicleAttrs = st["attrs"]
            attrs.cls = t.cls
            x1, y1, x2, y2 = (int(round(v)) for v in t.bbox)
            x1, y1, x2, y2 = max(0, x1), max(0, y1), min(W, x2), min(H, y2)
            if y2 - y1 >= self.min_box_h and x2 - x1 >= 16:
                q = _crop_quality(t.bbox, (W, H)) * max(0.1, t.conf)
                if q > st["q"] * 1.15 and not st["body_done"]:
                    st["q"] = q
                    st["crop"] = image[y1:y2, x1:x2].copy()
                    attrs.colour = colour_of(st["crop"], tone=self.tone)[0]
                elif st["body_done"] and st["n"] % self.resample_every == 0:
                    self._resample(st, attrs, image[y1:y2, x1:x2])
            if not st["body_done"] and st["crop"] is not None and st["n"] >= self.mature_frames:
                self._finish(st)
            t.attrs = attrs

    def _resample(self, st: dict, attrs: VehicleAttrs, crop: np.ndarray) -> None:
        votes = st["votes"]
        votes.append(colour_of(crop, tone=self.tone)[0])
        del votes[:-self.vote_n]
        if len(votes) < 3:
            return
        best = max(set(votes), key=votes.count)
        if votes.count(best) * 2 > len(votes) and best != attrs.colour:
            attrs.colour = best
            attrs.body = BodyType.unknown      # the old body type belonged to the previous car

    def _finish(self, st: dict) -> None:
        st["body_done"] = True
        attrs: VehicleAttrs = st["attrs"]
        if attrs.cls not in (VehicleClass.car, VehicleClass.truck) or not self.use_clip:
            st["crop"] = None
            return
        crop = st["crop"]
        st["crop"] = None
        if self.sync:
            attrs.body = BodyClassifier.shared().classify(crop)[0]
        else:
            _BODY_Q.submit(crop, attrs)

    def finish_ended(self, ended: list[Track]) -> None:
        """Give short-lived tracks their one body-type pass before they are forgotten."""
        for t in ended:
            st = self._st.pop(t.track_id, None)
            if st is None:
                continue
            if not st["body_done"] and st["crop"] is not None:
                self._finish(st)
            t.attrs = st["attrs"]

    def best_crop(self, track_id: int) -> np.ndarray | None:
        st = self._st.get(track_id)
        return None if st is None else st.get("crop")
