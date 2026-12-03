"""Yellow Line Guard: timers per (camera, zone, track) on yellow markings 1.4 / 1.10 / 1.17.

Lifecycle of one record: idle → in_zone → counting ⇄ paused → violation → ended.
- in_zone: the track's anchor is inside the polygon but the car is moving.
- counting: the car is stationary (Track.stationary_since); elapsed time grows.
- paused: the zone is congested, so elapsed time is frozen.
- violation: elapsed passed the limit; a pending violation row exists.
- ended: the car moved for more than JITTER_S, or it left the zone / its track ended and no
  new track took its place within yl.reid_window_s (default 30 s). A new track that becomes
  stationary where the old box stood (IoU ≥ 0.5, or anchor within half a box height) continues
  the old record: same start time, same violation (unless the new car clearly looks different:
  colour / body from Track.attrs). A short wobble (moving or stepping out of the polygon for ≤ JITTER_S) keeps
  the record and its timer as they were.

Events: zone_enter and stationary when a car first stops in the zone (cars driving through
stay silent), violation_candidate at the limit, zone_exit when such a record ends.
Snapshots: violation_start when counting starts, violation at the limit, zone_exit when a
violation ends.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, replace

from fastapi import APIRouter
from sqlmodel import Session, select

from engine.types import Event, Track, TrackUpdate, Zone
from modules.common.geometry import point_in_polygon
from modules.common import appearance as ap
from modules.common import plates as pl
from modules.common.runtime import Settings, clock_scale, get_engine

from . import rules
from .models import YLViolation


@dataclass
class _Rec:
    camera_id: int
    zone_id: int
    track_id: int
    zone_kind: str
    entered_ts: float
    last_ts: float
    last_in_ts: float
    state: str = "in_zone"
    count_start: float | None = None
    elapsed: float = 0.0
    moving_since: float | None = None
    limit_s: float = 0.0
    violation_id: int | None = None
    start_snapshot: int | None = None
    sig: "ap.Sig | None" = None      # how the car looks (cls, body, colour), for identity checks
    category: str | None = None        # set by an operator on the violation (taxi, ...)
    exempt: bool = False
    announced: bool = False
    bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    stop_bbox: tuple[float, float, float, float] | None = None   # where the car stood while counting
    orphaned_ts: float | None = None
    drove_off: bool = False            # orphan whose car was seen moving away / leaving the zone
    track_seen_ts: float = 0.0         # last time the record's own track id was seen (orphans)
    adopted_from: "_Rec | None" = None  # the orphan this record took over (kept while identity is verified)
    adopted_ts: float = 0.0
    plate: str | None = None           # best plate read of the car (normalised), None until one is read
    plate_conf: float = 0.0
    bus_frames: int = 0                # frames the car was classified as a bus (1.17 exemption)

# how long after an adoption a clearly different look splits the continued record again
ADOPT_VERIFY_S = 20.0


class YellowLineModule:
    name = "yellow_line"
    zone_kinds = rules.YELLOW_KINDS

    def __init__(self) -> None:
        self.services = None
        self.engine = None
        self.settings: Settings | None = None
        self._lock = threading.RLock()
        self._recs: dict[tuple[int, int, int], _Rec] = {}
        # counting/violation records whose track vanished; a new track at the same box within
        # yl.reid_window_s takes them over (tracker id churn), otherwise they end
        self._orphans: list[_Rec] = []
        self._live: dict[int, Track] = {}
        self._router: APIRouter | None = None

    # ------------------------------------------------------------------ protocol
    def start(self, services) -> None:
        self.services = services
        self.settings = Settings(services)
        self.engine = get_engine(services, [YLViolation])
        self._scale = clock_scale(services)

    def router(self) -> APIRouter:
        if self._router is None:
            from .router import build_router
            self._router = build_router(self)
        return self._router

    def on_tick(self, now: float) -> None:
        return None

    def protected_snapshot_ids(self) -> set[int]:
        """Snapshots that evidence a violation: retention (`Runtime.prune`) must never delete them."""
        out: set[int] = set()
        if self.engine is None:
            return out
        with Session(self.engine) as s:
            for raw, end in s.exec(select(YLViolation.snapshot_ids_json, YLViolation.end_snapshot_id)).all():
                try:
                    out.update(int(i) for i in json.loads(raw or "[]"))
                except (ValueError, TypeError):
                    pass
                if end:
                    out.add(int(end))
        return out

    def camera_removed(self, camera_id: int) -> None:
        """The camera is gone: its violations stay in the history, but are closed (nothing can end them later)."""
        with self._lock:
            now = self.services.now() if self.services is not None else time.time()
            for key in [k for k in self._recs if k[0] == camera_id]:
                self._recs.pop(key, None)
            self._orphans = [o for o in self._orphans if o.camera_id != camera_id]
            with Session(self.engine) as s:
                for v in s.exec(select(YLViolation).where(YLViolation.camera_id == camera_id,
                                                          YLViolation.ended_ts == None)).all():  # noqa: E711
                    v.ended_ts = max(now, v.flagged_ts)
                    v.duration_s = max(0.0, v.ended_ts - v.started_ts)
                    s.add(v)
                s.commit()

    def live_state(self, camera_id: int | None) -> dict:
        with self._lock:
            items = [
                {"camera_id": r.camera_id, "zone_id": r.zone_id, "track_id": r.track_id,
                 "elapsed_s": round(r.elapsed, 1), "limit_s": r.limit_s, "state": r.state,
                 "plate": r.plate, "violation_id": r.violation_id}
                for r in self._recs.values()
                if r.state in ("counting", "paused", "violation") and not r.exempt
                and not rules.category_exempt(r.zone_kind, r.category)
                and (camera_id is None or r.camera_id == camera_id)
            ]
        out = {"items": items, "timers": items}
        if camera_id is not None:
            out["camera_id"] = camera_id
        return out

    # ------------------------------------------------------------------ helpers
    def setting(self, key: str, default=None):
        return self.settings.get(key, default) if self.settings else default

    def set_category(self, vid: int, category: str | None) -> dict | None:
        """Operator sets the violation's category (taxi, route, ...). Returns the DTO, None if unknown."""
        with self._lock, Session(self.engine) as s:
            v = s.get(YLViolation, vid)
            if v is None:
                return None
            v.category = category or None
            s.add(v)
            s.commit()
            s.refresh(v)
            for rec in list(self._recs.values()) + self._orphans:
                if rec.violation_id == vid:
                    rec.category = v.category
            return v.dto()

    def _emit(self, type_: str, update: TrackUpdate, zone: Zone, track: Track | None, rec: _Rec,
              data: dict | None = None, snaps: list[int] | None = None) -> None:
        try:
            self.services.emit(Event(
                type=type_, camera_id=update.frame.camera_id, ts=update.frame.ts, module="yellow_line",
                zone_id=zone.id, track_id=rec.track_id,
                attrs=track.attrs if track else None, data=data or {}, snapshot_ids=snaps or [],
            ))
        except Exception:
            pass

    def _snap(self, update: TrackUpdate, track: Track | None, zone: Zone, reason: str) -> int | None:
        try:
            return self.services.snapshot(update, track, zone, reason)
        except Exception:
            return None

    def _plate_min_conf(self) -> float:
        try:
            return float(self.setting("yl.plate_min_conf", rules.PLATE_MIN_CONF))
        except (TypeError, ValueError):
            return rules.PLATE_MIN_CONF

    def _same_car_gap(self) -> float:
        try:
            return float(self.setting("yl.same_car_gap_s", rules.SAME_CAR_GAP_S))
        except (TypeError, ValueError):
            return rules.SAME_CAR_GAP_S

    def _sure_plate(self, plate: str | None, conf: float) -> bool:
        """A plate read good enough to decide something (repeat fine, identity)."""
        return pl.is_known(plate) and float(conf or 0.0) >= self._plate_min_conf()

    def is_repeat(self, s: Session, v: YLViolation) -> bool:
        """КоАП 597: a second offence within a year. Only for a confident plate read; the earlier
        violation must not be rejected and must belong to an earlier stop (flagged at least
        yl.same_car_gap_s before this stop began)."""
        if not self._sure_plate(v.plate, v.plate_conf):
            return False
        q = select(YLViolation.id).where(
            YLViolation.plate == v.plate, YLViolation.status != "rejected",
            YLViolation.flagged_ts >= v.flagged_ts - rules.REPEAT_WINDOW_S,
            YLViolation.flagged_ts < v.started_ts - self._same_car_gap(),
        )
        if v.id is not None:
            q = q.where(YLViolation.id != v.id)
        return s.exec(q.limit(1)).first() is not None

    def apply_fine(self, s: Session, v: YLViolation) -> None:
        """5 MRP, 10 MRP for a repeat (docs/rules-kz.md); MRP in ₸ from settings.mrp_kzt."""
        v.repeat = self.is_repeat(s, v)
        try:
            mrp_kzt = int(self.setting("mrp_kzt", 4325))
        except (TypeError, ValueError):
            mrp_kzt = 4325
        v.fine_mrp, v.fine_kzt = rules.fine_for(v.repeat, mrp_kzt)

    def _note_plate(self, rec: _Rec, t: Track) -> None:
        """Keep the most confident plate read of the car on its record (and on its violation)."""
        text, conf = pl.read_of(t)
        if text is None or (rec.plate is not None and conf <= rec.plate_conf):
            return
        rec.plate, rec.plate_conf = text, conf
        if rec.violation_id is not None:
            self._update_violation_plate(rec)

    def _update_violation_plate(self, rec: _Rec) -> None:
        with Session(self.engine) as s:
            v = s.get(YLViolation, rec.violation_id)
            if v is None or v.plate_manual or (pl.is_known(v.plate) and v.plate_conf >= rec.plate_conf):
                return
            v.plate, v.plate_conf = rec.plate, rec.plate_conf
            if v.status == "pending":
                self.apply_fine(s, v)
            s.add(v)
            s.commit()

    def _plates_contradict(self, a: str | None, a_conf: float, b: str | None, b_conf: float) -> bool:
        """Two confident reads that are clearly different plates: two different cars."""
        return self._sure_plate(a, a_conf) and self._sure_plate(b, b_conf) and pl.contradicts(a, b)

    # ------------------------------------------------------------------ frames
    def on_update(self, update: TrackUpdate) -> None:
        if self.services is None:
            return
        cam = update.frame.camera_id
        ts = update.frame.ts
        try:
            all_zones = list(self.services.zones(cam))
        except Exception:
            all_zones = []
        zones = [z for z in all_zones if z.kind in rules.YELLOW_KINDS]
        # a car standing in a paid parking space drawn over a yellow zone is parked legitimately
        spaces = [z.polygon for z in all_zones if z.kind == "space"] \
            if self.setting("yl.space_exempt", True) else []
        pct = float(self.setting("yl.congestion_pct", 60))
        window = float(self.setting("yl.reid_window_s", rules.REID_WINDOW_S)) * self._scale
        jitter = rules.JITTER_S * self._scale
        with self._lock:
            live = {t.track_id: t for t in update.tracks}
            self._live = live
            by_zone = {z.id: z for z in zones}
            plan = []
            seen: set[tuple[int, int, int]] = set()
            for zone in zones:
                inside = [t for t in update.tracks if point_in_polygon(t.anchor, zone.polygon)]
                members = [t for t in inside
                           if not any(point_in_polygon(t.anchor, sp) for sp in spaces)]
                # congestion: the cars in the zone, plus those in its traffic lane when one is drawn
                lane = rules.lane_polygon(zone)
                crowd = inside + ([t for t in update.tracks if t not in inside
                                   and point_in_polygon(t.anchor, lane)] if lane else [])
                n_still = sum(1 for t in crowd if t.stationary_since is not None)
                congested = rules.is_congested(len(crowd), n_still, pct)
                plan.append((zone, members, congested, rules.limit_for(zone, self.setting)))
                seen.update((cam, zone.id, t.track_id) for t in members)
            # records whose track is gone or out of the zone: orphan the timed ones first, so a
            # replacement track in this very frame can already take them over
            ended_ids = {t.track_id for t in update.ended}
            for o in self._orphans:     # an orphan's own track still alive: it has not been replaced
                if o.camera_id == cam and o.track_id in live:
                    o.track_seen_ts = ts
            for key in [k for k in self._recs if k[0] == cam and k not in seen]:
                rec = self._recs[key]
                zone = by_zone.get(rec.zone_id)
                gone = rec.track_id in ended_ids or zone is None
                if gone or ts - rec.last_in_ts > jitter:
                    if zone is not None and rec.count_start is not None and window > 0:
                        del self._recs[key]
                        # the re-id window runs from when the track ended: a parked track that was only
                        # hidden (bus, flicker) stays alive in the tracker for a while before it ends
                        rec.orphaned_ts = ts if gone else rec.last_in_ts
                        rec.track_seen_ts = rec.last_ts
                        lt = live.get(rec.track_id)
                        last_box = tuple(lt.bbox) if lt is not None else rec.bbox
                        if rec.stop_bbox is not None:
                            # seen moving away, or its box is no longer where the car stood
                            rec.drove_off = rec.moving_since is not None or not rules.same_spot(
                                rec.stop_bbox, last_box)[0]
                            rec.bbox = rec.stop_bbox
                        self._orphans.append(rec)
                        continue
                    track = live.get(rec.track_id) or next(
                        (t for t in update.ended if t.track_id == rec.track_id), None)
                    self._finish(update, zone, track, rec, rec.last_in_ts)
            self._expire_orphans(update, by_zone, cam, ts, window)
            for zone, members, congested, limit in plan:
                for t in members:
                    self._step(update, zone, t, (cam, zone.id, t.track_id), ts, congested, limit, window, jitter)
            self._expire_orphans(update, by_zone, cam, ts, window)

    def _expire_orphans(self, update: TrackUpdate, by_zone: dict, cam: int, ts: float, window: float) -> None:
        for rec in [o for o in self._orphans if o.camera_id == cam]:
            zone = by_zone.get(rec.zone_id)
            if zone is None or ts - rec.orphaned_ts > window:
                self._orphans.remove(rec)
                self._finish(update, zone, None, rec, rec.last_in_ts)

    def _may_adopt(self, o: _Rec, rec: _Rec, t: Track, ts: float, churn: float) -> bool:
        if ap.differs(o.sig, ap.signature(t.attrs, t.cls)):
            return False           # clearly another car (colour / body)
        if self._plates_contradict(o.plate, o.plate_conf, *pl.read_of(t)):
            return False           # clearly another car (plate)
        if o.drove_off and t.track_id != o.track_id:
            # the car left: only tracker id churn (a track born still right after the old one was
            # lost) may continue it, never a car that parks there later
            if o.track_id in self._live:
                return False
            if t.first_ts - o.track_seen_ts > churn or (
                    t.stationary_since is not None and t.stationary_since - t.first_ts > churn):
                return False
        return True

    def _adopt(self, rec: _Rec, t: Track, ts: float, window: float, congested: bool,
               churn: float = rules.JITTER_S, update: TrackUpdate | None = None,
               zone: Zone | None = None) -> bool:
        """Continue an orphaned record of the same (camera, zone) if `t` sits where it stood."""
        best, best_score = None, -1.0
        evict: list[_Rec] = []
        for o in self._orphans:
            if (o.camera_id, o.zone_id) != (rec.camera_id, rec.zone_id) or ts - o.orphaned_ts > window:
                continue
            if not self._may_adopt(o, rec, t, ts, churn):
                if o.drove_off and update is not None and rules.same_spot(o.bbox, t.bbox)[0]:
                    evict.append(o)     # its car left and another one stands there: it is over
                continue
            ok, score = rules.same_spot(o.bbox, t.bbox)
            if ok and score > best_score:
                best, best_score = o, score
        for o in evict:
            if o in self._orphans and o is not best:
                self._orphans.remove(o)
                self._finish(update, zone, None, o, o.last_in_ts)
        if best is None:
            return False
        self._orphans.remove(best)
        gap = max(0.0, ts - best.last_ts)
        for f in ("entered_ts", "count_start", "elapsed", "violation_id", "start_snapshot", "announced",
                  "state", "exempt", "category", "bus_frames"):
            setattr(rec, f, getattr(best, f))
        if best.plate is not None and (rec.plate is None or best.plate_conf > rec.plate_conf):
            rec.plate, rec.plate_conf = best.plate, best.plate_conf
        if not congested:
            rec.elapsed += gap
        rec.moving_since = None
        rec.adopted_from, rec.adopted_ts = best, ts
        if not ap.is_known(rec.sig):
            rec.sig = best.sig
        return True

    def _duplicate_of_flagged(self, rec: _Rec, t: Track) -> bool:
        """Another record of this zone already holds an open violation for the car standing here
        (a ghost / duplicate track of the same car): do not flag it a second time."""
        sig = ap.signature(t.attrs, t.cls)
        for o in list(self._recs.values()) + self._orphans:
            if o is rec or o.violation_id is None or (o.camera_id, o.zone_id) != (rec.camera_id, rec.zone_id):
                continue
            if ap.differs(o.sig, sig) or self._plates_contradict(o.plate, o.plate_conf, *pl.read_of(t)):
                continue
            if any(o is x for x in self._recs.values()) and t.last_ts - o.last_in_ts > rules.JITTER_S * self._scale:
                continue        # that car has not been seen here for a while: it is not a twin of this one
            if rules.same_spot(o.stop_bbox or o.bbox, tuple(t.bbox))[0] and not (o.drove_off and o.track_id != t.track_id):
                return True
        return False

    def _unadopt(self, update: TrackUpdate, zone: Zone, rec: _Rec, ad: _Rec, t: Track) -> None:
        """The track that took `ad` over turned out to be a different car (colour / body / plate).
        Close the old record where it ended and let this one count from scratch."""
        rec.violation_id = None         # it belongs to `ad`, which ends now
        self._finish(update, zone, None, ad, ad.last_in_ts)
        rec.plate, rec.plate_conf = pl.read_of(t)
        rec.bus_frames = 0
        rec.adopted_from = None
        rec.entered_ts = rec.last_in_ts
        rec.count_start, rec.elapsed, rec.moving_since = None, 0.0, None
        rec.violation_id, rec.start_snapshot, rec.announced = None, None, False
        rec.state, rec.exempt, rec.stop_bbox = "in_zone", False, None
        rec.category = None

    def _orphan_unseen_twin(self, rec: _Rec, t: Track, ts: float) -> None:
        """A new stationary track at the spot of a timed record that has no fresh member (its track
        id churned while the old record is still inside the jitter window, or it is only reported
        as hidden) takes that record over: park the old one as an orphan so `_adopt` continues it."""
        live = getattr(self, "_live", {})
        for key, o in list(self._recs.items()):
            if key[:2] != (rec.camera_id, rec.zone_id) or o is rec or o.count_start is None:
                continue
            old = live.get(o.track_id)
            seen_ts = min(o.last_in_ts, old.last_ts) if old is not None else o.last_in_ts
            if seen_ts >= ts or not rules.same_spot(o.stop_bbox or o.bbox, t.bbox)[0]:
                continue
            del self._recs[key]
            o.orphaned_ts = o.last_ts = o.last_in_ts = seen_ts
            o.bbox = o.stop_bbox or o.bbox
            self._orphans.append(o)

    def _step(self, update: TrackUpdate, zone: Zone, t: Track, key, ts: float,
              congested: bool, limit: float, window: float = rules.REID_WINDOW_S,
              jitter: float = rules.JITTER_S) -> None:
        rec = self._recs.get(key)
        sig = ap.signature(t.attrs, t.cls)
        if rec is None and t.last_ts != ts:
            return      # a track that is only reported as hidden never starts a record (ghost of a known car)
        if rec is None:
            rec = _Rec(camera_id=key[0], zone_id=zone.id, track_id=t.track_id, zone_kind=zone.kind,
                       entered_ts=ts, last_ts=ts, last_in_ts=ts, sig=sig if ap.is_known(sig) else None)
            self._recs[key] = rec
        visible = t.last_ts == ts
        if visible:
            dt = max(0.0, min(ts - rec.last_ts, window))   # a gap while hidden is credited once it is seen again
            rec.last_ts = ts
            rec.last_in_ts = ts
            rec.bbox = tuple(t.bbox)
        else:
            dt = 0.0     # a hidden track (or a ghost of a car that left) must not run a timer
        rec.limit_s = limit
        if rec.count_start is None and t.stationary_since is not None and visible:
            self._orphan_unseen_twin(rec, t, ts)
        if rec.count_start is None and t.stationary_since is not None and visible and self._orphans:
            if self._adopt(rec, t, ts, window, congested, jitter, update, zone):
                dt = 0.0
        ad = rec.adopted_from
        if ad is not None:
            if ts - rec.adopted_ts > ADOPT_VERIFY_S * self._scale:
                rec.adopted_from = None
            elif ap.differs(ad.sig, sig) or (visible and self._plates_contradict(
                    ad.plate, ad.plate_conf, *pl.read_of(t))):
                self._unadopt(update, zone, rec, ad, t)
        if visible:
            self._note_plate(rec, t)
        if ap.is_known(sig) and not ap.is_known(rec.sig):
            rec.sig = sig

        if visible and str(getattr(t.cls, "value", t.cls)) == "bus":
            rec.bus_frames += 1
        if rec.violation_id is None:
            # a bus stays a bus: one frame of bus/truck flicker must not start a 1.17 timer that
            # then credits the whole stop at once
            rec.exempt = rules.is_exempt(zone.kind, t.cls, rec.category) or (
                zone.kind == "yellow_1_17" and rec.bus_frames >= rules.BUS_FRAMES)
            if rec.exempt:
                rec.state, rec.count_start, rec.elapsed, rec.moving_since = "in_zone", None, 0.0, None
                return

        if t.stationary_since is not None:
            rec.moving_since = None
            rec.stop_bbox = tuple(t.bbox)
            if rec.count_start is None:
                rec.count_start = t.stationary_since
                rec.elapsed = 0.0 if congested else max(0.0, min(ts, t.last_ts) - t.stationary_since)
                rec.state = "counting"
                rec.start_snapshot = self._snap(update, t, zone, "violation_start")
                if not rec.announced:   # passing traffic stays silent; a car that stops is announced
                    rec.announced = True
                    self._emit("zone_enter", update, zone, t, rec, {"zone_kind": zone.kind})
                self._emit("stationary", update, zone, t, rec, {"zone_kind": zone.kind, "limit_s": limit},
                           [rec.start_snapshot] if rec.start_snapshot else [])
            elif not congested:
                rec.elapsed += dt
            if rec.violation_id is None:
                rec.state = "paused" if congested else "counting"
                if rec.elapsed > limit and not self._duplicate_of_flagged(rec, t):
                    self._flag(update, zone, t, rec, ts)
            return

        # moving
        if rec.count_start is None:
            rec.state = "in_zone"
            return
        if not visible:
            return      # no new evidence from a hidden track
        if rec.moving_since is None:
            rec.moving_since = ts
        if ts - rec.moving_since <= jitter:
            if not congested:
                rec.elapsed += dt
            return
        if window > 0:
            # It looks like the car drove off, but on small or partly hidden boxes "stationary" can
            # drop for a few seconds while the car never moved. Park the timed record as an orphan at
            # the spot where the car stood: if this (or any) track stands there again within the
            # re-id window it continues the same timer and violation; otherwise it ends at
            # moving_since as before.
            held = replace(rec, orphaned_ts=rec.moving_since, last_in_ts=rec.moving_since,
                           last_ts=rec.moving_since, bbox=rec.stop_bbox or rec.bbox, moving_since=None,
                           drove_off=not rules.same_spot(rec.stop_bbox or rec.bbox, tuple(t.bbox))[0],
                           track_seen_ts=ts)
            self._orphans.append(held)
            rec.announced = False
        else:
            if rec.violation_id is not None:
                self._close_violation(update, zone, t, rec, rec.moving_since)
        rec.state, rec.count_start, rec.elapsed, rec.moving_since = "in_zone", None, 0.0, None
        rec.violation_id, rec.start_snapshot, rec.stop_bbox = None, None, None

    def _resume_same_car(self, s: Session, rec: _Rec, start_ts: float) -> YLViolation | None:
        """The same plate already has a violation in this zone that is open or ended less than
        yl.same_car_gap_s before this stop began: it is the same stop of the same car (a new track id
        the re-id window could not bridge). Continue that violation instead of fining twice."""
        if not self._sure_plate(rec.plate, rec.plate_conf):
            return None
        since = start_ts - self._same_car_gap()
        rows = s.exec(select(YLViolation).where(
            YLViolation.camera_id == rec.camera_id, YLViolation.zone_id == rec.zone_id,
            YLViolation.status != "rejected", YLViolation.plate != pl.NA,
            (YLViolation.ended_ts == None) | (YLViolation.ended_ts >= since),  # noqa: E711
        ).order_by(YLViolation.flagged_ts.desc())).all()
        for v in rows:
            if pl.same(v.plate, rec.plate) and v.plate_conf >= self._plate_min_conf():
                return v
        return None

    def _flag(self, update: TrackUpdate, zone: Zone, t: Track, rec: _Rec, ts: float) -> None:
        started = rec.count_start if rec.count_start is not None else ts - rec.elapsed
        with Session(self.engine) as s:
            old = self._resume_same_car(s, rec, started)
            if old is not None:
                old.ended_ts, old.end_snapshot_id = None, None
                old.duration_s = max(old.duration_s, ts - old.started_ts)
                s.add(old)
                s.commit()
                rec.violation_id, rec.state = old.id, "violation"
                return
        snap = self._snap(update, t, zone, "violation")
        snaps = [s for s in (rec.start_snapshot, snap) if s]
        attrs = t.attrs
        with Session(self.engine) as s:
            v = YLViolation(
                camera_id=rec.camera_id, zone_id=zone.id, zone_kind=zone.kind, zone_label=zone.label,
                track_id=t.track_id, category=rec.category,
                plate=rec.plate or pl.NA, plate_conf=round(rec.plate_conf, 4) if rec.plate else 0.0,
                vehicle_cls=t.cls.value, body=attrs.body.value if attrs else "unknown",
                colour=attrs.colour.value if attrs else "unknown",
                started_ts=started, flagged_ts=ts, limit_s=rec.limit_s, snapshot_ids_json=json.dumps(snaps),
            )
            v.duration_s = ts - v.started_ts
            self.apply_fine(s, v)
            s.add(v)
            s.commit()
            s.refresh(v)
            rec.violation_id = v.id
            dto = v.dto()
        rec.state = "violation"
        self._emit("violation_candidate", update, zone, t, rec, {
            "violation_id": dto["id"], "zone_kind": zone.kind, "zone_label": zone.label,
            "limit_s": rec.limit_s, "elapsed_s": round(rec.elapsed, 1), "started_ts": dto["started_ts"],
            "repeat": dto["repeat"], "fine_mrp": dto["fine_mrp"], "fine_kzt": dto["fine_kzt"],
            "plate": dto["plate"], "plate_conf": dto["plate_conf"],
        }, snaps)

    def _close_violation(self, update: TrackUpdate, zone: Zone | None, t: Track | None, rec: _Rec,
                         end_at: float) -> None:
        if any(o is not rec and o.violation_id == rec.violation_id
               for o in list(self._recs.values()) + self._orphans):
            return      # another record (a twin track of the same car) still holds this violation open
        snap = self._snap(update, t, zone, "zone_exit") if zone is not None else None
        with Session(self.engine) as s:
            v = s.get(YLViolation, rec.violation_id)
            if v is not None and v.ended_ts is None:
                v.ended_ts = end_at
                v.duration_s = max(0.0, end_at - v.started_ts)
                v.end_snapshot_id = snap
                s.add(v)
                s.commit()

    def _finish(self, update: TrackUpdate, zone: Zone | None, t: Track | None, rec: _Rec, end_at: float) -> None:
        if rec.violation_id is not None:
            self._close_violation(update, zone, t, rec, end_at)
        if zone is not None and rec.announced:
            self._emit("zone_exit", update, zone, t, rec, {"zone_kind": rec.zone_kind,
                                                            "dwell_s": round(end_at - rec.entered_ts, 1)})
        key = (rec.camera_id, rec.zone_id, rec.track_id)
        if self._recs.get(key) is rec:
            del self._recs[key]
