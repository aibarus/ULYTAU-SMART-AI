"""Per-camera processing chain shared by live cameras and the testing runner:

    scene guard → ROI crop → detector → boundary mask → ByteTrack → attributes (colour re-sampled) → TrackUpdate
    → local plate detection and OCR (sampled)
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import cv2

from engine.attributes import AttributeManager
from engine.detector import Detector, merge_duplicates, plausible
from engine.geometry import bbox_union, in_boundary
from engine.scene import SceneGuard
from engine.tracker import CameraTracker, MotionParams
from engine.types import Detection, Frame, TrackUpdate, Zone

log = logging.getLogger(__name__)


@dataclass
class PipelineOptions:
    infer_size: int = 640
    # high-res cameras: when the detection window's long side is at least `hires_min_side` px and the
    # camera uses the default 640, detect at `hires_size` on a contrast-boosted copy (CLAHE on lightness).
    # At 640 a 1080p frame loses dark cars against dark backgrounds (a black SUV merges with a doorway).
    hires_size: int = 832
    hires_min_side: int = 1400
    roi: bool = True                 # crop detection to the union of zone boxes
    roi_pad_frac: float = 0.12       # padding around the zone union, as a fraction of frame size
    roi_max_frac: float = 0.75       # if the ROI covers more of the frame than this, use the full frame
    boundary: bool = True            # drop detections whose anchor is outside the `boundary` zone(s)
    boundary_tol_frac: float = 0.025  # anchor may sit this far (fraction of the long side) outside the edge
    boundary_pad_frac: float = 0.05  # ROI padding around the boundary (box tops stick out above the anchor)
    plates: bool = False              # local models only; disable for throughput benchmarks
    plate_every_k: int = 3            # one car's plate is read every k processed frames
    scene_guard: bool = True         # freeze tracking while the camera view has moved (PTZ turned)
    boundary_keep_frac: float = 3.0  # an already tracked car may sit this many times the tolerance outside
    attributes: bool = True
    clip_sync: bool = False
    clock_scale: float = 1.0         # testing mode: frame.ts runs `speedup` times faster than motion
    lost_s: float = 4.0              # a track missing longer than this (media seconds) ends


def boundary_polys(zones: list[Zone]) -> list[list[tuple[float, float]]]:
    """Polygons of the camera's `boundary` ("analysis area") zones; empty when none is drawn."""
    return [list(z.polygon) for z in zones if z.kind == "boundary" and len(z.polygon) >= 3]


def mask_detections(dets: list, polys: list, frame_wh: tuple[int, int], tol_frac: float = 0.025) -> list:
    """Keep only detections whose anchor (bottom-centre) is inside one of `polys` (or within
    `tol_frac` of the long side of its edge). No polygons = no masking."""
    if not polys:
        return dets
    tol = tol_frac * max(frame_wh)
    return [d for d in dets if in_boundary(((d.bbox[0] + d.bbox[2]) / 2, d.bbox[3]), polys, tol)]


def roi_for(zones: list[Zone], frame_wh: tuple[int, int], pad_frac: float = 0.12,
            max_frac: float = 0.75, boundary_pad_frac: float = 0.05) -> tuple[float, float, float, float] | None:
    """Detection window = padded union of the camera's zone boxes, or None for the full frame.
    With a `boundary` zone drawn the window is the boundary's box (its anchors are all that count),
    with a smaller pad; other zones are covered by the boundary or are ignored by the mask anyway."""
    if not zones:
        return None
    W, H = frame_wh
    bnd = boundary_polys(zones)
    if bnd:
        zones = [Zone(id=0, camera_id=0, kind="boundary", label="", polygon=p) for p in bnd]
        pad_frac = boundary_pad_frac
    pad = pad_frac * max(W, H)
    polys = []
    for z in zones:
        if z.kind == "gate" and len(z.polygon) >= 2:
            # a gate is a line: a car crossing it is much taller than the normal pad, so give the
            # line a band of a quarter frame on each side or its boxes get cut at the ROI edge
            ext = max(0.0, 0.25 * max(W, H) - pad)
            polys.append([(x + dx, y + dy) for x, y in z.polygon for dx in (-ext, ext) for dy in (-ext, ext)])
        else:
            polys.append(z.polygon)
    box = bbox_union(polys, pad=pad, clamp=(W, H))
    if box is None:
        return None
    x1, y1, x2, y2 = box
    if (x2 - x1) * (y2 - y1) > max_frac * W * H:
        return None
    # vehicles are tall near the bottom: extend upward by half a pad so box tops are not cut
    y1 = max(0.0, y1 - pad * 0.5)
    return (int(x1), int(y1), int(x2), int(y2))


_CLAHE = None


def boost_contrast(img):
    """CLAHE on LAB lightness: dark cars on dark ground get edges back. Detection input only."""
    global _CLAHE
    if _CLAHE is None:
        _CLAHE = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    lab[..., 0] = _CLAHE.apply(lab[..., 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


class CameraPipeline:
    def __init__(self, camera_id: int, detector: Detector | None = None, linker=None,
                 options: PipelineOptions | None = None, plate_reader=None,
                 motion: MotionParams | None = None):
        self.camera_id = camera_id
        self.opts = options or PipelineOptions()
        self.detector = detector or Detector.shared()
        self.tracker = CameraTracker(camera_id, lost_s=self.opts.lost_s, motion=motion)
        self.scene = SceneGuard() if self.opts.scene_guard else None
        self._zones_key = None
        self._frozen: TrackUpdate | None = None
        self.attrs = AttributeManager(sync=self.opts.clip_sync) if self.opts.attributes else None
        self.plate_reader = plate_reader
        self.plates = None                 # PlateSampler, created on the first frame with plates on
        self.last_roi = None
        self.timings: dict[str, float] = {}

    def process(self, frame: Frame, zones: list[Zone] | None = None) -> TrackUpdate:
        t0 = time.perf_counter()
        img = frame.image
        H, W = img.shape[:2]
        zones = zones or []
        if self.scene is not None:
            key = tuple((z.id, z.kind, tuple(map(tuple, z.polygon))) for z in zones)
            if key != self._zones_key:          # zones redrawn: the current view is the new reference
                self._zones_key = key
                self.scene.reset()
            media_t = frame.ts / self.opts.clock_scale if self.opts.clock_scale > 0 else frame.ts
            if self.scene.update(img, media_t):
                # the view moved: zones no longer match the picture. Report the cars as they were
                # (hidden, not gone) so modules neither free spaces nor count time on wrong boxes.
                tracks = [t for t in self.tracker.active_tracks()]
                self.timings = {"detect_ms": 0.0, "track_ms": 0.0, "plates_ms": 0.0, "attrs_ms": 0.0,
                                "total_ms": (time.perf_counter() - t0) * 1000}
                return TrackUpdate(frame=frame, tracks=tracks, ended=[])
        roi = roi_for(zones, (W, H), self.opts.roi_pad_frac, self.opts.roi_max_frac,
                      self.opts.boundary_pad_frac if self.opts.boundary else self.opts.roi_pad_frac) if self.opts.roi else None
        self.last_roi = roi
        region = img if roi is None else img[roi[1]:roi[3], roi[0]:roi[2]]
        size = self.opts.infer_size
        ox, oy = (roi[0], roi[1]) if roi is not None else (0, 0)
        if size == 640 and self.opts.hires_size > 640 and max(region.shape[:2]) >= self.opts.hires_min_side:
            # shrink to the detection size first, so the contrast boost works on ~1/5 of the pixels
            size = self.opts.hires_size
            k = size / max(region.shape[:2])
            small = boost_contrast(cv2.resize(region, None, fx=k, fy=k, interpolation=cv2.INTER_AREA))
            dets = [Detection((ox + b[0] / k, oy + b[1] / k, min(W, ox + b[2] / k), min(H, oy + b[3] / k)), d.cls, d.conf)
                    for d in self.detector.detect(small, size=size) for b in (d.bbox,)]
        elif roi is not None:
            dets = self.detector.detect(region, size=size, offset=(ox, oy), clip=(W, H))
        else:
            dets = self.detector.detect(region, size=size)
        dets = [d for d in dets if plausible(d, (W, H))]
        if self.opts.boundary:
            polys = boundary_polys(zones)
            if polys:
                # hysteresis: a car already being tracked keeps a wider margin at the edge, so a
                # parked car whose anchor sits on the boundary line does not flicker in and out
                known = [t.bbox for t in self.tracker.active_tracks()]
                tol = self.opts.boundary_tol_frac * max(W, H)
                wide = tol * self.opts.boundary_keep_frac
                dets = [d for d in dets
                        if in_boundary(((d.bbox[0] + d.bbox[2]) / 2, d.bbox[3]), polys,
                                       wide if any(_iou(d.bbox, b) > 0.5 for b in known) else tol)]
        dets = merge_duplicates(dets)
        t1 = time.perf_counter()
        tracks, ended = self.tracker.update(frame, dets, clock_scale=self.opts.clock_scale)
        t2 = time.perf_counter()
        if self.opts.plates:
            self._plates_step(img, tracks, ended, frame.ts)
        t3 = time.perf_counter()
        if self.attrs is not None:
            self.attrs.process(img, [t for t in tracks if t.last_ts == frame.ts])
            self.attrs.finish_ended(ended)
        t4 = time.perf_counter()
        self.timings = {"detect_ms": (t1 - t0) * 1000, "track_ms": (t2 - t1) * 1000,
                        "plates_ms": (t3 - t2) * 1000, "attrs_ms": (t4 - t3) * 1000, "total_ms": (t4 - t0) * 1000}
        return TrackUpdate(frame=frame, tracks=tracks, ended=ended)

    def _plates_step(self, img, tracks: list, ended: list, ts: float) -> None:
        """One sampled plate read per `plate_every_k` frames, cut from the native-resolution frame."""
        if self.plates is None:
            from engine.plates import PlateReader, PlateSampler

            self.plates = PlateSampler(self.plate_reader or PlateReader.shared(), every_k=self.opts.plate_every_k)
        sampler = self.plates
        reacq = [t.track_id for t in tracks if t.track_id in self.tracker.reacquired]
        if reacq:            # found again after a long gap: maybe another car on the same spot
            sampler.forget(reacq)
            for t in tracks:
                if t.track_id in self.tracker.reacquired:
                    t.plate = None
        if ended:
            sampler.forget([t.track_id for t in ended])
        try:
            sampler.process(img, tracks, [t for t in tracks if t.last_ts == ts])
        except Exception:
            log.exception("Plate read failed on camera %s", self.camera_id)

    def reset(self) -> list:
        if self.plates is not None:
            self.plates.forget(list(self.plates.voters) + list(self.plates.last_try))
        return self.tracker.reset()
