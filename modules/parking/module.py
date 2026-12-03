"""Smart Parking: space occupancy, sessions, optional gate lines, tariff.

Space occupancy (per camera, per `space` zone)
- A track belongs to the space where the lower half of its box overlaps most, if that share
  is ≥ the threshold (default 0.35).
- free → occupied once such a track has been stationary for ≥ occupy_s (default 1 s). The
  session's entry time is the moment the car stopped (Track.stationary_since).
- occupied → free once no track has belonged to the space for ≥ free_s (default 1 s). The exit
  time is the last frame the car was seen in the space.

Gate lines (zone kind `gate`, two points, params direction in|out|both and in_side left|right,
the side of p1→p2 as drawn on screen that faces into the lot). No plates are read, so gate logic
is time and appearance based (colour / body from engine/attributes.py, only used to rule a pair out):
- inbound crossing: creates a pre-session (time, snapshot, appearance). The next space session
  that opens within GATE_MERGE_S takes the OLDEST unclaimed pre-session that is not clearly a
  different car (FIFO, a pre on the same camera is preferred); its time and photo become the
  session's entry. Unclaimed pre-sessions expire after GATE_MERGE_S (a car that drove through
  without parking, so with busy gates the entry time can be early; it never invents a session).
- outbound crossing: closes the session that most recently lost its car (a space freed within
  GATE_OUT_RECENT_S, closed_by "space", newest exit first) and moves its exit to the crossing time;
  failing that, the open session whose occupant has been out of sight longest (≥ GATE_MISSING_S).
  A candidate whose appearance clearly differs from the leaving car is skipped. If nothing
  qualifies the crossing is only counted (gate_cross event).
Car swap on one spot (same track id): after a gap ≥ SWAP_GAP_S the occupant seen again with a
clearly different colour / body than before the gap is another car: the session ends at the gap.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass

from fastapi import APIRouter
from sqlmodel import Session, select

from engine.plates import is_kz_plate
from engine.types import Event, Track, TrackUpdate, Zone
from modules.common.geometry import bottom_half_overlap, segments_intersect, side_of_line
from modules.yellow_line.rules import same_spot
from modules.common import appearance as ap
from modules.common.runtime import Settings, clock_scale, get_engine

from . import tariff as tariff_engine
from .models import PKConfig, PKSession

GATE_MERGE_S = 600.0
RECENT_CLOSED_S = 900.0
# a stationary track that appears in an occupied space continues the session (tracker id churn)
# only if it stood still from (almost) the moment it appeared: a car that drove in is a new car
CHURN_BIRTH_S = 3.0
# after the occupant was hidden this long, a clearly different colour / body means another car
# took the spot: the session splits at the gap
SWAP_GAP_S = 3.0
SWAP_WINDOW_S = 8.0       # a swap is only believed this long after the occupant is seen again
SWAP_MIN_READS = 2        # ... and only when this many consecutive frames agree on the new look
GATE_OUT_RECENT_S = 120.0  # an outbound crossing closes a space freed at most this long ago
GATE_MISSING_S = 5.0       # ... or an open session whose car has been out of sight this long
ZONE_GONE_GRACE_S = 5.0   # a space zone must be missing this long before the tick closes its session
GATE_MARGIN_FRAC = 0.15   # gate hysteresis: the anchor must be this many box heights past the line


@dataclass
class _Space:
    camera_id: int
    zone_id: int
    occupied: bool = False
    session_id: int | None = None
    track_id: int | None = None
    last_present_ts: float | None = None   # last frame the occupant track (seen or briefly hidden) was here
    last_seen_ts: float | None = None      # last real sighting of the occupant: the exit time
    last_box: tuple[float, float, float, float] | None = None
    occupant_left: bool = False            # the occupant was last seen moving: it drove off
    ignore_track: int | None = None        # closed by hand while still standing: don't reopen for it
    ignore_box: tuple[float, float, float, float] | None = None  # ... nor for a re-id'd successor born still there
    ref: "ap.Sig | None" = None            # look (cls, body, colour) of the occupant before any gap
    ref_saved: bool = False                # the look was written to the session row
    ignore_seen: float | None = None       # last time the ignored car (or its successor) was here
    swap_n: int = 0                        # consecutive frames the occupant looked different after a gap
    zone_gone_since: float | None = None   # tick: first time the zone was missing from the camera's zones
    gap_start: float | None = None         # the occupant's last sighting before its latest long gap
    gap_end: float | None = None           # when it was seen again


@dataclass
class _Pre:
    ts: float
    camera_id: int
    gate_zone_id: int
    snapshot_id: int | None
    sig: "ap.Sig | None" = None


class ParkingModule:
    name = "parking"
    zone_kinds = ("space", "gate")

    def __init__(self) -> None:
        self.services = None
        self.engine = None
        self.settings: Settings | None = None
        self._lock = threading.RLock()
        self._spaces: dict[tuple[int, int], _Space] = {}
        self._pre: list[_Pre] = []
        # (camera, gate, track) → (confirmed side of the line: -1/+1, anchor when that side was confirmed)
        self._gate_prev: dict[tuple[int, int, int], tuple[int, tuple[float, float]]] = {}
        self._last_update: dict[int, TrackUpdate] = {}
        self._cameras_seen: set[int] = set()
        self._tariff: dict = dict(tariff_engine.DEFAULT_TARIFF)
        self._router: APIRouter | None = None

    # ------------------------------------------------------------------ protocol
    def start(self, services) -> None:
        self.services = services
        self.settings = Settings(services)
        self.engine = get_engine(services, [PKSession, PKConfig])
        self._scale = clock_scale(services)
        with Session(self.engine) as s:
            row = s.get(PKConfig, "tariff")
            if row:
                try:
                    self._tariff = tariff_engine.validate(json.loads(row.value))
                except (ValueError, KeyError):
                    pass
            for sess in s.exec(select(PKSession).where(PKSession.exit_ts == None)).all():  # noqa: E711
                if sess.space_zone_id is not None:
                    self._spaces[(sess.camera_id, sess.space_zone_id)] = _Space(
                        sess.camera_id, sess.space_zone_id, True, sess.id, sess.track_id, None)

    def router(self) -> APIRouter:
        if self._router is None:
            from .router import build_router
            self._router = build_router(self)
        return self._router

    def on_tick(self, now: float) -> None:
        with self._lock:
            self._pre = [p for p in self._pre if now - p.ts <= GATE_MERGE_S]
            self._tick_zones(now)

    # ------------------------------------------------------------------ zone / camera removal
    def zones_changed(self, camera_id: int, zones: list[Zone]) -> None:
        """Platform hook: the camera's zones were edited. Sessions on spaces that no longer exist end."""
        if self.services is None:
            return
        with self._lock:
            self._close_missing(camera_id, {z.id for z in zones if z.kind == "space"}, self.services.now())

    def camera_removed(self, camera_id: int) -> None:
        """Platform hook: the camera was deleted or no longer runs this module."""
        if self.services is None:
            return
        with self._lock:
            self._close_missing(camera_id, set(), self.services.now())

    def _close_missing(self, cam: int, alive: set[int], now: float) -> None:
        for key in [k for k in self._spaces if k[0] == cam and k[1] not in alive]:
            sp = self._spaces.pop(key)
            if sp.session_id is not None:
                self._close_gone(sp, now)

    def _close_gone(self, sp: _Space, now: float) -> None:
        sid = sp.session_id
        exit_ts = min(now, sp.last_seen_ts) if sp.last_seen_ts else now
        with Session(self.engine) as s:
            r = s.get(PKSession, sid)
            if r is None or r.exit_ts is not None:
                return
            self.close_session(s, r, exit_ts, "zone_removed", None)
            s.commit()
            amount, zid, cam = r.amount_kzt, r.space_zone_id, r.camera_id
        self._emit("session_close", cam, now, zid, None,
                   {"session_id": sid, "amount_kzt": amount, "closed_by": "zone_removed"})

    def _tick_zones(self, now: float) -> None:
        """Cameras that stopped sending frames never reach on_update: notice vanished space zones here."""
        for cam in {k[0] for k, sp in self._spaces.items() if sp.session_id is not None}:
            try:
                alive = {z.id for z in self.services.zones(cam) if z.kind == "space"}
            except Exception:
                continue
            for key, sp in list(self._spaces.items()):
                if key[0] != cam or sp.session_id is None:
                    continue
                if key[1] in alive:
                    sp.zone_gone_since = None
                    continue
                if sp.zone_gone_since is None:
                    sp.zone_gone_since = now
                if now - sp.zone_gone_since >= ZONE_GONE_GRACE_S * self._scale:
                    del self._spaces[key]
                    self._close_gone(sp, now)

    def live_state(self, camera_id: int | None) -> dict:
        if self.services is None:
            return {"items": [], "sessions": []}
        now = self.services.now()
        with self._lock, Session(self.engine) as s:
            q = select(PKSession).where(
                (PKSession.exit_ts == None) | (PKSession.exit_ts >= now - RECENT_CLOSED_S))  # noqa: E711
            if camera_id is not None:
                q = q.where(PKSession.camera_id == camera_id)
            rows = s.exec(q.order_by(PKSession.entry_ts.desc())).all()
            items = [self.dto(r, now) for r in rows]
        return {"items": items, "sessions": [i for i in items if i["exit_ts"] is None]}

    # ------------------------------------------------------------------ helpers
    @property
    def tariff(self) -> dict:
        return self._tariff

    def set_tariff(self, t: dict) -> dict:
        t = tariff_engine.validate(t)
        with self._lock, Session(self.engine) as s:
            row = s.get(PKConfig, "tariff") or PKConfig(key="tariff", value="")
            row.value = json.dumps(t, ensure_ascii=False)
            s.add(row)
            s.commit()
            self._tariff = t
        return t

    def setting(self, key: str, default=None):
        return self.settings.get(key, default) if self.settings else default

    def set_category(self, sid: int, category: str | None) -> PKSession | None:
        """Operator sets the session's category (taxi, resident, ...): the tariff multiplier follows."""
        with self._lock, Session(self.engine) as s:
            r = s.get(PKSession, sid)
            if r is None:
                return None
            r.category = category or None
            if r.exit_ts is not None:
                r.amount_kzt = tariff_engine.amount(self._tariff, r.entry_ts, r.exit_ts, r.category)
            s.add(r)
            s.commit()
            s.refresh(r)
            s.expunge(r)
            return r

    def dto(self, r: PKSession, now: float) -> dict:
        closed = r.exit_ts is not None
        end = r.exit_ts if closed else now
        amt = r.amount_kzt if closed else tariff_engine.amount(self._tariff, r.entry_ts, end, r.category)
        return {
            "id": r.id, "cls": r.vehicle_cls,
            "body": r.body, "colour": r.colour, "space_zone_id": r.space_zone_id,
            "plate": r.plate if r.plate and r.plate != "NA" else None,
            "space_label": r.space_label, "camera_id": r.camera_id, "entry_ts": r.entry_ts,
            "exit_ts": r.exit_ts, "duration_s": round(max(0.0, end - r.entry_ts), 1),
            "state": tariff_engine.state(self._tariff, r.entry_ts, end, closed),
            "category": r.category, "amount_kzt": amt, "entry_snapshot_id": r.entry_snapshot_id,
            "exit_snapshot_id": r.exit_snapshot_id,
            # the photo taken at the space itself (its car crop is the car standing there), the tracker id
            # of the occupant (the overlay puts the amount on that box) and what closed the session
            "space_snapshot_id": r.space_snapshot_id, "track_id": r.track_id, "closed_by": r.closed_by,
        }

    def _emit(self, type_: str, camera_id: int, ts: float, zone_id: int | None, track: Track | None,
              data: dict | None = None, snaps: list[int | None] | None = None) -> None:
        if type_ == "session_close" and data and data.get("session_id") is not None:
            data = self._close_details(data)
        try:
            self.services.emit(Event(
                type=type_, camera_id=camera_id, ts=ts, module="parking", zone_id=zone_id,
                track_id=track.track_id if track else None,
                attrs=track.attrs if track else None, data=data or {},
                snapshot_ids=[x for x in (snaps or []) if x],
            ))
        except Exception:
            pass

    def _close_details(self, data: dict) -> dict:
        """session_close carries what a notification needs: plate, space, entry time, duration and
        the photo of the car standing in the space (existing keys win)."""
        out = dict(data)
        try:
            with Session(self.engine) as s:
                r = s.get(PKSession, data["session_id"])
            if r is None:
                return out
            end = r.exit_ts if r.exit_ts is not None else self.services.now()
            out.setdefault("plate", r.plate if r.plate and r.plate != "NA" else None)
            out.setdefault("space_label", r.space_label)
            out.setdefault("entry_ts", r.entry_ts)
            out.setdefault("exit_ts", r.exit_ts)
            out.setdefault("duration_s", round(max(0.0, end - r.entry_ts), 1))
            out.setdefault("car_snapshot_id", r.space_snapshot_id or r.entry_snapshot_id)
        except Exception:
            pass
        return out

    def _snap(self, update: TrackUpdate | None, track: Track | None, zone: Zone | None, reason: str) -> int | None:
        if update is None:
            return None
        try:
            return self.services.snapshot(update, track, zone, reason)
        except Exception:
            return None

    def close_session(self, s: Session, r: PKSession, exit_ts: float, by: str, snap: int | None) -> None:
        r.exit_ts = max(exit_ts, r.entry_ts)
        r.closed_by = by
        if snap:
            r.exit_snapshot_id = snap
        r.amount_kzt = tariff_engine.amount(self._tariff, r.entry_ts, r.exit_ts, r.category)
        s.add(r)

    # ------------------------------------------------------------------ frames
    def on_update(self, update: TrackUpdate) -> None:
        if self.services is None:
            return
        cam = update.frame.camera_id
        ts = update.frame.ts
        zones_ok = True
        try:
            zones = self.services.zones(cam)
        except Exception:
            zones, zones_ok = [], False
        spaces = [z for z in zones if z.kind == "space"]
        gates = [z for z in zones if z.kind == "gate" and len(z.polygon) >= 2]
        with self._lock:
            self._cameras_seen.add(cam)
            if zones_ok:
                self._close_missing(cam, {z.id for z in spaces}, ts)
            if spaces or gates:
                self._last_update[cam] = update
            if spaces:
                self._spaces_step(update, spaces, ts)
            if gates:
                self._gates_step(update, gates, ts)

    def _spaces_step(self, update: TrackUpdate, spaces: list[Zone], ts: float) -> None:
        cam = update.frame.camera_id
        thr_default = float(self.setting("pk.overlap_threshold", 0.35))
        occupy_s = float(self.setting("pk.occupy_s", 1)) * self._scale
        free_s = float(self.setting("pk.free_s", 1)) * self._scale
        churn_s = CHURN_BIRTH_S * self._scale
        # each track belongs to at most one space: the one its box bottom overlaps most
        members: dict[int, list[Track]] = {z.id: [] for z in spaces}
        for t in update.tracks:
            best, best_ov = None, 0.0
            for z in spaces:
                ov = bottom_half_overlap(t.bbox, z.polygon)
                thr = float((z.params or {}).get("overlap", thr_default))
                if ov >= thr and ov > best_ov:
                    best, best_ov = z, ov
            if best is not None:
                members[best.id].append(t)

        for z in spaces:
            key = (cam, z.id)
            sp = self._spaces.get(key)
            if sp is None:
                sp = self._spaces[key] = _Space(cam, z.id)
            here = members[z.id]
            self._update_ignore(sp, here, ts, free_s, churn_s)
            if not sp.occupied:
                ready = [t for t in here if t.stationary_since is not None and ts - t.stationary_since >= occupy_s
                         and not self._ignored(sp, t)]
                if ready:
                    t = min(ready, key=lambda x: x.stationary_since)
                    self._occupy(update, z, sp, t, ts)
                continue
            if sp.last_present_ts is None:
                sp.last_present_ts = ts
            occupant = next((t for t in here if t.track_id == sp.track_id), None)
            if occupant is None and not sp.occupant_left:
                occupant = self._churn_successor(sp, here, ts, free_s, churn_s)
                if occupant is not None:   # tracker re-assigned an id while the car stood still
                    sp.track_id = occupant.track_id
            if occupant is not None:
                sp.last_present_ts = ts
                if occupant.last_ts == ts and sp.last_seen_ts is not None \
                        and ts - sp.last_seen_ts >= SWAP_GAP_S * self._scale:
                    sp.gap_start, sp.gap_end = sp.last_seen_ts, ts
                    sp.swap_n = 0
                if sp.gap_end is not None and ts - sp.gap_end > SWAP_WINDOW_S * self._scale:
                    sp.gap_start = sp.gap_end = None   # too late: the gap proves nothing now
                    sp.swap_n = 0
                if occupant.last_ts == ts and self._swapped(sp, occupant):
                    # another car on the spot under the old track id: close at the gap, reopen
                    gap_start, gap_end = sp.gap_start, sp.gap_end
                    sp.last_seen_ts = gap_start
                    self._free(update, z, sp, ts)
                    self._occupy(update, z, sp, occupant, ts, entry=gap_end)
                    continue
                sp.last_seen_ts = max(sp.last_seen_ts or 0.0, occupant.last_ts)
                if occupant.last_ts == ts:
                    sp.last_box = tuple(occupant.bbox)
                    sp.occupant_left = occupant.stationary_since is None and ts - occupant.first_ts > churn_s
                if occupant.last_ts == ts and sp.session_id is not None:
                    self._note_look(sp, occupant)
                    self._save_look(sp, occupant)
                    self._save_plate(sp, occupant)
                continue
            # the occupant is gone. Another car that parks here is a new session: close this one now
            other = [t for t in here if t.stationary_since is not None and not self._ignored(sp, t)]
            if (other and sp.occupant_left) or ts - sp.last_present_ts >= free_s:
                self._free(update, z, sp, ts)
                if other:
                    ready = [t for t in other if ts - t.stationary_since >= occupy_s]
                    if ready:
                        self._occupy(update, z, sp, min(ready, key=lambda x: x.stationary_since), ts)

    @staticmethod
    def _ignored(sp: _Space, t: Track) -> bool:
        return sp.ignore_track is not None and t.track_id == sp.ignore_track

    def _update_ignore(self, sp: _Space, here: list[Track], ts: float, free_s: float, churn_s: float) -> None:
        """The car closed by hand may come back under a new tracker id (born still at its spot):
        that successor is ignored too (unless it clearly looks like another car). The ignore ends
        once the space has been empty for free_s."""
        if sp.ignore_track is None:
            return
        hit = next((t for t in here if t.track_id == sp.ignore_track), None)
        if hit is None and sp.ignore_box is not None:
            hit = next((t for t in here if t.stationary_since is not None
                        and not ap.differs(sp.ref, ap.signature(t.attrs, t.cls))
                        and t.stationary_since - t.first_ts <= churn_s
                        and same_spot(sp.ignore_box, tuple(t.bbox))[0]), None)
            if hit is not None:
                sp.ignore_track = hit.track_id
        if hit is not None:
            sp.ignore_seen = ts
            sp.ignore_box = tuple(hit.bbox)
        elif sp.ignore_seen is None:
            sp.ignore_seen = ts
        elif ts - sp.ignore_seen >= free_s:
            sp.ignore_track = sp.ignore_box = sp.ignore_seen = None
            sp.ref = None

    @staticmethod
    def _note_look(sp: _Space, t: Track) -> None:
        """Remember how the occupant looks (once known, and only before a gap)."""
        if sp.gap_end is None and t.attrs is not None:
            sig = ap.signature(t.attrs, t.cls)
            if sp.ref is None or not ap.is_known(sp.ref):
                sp.ref = sig

    def _swapped(self, sp: _Space, t: Track) -> bool:
        """After a long gap the occupant looks clearly different (colour / body) than before it."""
        if sp.gap_end is None or sp.session_id is None or sp.ref is None:
            sp.swap_n = 0
            return False
        if not ap.differs(sp.ref, ap.signature(t.attrs, t.cls)):
            sp.swap_n = 0
            return False
        sp.swap_n += 1       # one odd frame is not another car: several in a row must agree
        return sp.swap_n >= SWAP_MIN_READS

    def _churn_successor(self, sp: _Space, here: list[Track], ts: float, free_s: float,
                         churn_s: float) -> Track | None:
        """A new stationary track standing where the occupant stood, born still, that does not
        look like another car: the same car under a new tracker id."""
        ref = sp.last_box
        best, best_score = None, -1.0
        for t in here:
            if t.stationary_since is None or t.stationary_since - t.first_ts > churn_s:
                continue
            if sp.last_seen_ts is not None and t.first_ts - sp.last_seen_ts > free_s:
                continue
            if ap.differs(sp.ref, ap.signature(t.attrs, t.cls)):
                continue
            if ref is not None:
                ok, score = same_spot(ref, tuple(t.bbox))
                if not ok:
                    continue
            else:
                score = 0.0
            if score > best_score:
                best, best_score = t, score
        return best

    def _occupy(self, update: TrackUpdate, z: Zone, sp: _Space, t: Track, ts: float,
                entry: float | None = None) -> None:
        cam = update.frame.camera_id
        snap = self._snap(update, t, z, "space_occupied")
        if entry is None:
            entry = t.stationary_since if t.stationary_since is not None else ts
        attrs = t.attrs
        r = PKSession(
            vehicle_cls=t.cls.value, body=attrs.body.value if attrs else "unknown",
            colour=attrs.colour.value if attrs else "unknown", space_zone_id=z.id, space_label=z.label,
            camera_id=cam, track_id=t.track_id, entry_ts=entry, entry_snapshot_id=snap,
            space_snapshot_id=snap,
        )
        sig = ap.signature(attrs, t.cls)
        pre = self._take_pre(cam, entry, sig)
        if pre is not None:
            self._attach_pre(r, pre)
        with Session(self.engine) as s:
            s.add(r)
            s.commit()
            s.refresh(r)
            sid = r.id
        sp.occupied, sp.session_id, sp.track_id, sp.last_present_ts = True, sid, t.track_id, ts
        sp.last_seen_ts, sp.last_box, sp.occupant_left = t.last_ts, tuple(t.bbox), False
        sp.gap_start = sp.gap_end = None
        sp.swap_n = 0
        sp.ref, sp.ref_saved = sig, ap.is_known(sig)
        self._emit("space_occupied", cam, ts, z.id, t, {"space_label": z.label, "session_id": sid}, [snap])
        self._emit("session_open", cam, ts, z.id, t,
                   {"session_id": sid, "space_label": z.label, "category": None,
                    "via_gate": pre is not None}, [snap])

    def _attach_pre(self, r: PKSession, pre: _Pre) -> None:
        r.entry_ts = min(r.entry_ts, pre.ts)
        r.gate_in_ts = pre.ts
        if pre.snapshot_id:
            r.entry_snapshot_id = pre.snapshot_id

    def _take_pre(self, cam: int, at: float, sig: "ap.Sig | None") -> _Pre | None:
        """FIFO: the oldest unclaimed inbound crossing within GATE_MERGE_S that is not clearly a
        different car; one seen on the same camera as the space wins over other cameras."""
        cands = [p for p in self._pre if 0 <= at - p.ts <= GATE_MERGE_S and not ap.differs(p.sig, sig)]
        same_cam = [p for p in cands if p.camera_id == cam]
        pool = same_cam or cands
        best = min(pool, key=lambda p: p.ts, default=None)
        if best is not None:
            self._pre.remove(best)
        return best

    def _save_look(self, sp: _Space, t: Track) -> None:
        """The look was unknown when the session opened (attributes arrive later): store it."""
        if sp.ref_saved or sp.session_id is None or t.attrs is None:
            return
        sig = ap.signature(t.attrs, t.cls)
        if not ap.is_known(sig):
            return
        with Session(self.engine) as s:
            r = s.get(PKSession, sp.session_id)
            if r is not None and r.exit_ts is None:
                r.body, r.colour = sig[1], sig[2]
                s.add(r)
                s.commit()
        sp.ref_saved = True

    def _save_plate(self, sp: _Space, t: Track) -> None:
        """Keep the most confident plate read of the car standing in the space on its session."""
        p = getattr(t, "plate", None)
        if p is None or not p.text or p.text == "NA" or sp.session_id is None:
            return
        with Session(self.engine) as s:
            r = s.get(PKSession, sp.session_id)
            if r is not None and r.exit_ts is None and not r.plate_manual and r.plate != p.text and \
                    (r.plate in (None, "", "NA") or (bool(getattr(p, "valid_kz", False)), float(p.conf)) >
                     (is_kz_plate(r.plate), r.plate_conf or 0.0)):
                r.plate, r.plate_conf = p.text, float(p.conf)
                s.add(r)
                s.commit()

    def _free(self, update: TrackUpdate, z: Zone, sp: _Space, ts: float) -> None:
        cam = update.frame.camera_id
        exit_ts = sp.last_seen_ts or sp.last_present_ts or ts
        snap = self._snap(update, None, z, "space_freed")
        sid = sp.session_id
        amount = 0
        closed_now = False
        if sid is not None:
            with Session(self.engine) as s:
                r = s.get(PKSession, sid)
                if r is not None:
                    if r.exit_ts is None:
                        self.close_session(s, r, exit_ts, "space", snap)
                        s.commit()
                        closed_now = True
                    amount = r.amount_kzt
        sp.occupied, sp.session_id, sp.track_id, sp.last_present_ts = False, None, None, None
        sp.last_seen_ts, sp.last_box, sp.occupant_left = None, None, False
        sp.gap_start = sp.gap_end = None
        sp.swap_n = 0
        sp.ref, sp.ref_saved = None, False
        self._emit("space_freed", cam, ts, z.id, None, {"space_label": z.label, "session_id": sid}, [snap])
        if closed_now:
            self._emit("session_close", cam, ts, z.id, None,
                       {"session_id": sid, "amount_kzt": amount, "closed_by": "space"}, [snap])

    # ------------------------------------------------------------------ gates
    def _gates_step(self, update: TrackUpdate, gates: list[Zone], ts: float) -> None:
        cam = update.frame.camera_id
        for g in gates:
            a, b = tuple(g.polygon[0]), tuple(g.polygon[1])
            params = g.params or {}
            direction = params.get("direction", "both")
            in_right = params.get("in_side", "right") == "right"
            seg_len = max(1.0, ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5)
            for t in update.tracks:
                if t.last_ts != ts:
                    continue          # a hidden track reported at its last box has not moved
                key = (cam, g.id, t.track_id)
                cur = t.anchor
                # hysteresis: a side only counts once the anchor is clearly past the line, so a car
                # waiting on the line at a barrier (box jitter) does not count again and again
                dist = side_of_line(cur, a, b) / seg_len
                margin = max(4.0, GATE_MARGIN_FRAC * (t.bbox[3] - t.bbox[1]))
                if abs(dist) < margin:
                    continue
                side = 1 if dist > 0 else -1
                prev = self._gate_prev.get(key)
                self._gate_prev[key] = (side, cur)
                if prev is None or prev[0] == side or not segments_intersect(prev[1], cur, a, b):
                    continue
                now_right = side > 0
                inbound = now_right == in_right
                if direction == "in" and not inbound or direction == "out" and inbound:
                    continue
                self._gate_cross(update, g, t, ts, inbound)
        for t in update.ended:
            for g in gates:
                self._gate_prev.pop((cam, g.id, t.track_id), None)
        if len(self._gate_prev) > 5000:   # tracks that vanished without an `ended` entry
            live = {(cam, g.id, t.track_id) for g in gates for t in update.tracks}
            self._gate_prev = {k: v for k, v in self._gate_prev.items() if k[0] != cam or k in live}

    def _gate_cross(self, update: TrackUpdate, g: Zone, t: Track, ts: float, inbound: bool) -> None:
        cam = update.frame.camera_id
        snap = self._snap(update, t, g, "gate_in" if inbound else "gate_out")
        data: dict = {"direction": "in" if inbound else "out", "gate_label": g.label}
        sig = ap.signature(t.attrs, t.cls)
        if inbound:
            self._pre.append(_Pre(ts, cam, g.id, snap, sig))
            self._emit("gate_cross", cam, ts, g.id, t, data, [snap])
            return
        sid, amount = self._gate_out(sig, ts, snap)
        if sid is not None:
            data["session_id"] = sid
        self._emit("gate_cross", cam, ts, g.id, t, data, [snap])
        if sid is not None:
            self._emit("session_close", cam, ts, g.id, t,
                       {"session_id": sid, "amount_kzt": amount, "closed_by": "gate"}, [snap])

    def _gate_out(self, sig: "ap.Sig | None", ts: float, snap: int | None):
        """Which session did the leaving car belong to? Without plates: the session that most
        recently lost its car, else the open one whose car has been out of sight longest."""
        def looks_ok(r: PKSession) -> bool:
            return not ap.differs(sig, ap.signature_of(r.vehicle_cls, r.body, r.colour))

        with Session(self.engine) as s:
            recent = [r for r in s.exec(select(PKSession).where(
                PKSession.exit_ts >= ts - GATE_OUT_RECENT_S * self._scale, PKSession.exit_ts <= ts,
                PKSession.closed_by == "space")).all() if looks_ok(r)]
            r = max(recent, key=lambda x: x.exit_ts, default=None)
            if r is None:
                missing = []
                for sp in self._spaces.values():
                    if sp.session_id is None or sp.last_seen_ts is None:
                        continue
                    if ts - sp.last_seen_ts >= GATE_MISSING_S * self._scale:
                        missing.append((sp.last_seen_ts, sp.session_id))
                for _, sid in sorted(missing):
                    cand = s.get(PKSession, sid)
                    if cand is not None and cand.exit_ts is None and cand.entry_ts <= ts and looks_ok(cand):
                        r = cand
                        break
            if r is not None:
                if r.exit_ts is None:
                    for sp in self._spaces.values():
                        if sp.session_id == r.id:      # its space is free now
                            sp.occupied, sp.session_id, sp.track_id = False, None, None
                            sp.last_present_ts = sp.last_seen_ts = sp.last_box = None
                            sp.occupant_left = False
                            sp.gap_start = sp.gap_end = None
                            sp.ref, sp.ref_saved = None, False
                self.close_session(s, r, ts, "gate", snap)
                s.commit()
                return r.id, r.amount_kzt
        return None, 0

    # ------------------------------------------------------------------ manual actions
    def manual_close(self, sid: int) -> PKSession | None:
        now = self.services.now()
        with self._lock, Session(self.engine) as s:
            r = s.get(PKSession, sid)
            if r is None:
                return None
            if r.exit_ts is None:
                upd = self._last_update.get(r.camera_id)
                zone = None
                if upd is not None and r.space_zone_id is not None:
                    try:
                        zone = next((z for z in self.services.zones(r.camera_id) if z.id == r.space_zone_id), None)
                    except Exception:
                        zone = None
                snap = self._snap(upd, None, zone, "manual") if upd is not None else None
                self.close_session(s, r, now, "manual", snap)
                s.commit()
                s.refresh(r)
                for sp in self._spaces.values():
                    if sp.session_id == sid:
                        # the space is free again; the car that is still standing there (if any)
                        # must not reopen a session, but the next car must
                        sp.ignore_track = sp.track_id
                        sp.ignore_box, sp.ignore_seen = sp.last_box, None
                        sp.occupied, sp.session_id, sp.track_id, sp.last_present_ts = False, None, None, None
                        sp.last_seen_ts, sp.last_box, sp.occupant_left = None, None, False
                self._emit("session_close", r.camera_id, now, r.space_zone_id, None,
                           {"session_id": sid, "amount_kzt": r.amount_kzt, "closed_by": "manual"}, [snap])
            s.expunge(r)
            return r

    def camera_ids(self) -> list[int]:
        fn = getattr(self.services, "camera_ids", None)
        if fn is not None:
            try:
                return sorted(fn("parking"))
            except Exception:
                pass
        with self._lock:
            return sorted(self._cameras_seen | {k[0] for k in self._spaces})
