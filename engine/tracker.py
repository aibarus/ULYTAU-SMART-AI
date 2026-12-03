"""Per-camera tracking: ByteTrack (Roboflow `trackers`, the successor of supervision's ByteTrack)
plus our own motion state per track (smoothed speed, stationarity with hysteresis).

Speed convention: `Track.speed_px_s` is the smoothed centroid speed expressed in pixels per
second *for a box 100 px tall* (px/s * 100 / box_height). It is distance-invariant, so one
"stationary" threshold works for near and far cars. 1 box-height per second == 100.
"""
from __future__ import annotations

import logging
import math
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from engine.detector import merge_duplicates
from engine.types import Detection, Frame, Track, VehicleClass

log = logging.getLogger(__name__)

REF_BOX_H = 100.0
_CLASSES = [VehicleClass.car, VehicleClass.truck, VehicleClass.bus, VehicleClass.motorcycle]
_CLS_INDEX = {c: i for i, c in enumerate(_CLASSES)}


@dataclass
class MotionParams:
    window_s: float = 1.0          # displacement window for the raw speed (cancels box jitter)
    tau_s: float = 0.6             # EMA time constant for the smoothed speed
    still_speed: float = 8.0       # normalised speed below which the car counts as still
    move_speed: float = 25.0       # normalised speed above which a still car counts as moving again
    enter_s: float = 1.5           # must stay below still_speed this long to become stationary
    exit_s: float = 0.8            # must stay above move_speed this long to stop being stationary
    drift_frac: float = 0.6        # or: drifted this many box heights from where it stopped


@dataclass
class MotionState:
    """Pure stationarity state machine, driven by (media_t, bbox). Testable without a detector.

    `t` is media time (seconds of real motion); `ts` is the reported clock (may be scaled).
    """
    p: MotionParams = field(default_factory=MotionParams)
    speed: float = 0.0
    stationary_since: float | None = None
    _hist: deque = field(default_factory=lambda: deque(maxlen=64))
    _last_t: float | None = None
    _below_since: tuple[float, float] | None = None   # (media_t, ts) when speed first fell below still_speed
    _above_since: float | None = None
    _stop_anchor: tuple[float, float, float] | None = None  # cx, cy, h where it stopped

    def update(self, t: float, ts: float, bbox: tuple[float, float, float, float]) -> None:
        x1, y1, x2, y2 = bbox
        cx, cy, h = (x1 + x2) / 2, (y1 + y2) / 2, max(1.0, y2 - y1)
        self._hist.append((t, cx, cy, h))
        while len(self._hist) > 2 and t - self._hist[1][0] >= self.p.window_s:
            self._hist.popleft()
        t0, x0, y0, h0 = self._hist[0]
        dt = t - t0
        if dt > 1e-6:
            hm = (h + h0) / 2
            raw = math.hypot(cx - x0, cy - y0) / dt * REF_BOX_H / hm
            step = t - self._last_t if self._last_t is not None else dt
            a = 1.0 - math.exp(-max(step, 1e-3) / self.p.tau_s)
            self.speed = self.speed + a * (raw - self.speed) if self._last_t is not None else raw
        self._last_t = t

        if self.stationary_since is None:
            if self.speed < self.p.still_speed:
                if self._below_since is None:
                    self._below_since = (t, ts)
                if t - self._below_since[0] >= self.p.enter_s:
                    self.stationary_since = self._below_since[1]
                    self._stop_anchor = (cx, cy, h)
                    self._above_since = None
            else:
                self._below_since = None
        else:
            drift = 0.0
            if self._stop_anchor is not None:
                ax, ay, ah = self._stop_anchor
                drift = math.hypot(cx - ax, cy - ay) / max(ah, 1.0)
            if self.speed > self.p.move_speed:
                if self._above_since is None:
                    self._above_since = t
                moving = t - self._above_since >= self.p.exit_s
            else:
                self._above_since = None
                moving = False
            if moving or drift > self.p.drift_frac:
                self.stationary_since = None
                self._below_since = None
                self._above_since = None
                self._stop_anchor = None


@dataclass
class _TrackState:
    track: Track
    motion: MotionState
    last_seen_t: float = 0.0       # media time of the last real detection
    missed: int = 0
    best_crop_score: float = -1.0
    # provisional split-off id (see CameraTracker.update): the parked track it was split from, its
    # birth time, how many of its frames sat away from that track's box, and its IoU history with it
    split_pending: bool = False    # a box was split off it and nothing has come back to it since
    gap_n: int = 0                 # frames since then with no detection overlapping it
    parent: int | None = None
    born_t: float = 0.0
    far_n: int = 0
    ious: list = field(default_factory=list)


def _iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


class CameraTracker:
    """One per camera. `update(frame, detections)` → (active tracks, ended tracks).

    Track lifetime is measured in media seconds, not frames: the scheduler may process a camera at
    8 fps while cars move and at 1 fps (or slower under the CPU budget) while the scene is idle, and
    a camera can go offline for minutes. ByteTrack itself runs in fixed-step mode (its Kalman filter
    is tuned per frame; time-scaled steps over-extrapolate one jittery box), and its lost-track
    budget is converted from seconds to frames using the measured processing interval.
    """

    # a lost track whose box overlaps a new ByteTrack id this much is the same car (id churn)
    ADOPT_IOU = 0.3
    # a stationary track whose next box overlaps its last one less than this has been grabbed by
    # another object (a car driving past in front of it): keep the parked car where it stands
    STEAL_IOU = 0.3
    # a parked track that was not seen last frame only takes a box back when it sits on its parked
    # box this well (parked cars do not move; a neighbour pulling in beside it overlaps 0.4-0.67)
    REACQ_IOU = 0.7
    # ...or when the box is a shrunken view of the car: mostly inside the parked box and not tiny
    PARTIAL_INSIDE = 0.9
    PARTIAL_AREA = 0.45
    INFLATED_AREA = 1.5
    INFLATED_CONF = 0.6
    # a split-off id stays provisional (hidden, mergeable back into the parked track) until it has
    # spent this many frames and seconds away from the parked box
    PROVISIONAL_FRAMES = 3
    PROVISIONAL_S = 1.0
    # a split parked track with no detection overlapping it for this many frames has left
    GONE_FRAMES = 2
    # ids of boxes split off a stolen track live above any ByteTrack id (those never reach this)
    SPLIT_BASE = 900_000
    # confidence a detection needs to START a track, per class (COCO truck/bus fire on foliage and
    # shadows far more often than car does). A weaker box may only continue a track that already
    # exists (a lost one included): its box overlaps that track's last box by CONTINUE_IOU.
    SPAWN_CONF = {VehicleClass.car: 0.4, VehicleClass.motorcycle: 0.45, VehicleClass.truck: 0.5, VehicleClass.bus: 0.5}
    CONTINUE_IOU = 0.2

    def __init__(self, camera_id: int, lost_s: float = 4.0, motion: MotionParams | None = None,
                 min_conf: float = 0.25, spawn_conf: float = 0.35, parked_lost_s: float = 30.0,
                 reset_gap_s: float = 60.0):
        self.camera_id = camera_id
        self.lost_s = float(lost_s)
        # a stationary car that vanishes is almost always hidden (bus, truck, pedestrians, a detection
        # dip), not gone: keep it much longer so its parking/violation time is not restarted
        self.parked_lost_s = max(float(parked_lost_s), self.lost_s)
        self.reset_gap_s = max(float(reset_gap_s), self.parked_lost_s)
        self._dt_ema: float | None = None   # typical media seconds between processed frames
        self.motion_params = motion or MotionParams()
        self.min_conf = min_conf
        self.spawn_conf = spawn_conf
        self._states: dict[int, _TrackState] = {}
        self._alias: dict[int, int] = {}      # ByteTrack id → our track id (after adopting a lost track)
        self._bt = None
        self._id_base = 0
        self._split_seq = 0            # ids for detections split off a stolen stationary track
        self._last_t: float | None = None
        # ids of tracks found again this frame after being hidden for ≥ lost_s: possibly a different
        # car standing exactly where the old one stood, so identity (the plate) must be re-checked
        self.reacquired: list[int] = []
        self._reset_bt()

    def _reset_bt(self) -> None:
        from trackers import ByteTrackTracker

        # the frame budget is set before every update (see update()): ByteTrack keeps every lost track
        # as long as the parked lifetime; we end moving tracks sooner ourselves and drop them there.
        self._bt = ByteTrackTracker(lost_track_buffer=30, frame_rate=30.0,
                                    track_activation_threshold=self.spawn_conf, minimum_consecutive_frames=2,
                                    minimum_iou_threshold=0.1, high_conf_det_threshold=self.spawn_conf)
        self._alias.clear()
        self._last_t = None
        self._dt_ema = None

    def life_s(self, parked: bool = False) -> float:
        """How long a lost track survives: `lost_s` (`parked_lost_s` for a stationary car), stretched
        when the camera is processed slowly (idle fps, CPU budget) so it gets a few frames to be found again."""
        dt = self._dt_ema or 0.0
        base = self.parked_lost_s if parked else self.lost_s
        return min(self.reset_gap_s, max(base, 2.5 * dt))

    def reset(self) -> list[Track]:
        ended = [s.track for s in self._states.values()]
        self._states.clear()
        # ByteTrack restarts its ids at 0; offset them so ids stay unique per camera
        self._id_base += 1_000_000
        self._reset_bt()
        return ended

    def _same_spot(self, st: _TrackState, bbox, conf: float = 1.0) -> int:
        """Does `bbox` belong to the parked track `st`? 1 yes, 2 yes but only a partial view of the
        car (its box must not be replaced), 0 no."""
        pb = st.track.bbox
        iou = _iou(pb, bbox)
        if st.missed == 0:                       # seen last frame: only a jump away is a different car
            if iou < self.STEAL_IOU:
                return 0
            # a weak box much bigger than the parked car is two neighbours merged into one box: the
            # car is there, but that box is not its box
            a_det = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])
            a_pb = max(1e-6, (pb[2] - pb[0]) * (pb[3] - pb[1]))
            return 2 if (a_det / a_pb > self.INFLATED_AREA and conf < self.INFLATED_CONF) else 1
        if iou >= self.REACQ_IOU:
            return 1
        ix = max(0.0, min(pb[2], bbox[2]) - max(pb[0], bbox[0]))
        iy = max(0.0, min(pb[3], bbox[3]) - max(pb[1], bbox[1]))
        a_det = max(1e-6, (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]))
        a_pb = max(1e-6, (pb[2] - pb[0]) * (pb[3] - pb[1]))
        if ix * iy / a_det >= self.PARTIAL_INSIDE and a_det / a_pb >= self.PARTIAL_AREA:
            return 2
        return 0

    def _adopt(self, bt_tid: int, bbox, seen: set[int]) -> int:
        """Map a fresh ByteTrack id onto one of our lost tracks at the same place, else a new id.
        `seen` holds every track already claimed this frame, including those whose own ByteTrack
        id appears later in this frame's output."""
        best, best_iou = None, self.ADOPT_IOU
        for tid, st in self._states.items():
            if tid in seen or st.missed == 0:
                continue
            iou = _iou(st.track.bbox, bbox)
            # a parked car is only taken over by a box that really sits on it (see REACQ_IOU)
            if st.track.stationary_since is not None:
                iou = iou if self._same_spot(st, bbox) else 0.0
            if iou >= best_iou:
                best, best_iou = tid, iou
        tid = best if best is not None else bt_tid + self._id_base
        self._alias[bt_tid] = tid
        return tid

    def update(self, frame: Frame, dets: list[Detection], clock_scale: float = 1.0) -> tuple[list[Track], list[Track]]:
        import supervision as sv

        media_t = frame.ts / clock_scale if clock_scale > 0 else frame.ts
        ended: list[Track] = []
        split_now: set[int] = set()
        ended_silent: list[Track] = []
        self.reacquired = []
        if self._last_t is not None and media_t < self._last_t:
            # the clock went backwards (camera restarted a file, system clock change): start over
            ended.extend(self.reset())
        elif self._last_t is not None and media_t - self._last_t > self.reset_gap_s:
            # a long gap (camera offline, disabled, file restarted): nothing carries over, otherwise a
            # different car at the same spot inherits the old id and its parking time
            ended.extend(self.reset())
        elif self._last_t is not None:
            dt = media_t - self._last_t
            self._dt_ema = dt if self._dt_ema is None else self._dt_ema * 0.7 + dt * 0.3
        self._last_t = media_t
        dt = self._dt_ema if self._dt_ema and self._dt_ema > 1e-3 else 0.125
        self._bt.maximum_frames_without_update = max(2, math.ceil(self.life_s(parked=True) / dt) + 1)

        dets = merge_duplicates([d for d in dets if d.conf >= self.min_conf])
        dets = self._gate_spawn(dets)
        if dets:
            sd = sv.Detections(xyxy=np.array([d.bbox for d in dets], dtype=np.float32),
                               confidence=np.array([d.conf for d in dets], dtype=np.float32),
                               class_id=np.array([_CLS_INDEX[d.cls] for d in dets], dtype=int))
        else:
            sd = sv.Detections.empty()
        out = self._bt.update(sd)

        seen: set[int] = set()
        active: list[Track] = []
        ids = out.tracker_id if out.tracker_id is not None else []
        # tracks that get their own detection this frame must not be handed to a fresh id first
        claimed = {self._alias[int(r)] for r in ids if int(r) in self._alias}
        for i, raw in enumerate(ids):
            if int(raw) < 0:
                continue
            bbox = tuple(float(v) for v in out.xyxy[i])
            tid = self._alias.get(int(raw))
            if tid is None:
                tid = self._adopt(int(raw), bbox, seen | claimed)
            st = self._states.get(tid)
            partial = False
            if st is not None and st.track.stationary_since is not None:
                same = self._same_spot(st, bbox, float(out.confidence[i]) if out.confidence is not None else 1.0)
                if same == 0:
                    # ByteTrack matched a parked car's track to a box that is not on it (a car driving
                    # past, a neighbour pulling in, a one-frame dip of the car itself): that box gets
                    # its own provisional id; the parked track goes on as a hidden track. If the box
                    # lands back on the parked box within a frame or two it is merged back (below).
                    self._split_seq += 1
                    parent = tid
                    split_now.add(parent)
                    self._states[parent].split_pending = True
                    tid = self._id_base + self.SPLIT_BASE + self._split_seq
                    self._alias[int(raw)] = tid
                    st = _TrackState(Track(camera_id=self.camera_id, track_id=tid, bbox=bbox, cls=VehicleClass.car,
                                           conf=1.0, first_ts=frame.ts, last_ts=frame.ts, speed_px_s=0.0,
                                           stationary_since=None),
                                     MotionState(self.motion_params), parent=parent, born_t=media_t, far_n=1,
                                     ious=[_iou(self._states[parent].track.bbox, bbox)])
                    self._states[tid] = st
                else:
                    partial = same == 2
            elif st is not None and st.parent is not None:
                par = self._states.get(st.parent)
                if par is None:
                    st.parent = None
                else:
                    iou = _iou(par.track.bbox, bbox)
                    st.ious.append(iou)
                    st.far_n += iou < self.REACQ_IOU
                    if st.far_n >= self.PROVISIONAL_FRAMES and media_t - st.born_t >= self.PROVISIONAL_S:
                        st.parent = None                      # really another car: stop tracking the link
                    elif iou >= self.REACQ_IOU and st.parent not in seen and st.parent not in claimed:
                        # the split box is back on the parked car: it was the same car. Forget the split
                        # id without a trace and carry on with the parked track.
                        del self._states[tid]
                        self._alias[int(raw)] = tid = st.parent
                        st = par
            if tid in seen:
                continue
            cls = _CLASSES[int(out.class_id[i])] if out.class_id is not None else VehicleClass.car
            conf = float(out.confidence[i]) if out.confidence is not None else 1.0
            st = self._states.get(tid)
            if st is None:
                tr = Track(camera_id=self.camera_id, track_id=tid, bbox=bbox, cls=cls, conf=conf,
                           first_ts=frame.ts, last_ts=frame.ts, speed_px_s=0.0, stationary_since=None)
                st = _TrackState(tr, MotionState(self.motion_params))
                self._states[tid] = st
            tr = st.track
            if partial:
                # a shrunken view of the parked car: it is there, but its box is not the car's
                st.missed = 0
                st.last_seen_t = media_t
                tr.last_ts = frame.ts
                seen.add(tid)
                active.append(tr)
                continue
            tr.bbox, tr.conf, tr.last_ts = bbox, conf, frame.ts
            # class: keep the first confident class, let a much stronger detection override it
            if cls != tr.cls and conf > 0.6:
                tr.cls = cls
            if st.missed > 0 and media_t - st.last_seen_t >= self.lost_s:
                self.reacquired.append(tid)
            st.motion.update(media_t, frame.ts, bbox)
            tr.speed_px_s = round(st.motion.speed, 2)
            tr.stationary_since = st.motion.stationary_since
            st.missed = 0
            st.last_seen_t = media_t
            seen.add(tid)
            if st.parent is None:
                active.append(tr)          # a provisional split-off id is not reported yet

        # a parked track that was split from a box that jumped away and has nothing overlapping its box
        # for two frames in a row has left (it is not hidden behind anything that is still detected).
        # End it now instead of keeping a stationary ghost for parked_lost_s.
        for tid in list(self._states):
            st = self._states[tid]
            if not st.split_pending or tid in split_now:
                continue
            if tid in seen:
                st.split_pending, st.gap_n = False, 0
            elif any(_iou(st.track.bbox, d.bbox) > 0.05 for d in dets):
                st.gap_n = 0
            else:
                st.gap_n += 1
                if st.gap_n >= self.GONE_FRAMES:
                    ended.append(self._states.pop(tid).track)
        for tid in list(self._states):
            if tid in seen:
                continue
            st = self._states[tid]
            st.missed += 1
            if media_t - st.last_seen_t > self.life_s(parked=st.track.stationary_since is not None):
                if st.parent is None:
                    ended.append(st.track)
                else:
                    ended_silent.append(st.track)       # never reported: no trace
                del self._states[tid]
            elif st.parent is not None:
                continue
            else:
                # briefly occluded: keep reporting it at its last box so zone/space state stays stable
                # (track.last_ts stays at the last real sighting, so consumers can tell)
                active.append(st.track)
        if ended or ended_silent:
            self._drop_bt(ended + ended_silent)
        return active, ended

    def _gate_spawn(self, dets: list[Detection]) -> list[Detection]:
        """Drop weak boxes (below their class's spawn confidence) that do not sit on an existing track."""
        out = []
        for d in dets:
            need = max(self.spawn_conf, self.SPAWN_CONF.get(d.cls, self.spawn_conf))
            if d.conf >= need or any(_iou(st.track.bbox, d.bbox) >= self.CONTINUE_IOU for st in self._states.values()):
                out.append(d)
        return out

    def _drop_bt(self, ended: list[Track]) -> None:
        """Forget ended tracks inside ByteTrack too. It keeps every lost track for the parked
        lifetime; a moving car's Kalman prediction would drift for that long and steal the
        detection of whatever car it lands on."""
        gone = {t.track_id for t in ended}
        bt_ids = {k for k, v in self._alias.items() if v in gone}
        # a track's own ByteTrack id, unless that id was later adopted onto another of our tracks
        bt_ids |= {x for x in (tid - self._id_base for tid in gone)
                   if 0 <= x < self.SPLIT_BASE and self._alias.get(x, -1) in (-1, *gone)}
        self._alias = {k: v for k, v in self._alias.items() if v not in gone}
        self._bt.tracks = [t for t in self._bt.tracks if int(t.tracker_id) not in bt_ids]

    def active_tracks(self) -> list[Track]:
        """Tracks currently alive (seen or briefly hidden), without advancing time."""
        return [st.track for st in self._states.values() if getattr(st, "parent", None) is None]

    def crop_score(self, track_id: int) -> float:
        st = self._states.get(track_id)
        return st.best_crop_score if st else -1.0

    def set_crop_score(self, track_id: int, score: float) -> None:
        st = self._states.get(track_id)
        if st:
            st.best_crop_score = score
