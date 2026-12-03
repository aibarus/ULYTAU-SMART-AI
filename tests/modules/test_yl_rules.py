"""Yellow Line state machine driven by synthetic tracks."""
from __future__ import annotations

import pytest
from sqlmodel import Session, select

from engine.types import Colour, VehicleClass, Zone
from mod_fixtures import FakeServices, make_track, make_update, square
from modules.yellow_line import create_module
from modules.yellow_line.models import YLViolation

IN = (100, 100, 200, 200)        # anchor (150, 200): inside the zone
OUT = (1100, 100, 1200, 200)     # anchor outside


def make_module(services: FakeServices, kind="yellow_1_4", params=None, zone_id=10):
    services.zones_by_cam[1] = [Zone(id=zone_id, camera_id=1, kind=kind, label="Abay 1",
                                     polygon=square(0, 0, 1000, 1000), params=params or {})]
    m = create_module()
    m.start(services)
    return m


def feed(m, ts_list, **kw):
    for ts in ts_list:
        m.on_update(make_update(1, ts, [make_track(ts=ts, **kw)]))


def violations(m) -> list[YLViolation]:
    with Session(m.engine) as s:
        return list(s.exec(select(YLViolation).order_by(YLViolation.id)).all())


def flagged(services) -> int:
    return services.types().count("violation_candidate")


# ---------------------------------------------------------------- limits

def test_1_4_not_flagged_one_second_before_grace(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 60), bbox=IN, stationary_since=0.0)     # last frame: 59 s
    assert flagged(services) == 0
    assert violations(m) == []


def test_1_4_flagged_one_second_after_grace(services):
    m = make_module(services, "yellow_1_4")
    feed(m, [*range(0, 60), 61], bbox=IN, stationary_since=0.0)
    assert flagged(services) == 1
    v = violations(m)[0]
    assert v.status == "pending" and v.zone_kind == "yellow_1_4"
    assert v.started_ts == 0 and v.flagged_ts == 61
    assert v.fine_mrp == 5 and v.fine_kzt == 5 * 4325 and v.repeat is False


def test_1_10_at_4_59_ok_and_5_01_flagged(services):
    m = make_module(services, "yellow_1_10")
    feed(m, range(0, 300), bbox=IN, stationary_since=0.0)    # up to 4:59
    assert flagged(services) == 0
    feed(m, [301], bbox=IN, stationary_since=0.0)            # 5:01
    assert flagged(services) == 1


def test_limits_follow_settings_and_zone_override(services):
    services.settings["yl"]["grace_1_4"] = 20
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 22), bbox=IN, stationary_since=0.0)
    assert flagged(services) == 1

    s2 = FakeServices()
    m2 = make_module(s2, "yellow_1_4", params={"grace_s": 5})
    feed(m2, range(0, 7), bbox=IN, stationary_since=0.0)
    assert flagged(s2) == 1


def test_moving_car_never_counts(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 200), bbox=IN, stationary_since=None)
    assert flagged(services) == 0
    assert m.live_state(1)["items"] == []
    assert services.events == [] and services.snapshots == []     # passing traffic is silent


# ---------------------------------------------------------------- 1.17 and exemptions

def test_1_17_bus_exempt_car_flagged(services):
    m = make_module(services, "yellow_1_17")
    for ts in range(0, 100):
        m.on_update(make_update(1, ts, [
            make_track(track_id=1, ts=ts, bbox=IN, stationary_since=0.0, cls=VehicleClass.bus),
            make_track(track_id=2, ts=ts, bbox=(300, 100, 400, 200), stationary_since=0.0),
        ]))
    vs = violations(m)
    assert [v.track_id for v in vs] == [2]
    assert vs[0].flagged_ts == 31
    assert all(i["track_id"] == 2 for i in m.live_state(1)["items"])


@pytest.mark.parametrize("cat,kind,exempt", [
    ("taxi", "yellow_1_17", True),
    ("route", "yellow_1_17", True),
    ("taxi", "yellow_1_4", False),
    ("emergency", "yellow_1_4", True),
    ("municipal", "yellow_1_10", True),
    ("subscriber", "yellow_1_17", False),
])
def test_manual_category_exemptions(services, cat, kind, exempt):
    """Without plates an operator marks the violation (taxi, emergency, ...): an exempt category
    drops it from the live timers; the violation row keeps the category for the review."""
    m = make_module(services, kind)
    feed(m, range(0, 320), bbox=IN, stationary_since=0.0)
    [v] = violations(m)
    assert len(m.live_state(1)["items"]) == 1
    dto = m.set_category(v.id, cat)
    assert dto["category"] == cat and violations(m)[0].category == cat
    assert (m.live_state(1)["items"] == []) is exempt
    assert m.set_category(999, cat) is None


def test_category_survives_a_track_id_change(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 62), bbox=IN, stationary_since=0.0)
    m.set_category(violations(m)[0].id, "taxi")
    m.on_update(make_update(1, 62, [], ended=[make_track(track_id=1, ts=62, bbox=IN)]))
    feed(m, range(65, 80), track_id=2, bbox=IN, stationary_since=65.0)
    assert len(violations(m)) == 1 and m.live_state(1)["items"][0]["track_id"] == 2


def test_bus_not_exempt_on_1_4(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 62), bbox=IN, stationary_since=0.0, cls=VehicleClass.bus)
    assert flagged(services) == 1


# ---------------------------------------------------------------- congestion

def _cars(ts, n_still, n_moving, start_id=1):
    out = []
    for i in range(n_still):
        out.append(make_track(track_id=start_id + i, ts=ts, bbox=(100 + 110 * i, 100, 200 + 110 * i, 200),
                              stationary_since=0.0))
    for j in range(n_moving):
        out.append(make_track(track_id=50 + j, ts=ts, bbox=(100 + 110 * j, 500, 200 + 110 * j, 600),
                              stationary_since=None))
    return out


def test_congestion_pauses_timers(services):
    m = make_module(services, "yellow_1_4")
    for ts in range(0, 200):
        m.on_update(make_update(1, ts, _cars(ts, 3, 1)))      # 3/4 = 75 % ≥ 60 %
    assert flagged(services) == 0
    items = m.live_state(1)["items"]
    assert len(items) == 3 and {i["state"] for i in items} == {"paused"}
    assert all(i["elapsed_s"] == 0 for i in items)
    # two cars leave; the jam is over and car 1 starts counting
    gone = _cars(200, 3, 1)[1:3]
    m.on_update(make_update(1, 200, _cars(200, 1, 1), ended=gone))
    for ts in range(201, 260):
        m.on_update(make_update(1, ts, _cars(ts, 1, 1)))
    assert flagged(services) == 0                              # counted 199→259 = 60 s, not more
    m.on_update(make_update(1, 260, _cars(260, 1, 1)))
    assert flagged(services) == 1
    assert m.live_state(1)["items"][0]["state"] == "violation"


def test_no_congestion_below_three_stationary(services):
    m = make_module(services, "yellow_1_4")
    for ts in range(0, 62):
        m.on_update(make_update(1, ts, _cars(ts, 2, 0)))      # 100 % but only 2 cars
    assert flagged(services) == 2


def test_no_congestion_below_percentage(services):
    m = make_module(services, "yellow_1_4")
    for ts in range(0, 62):
        m.on_update(make_update(1, ts, _cars(ts, 3, 3)))      # 50 % < 60 %
    assert flagged(services) == 3


# ---------------------------------------------------------------- jitter hysteresis

def test_brief_movement_keeps_the_timer(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 40), bbox=IN, stationary_since=0.0)
    feed(m, [40, 41, 42], bbox=IN, stationary_since=None)     # 2 s wobble
    feed(m, range(43, 62), bbox=IN, stationary_since=43.0)    # engine restarts its own clock
    assert flagged(services) == 1
    assert violations(m)[0].started_ts == 0


IN2 = (500, 500, 600, 600)       # another spot inside the zone, far from IN


def test_long_movement_to_another_spot_resets_the_timer(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 40), bbox=IN, stationary_since=0.0)
    feed(m, range(40, 46), bbox=IN2, stationary_since=None)   # 5 s driving to another spot
    feed(m, range(46, 62), bbox=IN2, stationary_since=46.0)
    assert flagged(services) == 0
    feed(m, range(62, 108), bbox=IN2, stationary_since=46.0)  # 46 + 61 = 107
    assert flagged(services) == 1
    assert violations(m)[0].started_ts == 46


def test_stationary_flicker_at_the_same_spot_keeps_one_violation(services):
    # small or partly hidden boxes can lose "stationary" for a few seconds while the car never moves
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 100), bbox=IN, stationary_since=0.0)
    assert flagged(services) == 1
    feed(m, range(100, 105), bbox=IN, stationary_since=None)  # 5 s > JITTER_S
    feed(m, range(105, 200), bbox=IN, stationary_since=105.0)
    vs = violations(m)
    assert len(vs) == 1 and vs[0].ended_ts is None and vs[0].started_ts == 0


def test_brief_exit_from_polygon_keeps_the_timer(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 30), bbox=IN, stationary_since=0.0)
    feed(m, [30, 31], bbox=OUT, stationary_since=0.0)         # anchor jitters out for 2 s
    feed(m, range(32, 62), bbox=IN, stationary_since=0.0)
    assert flagged(services) == 1
    assert services.types().count("zone_exit") == 0


def test_long_exit_ends_the_record(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 30), bbox=IN, stationary_since=0.0)
    feed(m, range(30, 35), bbox=OUT, stationary_since=0.0)
    assert m.live_state(1)["items"] == []
    assert services.types().count("zone_exit") == 0          # waits for a possible re-id
    feed(m, range(35, 61), bbox=OUT, stationary_since=0.0)    # 60 − 29 > 30 s window
    assert services.types().count("zone_exit") == 1


# ---------------------------------------------------------------- snapshots and lifecycle

def test_snapshots_at_start_and_flag(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 62), bbox=IN, stationary_since=0.0)
    assert services.reasons() == ["violation_start", "violation"]
    v = violations(m)[0]
    assert v.snapshot_ids == [1, 2]
    ev = [e for e in services.events if e.type == "violation_candidate"][0]
    assert ev.snapshot_ids == [1, 2] and ev.data["violation_id"] == v.id
    assert ev.module == "yellow_line" and ev.zone_id == 10
    assert ev.attrs is not None


def test_violation_end_on_drive_off(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 90), bbox=IN, stationary_since=0.0)
    feed(m, range(90, 95), bbox=IN2, stationary_since=None)
    assert violations(m)[0].ended_ts is None                 # held for the re-id window
    feed(m, range(95, 122), bbox=IN2, stationary_since=None)  # 121 − 90 > 30
    v = violations(m)[0]
    assert v.ended_ts == 90 and v.duration_s == 90


def test_violation_end_when_track_ends(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 80), bbox=IN, stationary_since=0.0)
    t = make_track(ts=80, bbox=IN, stationary_since=0.0)
    m.on_update(make_update(1, 81, [], ended=[t]))
    assert violations(m)[0].ended_ts is None                 # held for the re-id window
    m.on_update(make_update(1, 109, []))
    v = violations(m)[0]
    assert v.ended_ts is None
    m.on_update(make_update(1, 111.5, []))                  # 111.5 − 81 (track ended) > 30
    v = violations(m)[0]
    assert v.ended_ts == 79 and v.duration_s == 79
    assert "zone_exit" in services.types()


# ---------------------------------------------------------------- tracker id churn

def test_reid_same_box_continues_one_violation(services):
    services.settings["yl"]["grace_1_4"] = 20
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 30), track_id=1, bbox=IN, stationary_since=0.0)           # flagged at 21
    m.on_update(make_update(1, 30, [], ended=[make_track(track_id=1, ts=30, bbox=IN)]))
    # 5 s later the tracker hands the same parked car a new id
    near = (103, 98, 204, 201)
    feed(m, range(34, 40), track_id=2, bbox=near, stationary_since=None)   # not still yet
    feed(m, range(40, 80), track_id=2, bbox=near, stationary_since=40.0)
    m.on_update(make_update(1, 80, [], ended=[make_track(track_id=2, ts=80, bbox=near)]))
    feed(m, range(85, 120), track_id=3, bbox=IN, stationary_since=85.0)
    m.on_update(make_update(1, 120, [], ended=[make_track(track_id=3, ts=120, bbox=IN)]))
    m.on_update(make_update(1, 151, []))
    vs = violations(m)
    assert len(vs) == 1
    v = vs[0]
    assert v.started_ts == 0 and v.ended_ts == 119 and v.duration_s == 119
    assert services.reasons().count("violation_start") == 1
    assert services.types().count("violation_candidate") == 1
    assert services.types().count("zone_enter") == 1 and services.types().count("zone_exit") == 1


def test_reid_counting_record_keeps_its_timer(services):
    m = make_module(services, "yellow_1_4")                   # 60 s limit
    feed(m, range(0, 40), track_id=1, bbox=IN, stationary_since=0.0)
    m.on_update(make_update(1, 40, [], ended=[make_track(track_id=1, ts=40, bbox=IN)]))
    feed(m, range(45, 62), track_id=2, bbox=IN, stationary_since=45.0)
    vs = violations(m)
    assert len(vs) == 1 and vs[0].started_ts == 0 and vs[0].flagged_ts == 61


def test_reid_different_box_gives_two_violations(services):
    services.settings["yl"]["grace_1_4"] = 20
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 30), track_id=1, bbox=IN, stationary_since=0.0)
    m.on_update(make_update(1, 30, [], ended=[make_track(track_id=1, ts=30, bbox=IN)]))
    other = (500, 300, 600, 400)                               # another car elsewhere in the zone
    feed(m, range(35, 70), track_id=2, bbox=other, stationary_since=35.0)
    m.on_update(make_update(1, 70, []))
    vs = violations(m)
    assert len(vs) == 2
    assert vs[0].started_ts == 0 and vs[0].ended_ts == 29
    assert vs[1].started_ts == 35
    assert services.reasons().count("violation_start") == 2


def test_reid_window_setting(services):
    services.settings["yl"]["grace_1_4"] = 20
    services.settings["yl"]["reid_window_s"] = 3
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 30), track_id=1, bbox=IN, stationary_since=0.0)
    m.on_update(make_update(1, 30, [], ended=[make_track(track_id=1, ts=30, bbox=IN)]))
    feed(m, range(35, 70), track_id=2, bbox=IN, stationary_since=35.0)
    assert len(violations(m)) == 2


def test_reid_clearly_different_look_gives_two_violations(services):
    """Same spot, but the new car is red where the old one was white: not the same car."""
    services.settings["yl"]["grace_1_4"] = 20
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 30), track_id=1, bbox=IN, stationary_since=0.0, colour=Colour.white)
    m.on_update(make_update(1, 30, [], ended=[make_track(track_id=1, ts=30, bbox=IN)]))
    feed(m, range(35, 70), track_id=2, bbox=IN, stationary_since=35.0, colour=Colour.red)
    m.on_update(make_update(1, 70, []))
    vs = violations(m)
    assert len(vs) == 2 and vs[0].colour == "white" and vs[1].colour == "red"


def test_reid_same_look_or_unknown_look_still_continues(services):
    services.settings["yl"]["grace_1_4"] = 20
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 30), track_id=1, bbox=IN, stationary_since=0.0, colour=Colour.white)
    m.on_update(make_update(1, 30, [], ended=[make_track(track_id=1, ts=30, bbox=IN)]))
    feed(m, range(35, 50), track_id=2, bbox=IN, stationary_since=35.0, colour=Colour.silver)   # same family
    m.on_update(make_update(1, 50, [], ended=[make_track(track_id=2, ts=50, bbox=IN)]))
    feed(m, range(55, 70), track_id=3, bbox=IN, stationary_since=55.0, attrs=False)            # not described yet
    assert len(violations(m)) == 1


def test_adopted_track_that_turns_out_to_look_different_splits_again(services):
    """The attribute model runs a little after the track appears: a late 'red' on a record that
    just took over a white car's violation means it was another car."""
    services.settings["yl"]["grace_1_4"] = 20
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 30), track_id=1, bbox=IN, stationary_since=0.0, colour=Colour.white)
    m.on_update(make_update(1, 30, [], ended=[make_track(track_id=1, ts=30, bbox=IN)]))
    feed(m, range(35, 40), track_id=2, bbox=IN, stationary_since=35.0, attrs=False)
    assert len(violations(m)) == 1
    feed(m, range(40, 70), track_id=2, bbox=IN, stationary_since=35.0, colour=Colour.red)
    vs = violations(m)
    assert len(vs) == 2 and vs[0].ended_ts == 29 and vs[1].started_ts == 35


def test_live_state_shape(services):
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 10), bbox=IN, stationary_since=0.0)
    st = m.live_state(1)
    assert st["camera_id"] == 1
    item = st["items"][0]
    assert set(item) >= {"zone_id", "track_id", "elapsed_s", "limit_s", "state"}
    assert item["plate"] is None          # no plate read yet
    assert item["state"] == "counting" and item["elapsed_s"] == 9 and item["limit_s"] == 60
    assert m.live_state(None)["timers"][0]["camera_id"] == 1
    assert m.live_state(2)["items"] == []


# ---------------------------------------------------------------- fine

def _flag_once(m, t0):
    feed(m, [t0 + i for i in range(0, 62)], bbox=IN, stationary_since=float(t0))
    m.on_update(make_update(1, t0 + 70, [], ended=[make_track(ts=t0 + 70, bbox=IN)]))
    return violations(m)[-1]


def _confirm(m, vid):
    with Session(m.engine) as s:
        v = s.get(YLViolation, vid)
        v.status = "confirmed"
        s.add(v)
        s.commit()


def test_no_repeat_surcharge_without_plates(services):
    m = make_module(services, "yellow_1_4")
    v1 = _flag_once(m, 0)
    _confirm(m, v1.id)
    v2 = _flag_once(m, 100 * 86400)
    assert v2.repeat is False and v2.fine_mrp == 5 and v2.fine_kzt == 5 * 4325


def test_mrp_from_settings(services):
    services.settings["mrp_kzt"] = 5000
    m = make_module(services, "yellow_1_4")
    v = _flag_once(m, 0)
    assert v.fine_kzt == 25000


def test_new_id_at_the_spot_inside_jitter_takes_the_record_over(services):
    services.settings["yl"]["grace_1_4"] = 20
    m = make_module(services, "yellow_1_4")
    feed(m, range(0, 30), track_id=1, bbox=IN, stationary_since=0.0)           # flagged at 21
    # the id changes at once: track 1 just stops being reported (no ended yet), track 2 stands there
    feed(m, range(30, 60), track_id=2, bbox=IN, stationary_since=30.0)
    m.on_update(make_update(1, 60, [], ended=[make_track(track_id=2, ts=60, bbox=IN)]))
    m.on_update(make_update(1, 100, []))
    vs = violations(m)
    assert len(vs) == 1 and vs[0].started_ts == 0
    assert services.types().count("violation_candidate") == 1
