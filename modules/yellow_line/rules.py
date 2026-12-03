"""Kazakhstan yellow-marking rules (docs/rules-kz.md) as pure functions."""
from __future__ import annotations

from engine.types import VehicleClass, Zone

YELLOW_KINDS = ("yellow_1_4", "yellow_1_10", "yellow_1_17")

DEFAULT_LIMITS = {"yellow_1_4": 60, "yellow_1_10": 300, "yellow_1_17": 30}
LIMIT_SETTING = {"yellow_1_4": "yl.grace_1_4", "yellow_1_10": "yl.limit_1_10", "yellow_1_17": "yl.grace_1_17"}

EXEMPT_EVERYWHERE = frozenset({"emergency", "municipal"})
EXEMPT_ON_1_17 = frozenset({"taxi", "route"}) | EXEMPT_EVERYWHERE

JITTER_S = 3.0          # moving or leaving the zone for at most this long does not reset a timer
CONGESTION_MIN = 3      # at least this many stationary cars before congestion can pause timers
REID_WINDOW_S = 30.0    # a vanished track's timer waits this long for a replacement track id
BUS_FRAMES = 2          # a record seen as a bus in this many frames stays exempt on 1.17 (bus/truck flicker)

# plates (Track.plate). Reads below PLATE_MIN_CONF are stored but never decide anything.
PLATE_MIN_CONF = 0.85       # setting yl.plate_min_conf
REPEAT_WINDOW_S = 365 * 86400   # КоАП 597: a repeat within one year → 10 MRP
SAME_CAR_GAP_S = 900.0      # setting yl.same_car_gap_s: the same plate in the same zone within this
                            # long continues the earlier violation (one stop, not two), and an
                            # earlier violation counts as a prior offence only if it was flagged at
                            # least this long before the new stop began


def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def same_spot(old, new) -> tuple[bool, float]:
    """Is `new` the same parked car as `old`? IoU ≥ 0.5, or bottom-centre anchors within half
    the old box's height. Returns (match, score) where a higher score is a closer match."""
    v = iou(old, new)
    h = max(1.0, old[3] - old[1])
    dx = (old[0] + old[2]) / 2 - (new[0] + new[2]) / 2
    dy = old[3] - new[3]
    dist = (dx * dx + dy * dy) ** 0.5
    ok = v >= 0.5 or dist <= 0.5 * h
    return ok, v + max(0.0, 1.0 - dist / h)


def limit_for(zone: Zone, get_setting) -> float:
    """Seconds a car may stand in the zone. A zone's own params.grace_s wins over settings."""
    own = (zone.params or {}).get("grace_s")
    if own is not None:
        try:
            return float(own)
        except (TypeError, ValueError):
            pass
    return float(get_setting(LIMIT_SETTING[zone.kind], DEFAULT_LIMITS[zone.kind]))


def category_exempt(zone_kind: str, category: str | None) -> bool:
    """Is a manually set category (taxi, route, ...) exempt on this kind of zone?"""
    cat = (category or "").lower()
    if cat in EXEMPT_EVERYWHERE:
        return True
    return zone_kind == "yellow_1_17" and cat in EXEMPT_ON_1_17


def is_exempt(zone_kind: str, cls: VehicleClass | str, category: str | None) -> bool:
    if zone_kind == "yellow_1_17" and str(getattr(cls, "value", cls)) == VehicleClass.bus.value:
        return True
    return category_exempt(zone_kind, category)


def lane_polygon(zone: Zone):
    """Optional zone.params.lane: the traffic lane next to the zone, used for the congestion test."""
    lane = (zone.params or {}).get("lane")
    try:
        pts = [(float(p[0]), float(p[1])) for p in lane or []]
    except (TypeError, ValueError, IndexError):
        return None
    return pts if len(pts) >= 3 else None


def is_congested(n_in_zone: int, n_stationary: int, pct: float) -> bool:
    if n_stationary < CONGESTION_MIN or n_in_zone <= 0:
        return False
    return n_stationary * 100.0 >= pct * n_in_zone


def fine_for(repeat: bool, mrp_kzt: int) -> tuple[int, int]:
    mrp = 10 if repeat else 5
    return mrp, mrp * int(mrp_kzt)
