"""Parking module: occupancy hysteresis, sessions, gates and cross-camera merge."""
from __future__ import annotations

import pytest
from sqlmodel import Session, select

from engine.types import Colour, Zone
from mod_fixtures import FakeServices, make_track, make_update, square
from modules.parking import create_module
from modules.parking.models import PKSession

SPACE_CAM, GATE_CAM = 3, 4
PARKED = (50, 50, 250, 250)            # bottom half (50..250 × 150..250) fully inside space 0..300
T0 = 1_764_150_000.0


def make_module(services: FakeServices, gate_params=None):
    services.zones_by_cam[SPACE_CAM] = [
        Zone(id=30, camera_id=SPACE_CAM, kind="space", label="A-01", polygon=square(0, 0, 300, 300),
             params={"tag": "regular"}),
        Zone(id=31, camera_id=SPACE_CAM, kind="space", label="A-02", polygon=square(400, 0, 700, 300),
             params={"tag": "disabled"}),
    ]
    services.zones_by_cam[GATE_CAM] = [
        Zone(id=40, camera_id=GATE_CAM, kind="gate", label="Entry", polygon=[(0, 500), (1000, 500)],
             params=gate_params or {"direction": "both", "in_side": "right"}),
    ]
    m = create_module()
    m.start(services)
    return m


def park(m, t_from, t_to, step=1, still_since=None, cam=SPACE_CAM, **kw):
    kw.setdefault("bbox", PARKED)
    for ts in range(int(t_from), int(t_to), step):
        ts = float(ts)
        m.on_update(make_update(cam, ts, [make_track(camera_id=cam, ts=ts,
                                                     stationary_since=t_from if still_since is None else still_since,
                                                     **kw)]))


def empty(m, t_from, t_to, cam=SPACE_CAM):
    for ts in range(int(t_from), int(t_to)):
        m.on_update(make_update(cam, float(ts), []))


def sessions(m) -> list[PKSession]:
    with Session(m.engine) as s:
        return list(s.exec(select(PKSession).order_by(PKSession.id)).all())


def cross(m, ts, inbound=True, track_id=7, **kw):
    """Two frames of a car on the gate camera crossing the line y=500."""
    y_a, y_b = (400, 600) if inbound else (600, 400)
    for i, y in enumerate((y_a, y_b)):
        m.on_update(make_update(GATE_CAM, ts + i, [make_track(
            camera_id=GATE_CAM, track_id=track_id, ts=ts + i, bbox=(450, y - 80, 550, y), **kw)]))


# ---------------------------------------------------------------- occupancy hysteresis

def test_space_occupied_after_one_second_by_default(services):
    m = make_module(services)
    park(m, 0, 1)                                  # stationary since 0, seen at 0
    assert sessions(m) == []
    park(m, 1, 2, still_since=0)                   # 1 s still
    [s] = sessions(m)
    assert s.entry_ts == 0 and s.exit_ts is None
    empty(m, 2, 4)                                 # gone: freed 1 s after it was last seen
    [s] = sessions(m)
    assert s.exit_ts == 1 and s.closed_by == "space"


def test_space_needs_ten_seconds_still(services):
    services.settings["pk.occupy_s"] = 10          # the delays are settings; this checks the hysteresis
    services.settings["pk.free_s"] = 10
    m = make_module(services)
    park(m, 0, 10)                                 # stationary 0..9 s
    assert sessions(m) == []
    park(m, 10, 11, still_since=0)                 # 10 s
    [s] = sessions(m)
    assert s.space_zone_id == 30 and s.entry_ts == 0 and s.exit_ts is None
    assert s.vehicle_cls == "car" and s.colour == "white"
    assert services.types("parking")[:2] == ["space_occupied", "session_open"]
    assert services.reasons() == ["space_occupied"]
    assert s.entry_snapshot_id == 1


def test_space_free_needs_ten_seconds_absent(services):
    services.settings["pk.occupy_s"] = 10
    services.settings["pk.free_s"] = 10
    m = make_module(services)
    park(m, 0, 30)
    empty(m, 30, 39)                               # absent 30..38: last seen 29, 9 s
    assert sessions(m)[0].exit_ts is None
    park(m, 39, 60, still_since=0)                 # back: same session continues
    assert len(sessions(m)) == 1
    empty(m, 60, 70)                               # at 69: 10 s since 59
    [s] = sessions(m)
    assert s.exit_ts == 59 and s.closed_by == "space" and s.exit_snapshot_id is not None
    assert "space_freed" in services.types() and "session_close" in services.types()
    assert services.reasons()[-1] == "space_freed"


def test_moving_car_does_not_occupy(services):
    m = make_module(services)
    for ts in range(0, 60):
        m.on_update(make_update(SPACE_CAM, ts, [make_track(camera_id=SPACE_CAM, ts=ts, bbox=PARKED,
                                                           stationary_since=None)]))
    assert sessions(m) == []


@pytest.mark.parametrize("x_shift,occupied", [(-190, False), (-170, True)])
def test_overlap_threshold(services, x_shift, occupied):
    # box 200 wide; shifted left, (250 + shift) px of it stay inside: 60 px = 30 %, 80 px = 40 %
    m = make_module(services)
    bbox = (50 + x_shift, 50, 250 + x_shift, 250)
    park(m, 0, 12, bbox=bbox)
    assert bool(sessions(m)) is occupied


def test_track_id_switch_keeps_session(services):
    m = make_module(services)
    park(m, 0, 20, track_id=1)
    park(m, 20, 40, track_id=2, still_since=19)
    [s] = sessions(m)
    assert s.exit_ts is None
    assert m._spaces[(SPACE_CAM, 30)].track_id == 2


def test_two_spaces_one_car_each(services):
    m = make_module(services)
    for ts in range(0, 12):
        m.on_update(make_update(SPACE_CAM, ts, [
            make_track(camera_id=SPACE_CAM, track_id=1, ts=ts, bbox=PARKED, stationary_since=0.0),
            make_track(camera_id=SPACE_CAM, track_id=2, ts=ts, bbox=(450, 50, 650, 250), stationary_since=0.0,
                       colour=Colour.red),
        ]))
    assert sorted(s.space_zone_id for s in sessions(m)) == [30, 31]


# ---------------------------------------------------------------- manual category

def test_session_has_no_category_until_an_operator_sets_one(services):
    m = make_module(services)
    park(m, 0, 12)
    assert sessions(m)[0].category is None and m.live_state(None)["items"][0]["plate"] is None


def test_set_category_changes_the_tariff_multiplier(services):
    m = make_module(services)
    park(m, T0, T0 + 20)
    [s] = sessions(m)
    services.clock = T0 + 3600
    assert m.dto(s, services.clock)["amount_kzt"] == 200
    m.set_category(s.id, "subscriber")                      # multiplier 0 = free
    assert m.dto(sessions(m)[0], services.clock)["amount_kzt"] == 0
    m.set_category(s.id, None)
    assert sessions(m)[0].category is None and m.dto(sessions(m)[0], services.clock)["amount_kzt"] == 200
    assert m.set_category(999, "taxi") is None


# ---------------------------------------------------------------- gates (no plates: time + appearance)

def test_gate_pre_session_merges_into_the_next_space_session(services):
    m = make_module(services)
    cross(m, T0)
    assert services.reasons() == ["gate_in"]
    park(m, T0 + 120, T0 + 135)
    [s] = sessions(m)
    assert s.entry_ts == T0 + 1 and s.gate_in_ts == T0 + 1   # second frame is the crossing
    assert s.entry_snapshot_id == 1 and s.space_snapshot_id == 2
    open_ev = [e for e in services.events if e.type == "session_open"][0]
    assert open_ev.data["via_gate"] is True and m._pre == []


def test_gate_pre_sessions_are_taken_first_in_first_out(services):
    m = make_module(services)
    cross(m, T0, track_id=7)
    cross(m, T0 + 30, track_id=8)
    park(m, T0 + 100, T0 + 115, bbox=PARKED)                                  # space A-01
    park(m, T0 + 120, T0 + 135, bbox=(450, 50, 650, 250), track_id=2)         # space A-02
    by_space = {s.space_zone_id: s for s in sessions(m)}
    assert by_space[30].gate_in_ts == T0 + 1 and by_space[31].gate_in_ts == T0 + 31


def test_gate_pre_session_of_a_clearly_different_car_is_skipped(services):
    m = make_module(services)
    cross(m, T0, colour=Colour.red)                   # a red car came in ...
    park(m, T0 + 60, T0 + 75)                         # ... a white one parks: not the same car
    [s] = sessions(m)
    assert s.gate_in_ts is None and s.entry_ts == T0 + 60 and len(m._pre) == 1


def test_gate_pre_session_with_unknown_look_still_merges(services):
    m = make_module(services)
    cross(m, T0, attrs=False)
    park(m, T0 + 60, T0 + 75)
    assert sessions(m)[0].gate_in_ts == T0 + 1


def test_no_merge_after_ten_minutes(services):
    m = make_module(services)
    cross(m, T0)
    park(m, T0 + 700, T0 + 715)
    assert sessions(m)[0].gate_in_ts is None


def test_gate_out_closes_open_session_whose_car_is_gone(services):
    m = make_module(services)
    park(m, T0, T0 + 20)
    cross(m, T0 + 3600, inbound=False)
    [s] = sessions(m)
    assert s.exit_ts == T0 + 3601 and s.closed_by == "gate" and s.amount_kzt == 204
    assert services.reasons()[-1] == "gate_out"
    gate_ev = [e for e in services.events if e.type == "gate_cross"][-1]
    assert gate_ev.data["direction"] == "out" and gate_ev.data["session_id"] == s.id
    assert not m._spaces[(SPACE_CAM, 30)].occupied      # the space is free again


def test_gate_out_does_not_close_a_car_that_is_still_in_its_space(services):
    m = make_module(services)
    park(m, T0, T0 + 20)
    m.on_update(make_update(SPACE_CAM, T0 + 20, [make_track(camera_id=SPACE_CAM, ts=T0 + 20, bbox=PARKED,
                                                            stationary_since=T0)]))
    cross(m, T0 + 21, inbound=False)                  # somebody else drives out
    assert sessions(m)[0].exit_ts is None
    assert [e for e in services.events if e.type == "gate_cross"][-1].data.get("session_id") is None


def test_gate_out_takes_the_session_that_lost_its_car_most_recently(services):
    m = make_module(services)
    for ts in range(int(T0), int(T0 + 30)):           # two cars park
        m.on_update(make_update(SPACE_CAM, float(ts), [
            make_track(camera_id=SPACE_CAM, track_id=1, ts=ts, bbox=PARKED, stationary_since=T0),
            make_track(camera_id=SPACE_CAM, track_id=2, ts=ts, bbox=(450, 50, 650, 250), stationary_since=T0)]))
    for ts in range(int(T0 + 30), int(T0 + 60)):      # car 1 leaves first, car 2 30 s later
        m.on_update(make_update(SPACE_CAM, float(ts), [
            make_track(camera_id=SPACE_CAM, track_id=2, ts=ts, bbox=(450, 50, 650, 250), stationary_since=T0)]))
    empty(m, T0 + 60, T0 + 80)
    by_space = {s.space_zone_id: s for s in sessions(m)}
    assert all(s.closed_by == "space" for s in by_space.values())
    cross(m, T0 + 90, inbound=False)
    by_space = {s.space_zone_id: s for s in sessions(m)}
    assert by_space[31].closed_by == "gate" and by_space[30].closed_by == "space"


def test_gate_out_skips_a_session_of_a_clearly_different_car(services):
    m = make_module(services)
    park(m, T0, T0 + 20, colour=Colour.red)
    cross(m, T0 + 100, inbound=False, colour=Colour.blue)
    assert sessions(m)[0].exit_ts is None


def test_gate_out_extends_session_closed_by_space(services):
    m = make_module(services)
    park(m, T0, T0 + 1800, step=5)
    empty(m, T0 + 1800, T0 + 1815)
    assert sessions(m)[0].closed_by == "space"
    cross(m, T0 + 1900, inbound=False)
    s = sessions(m)[0]
    assert s.closed_by == "gate" and s.exit_ts == T0 + 1901


def test_gate_out_ignores_a_space_freed_long_ago(services):
    m = make_module(services)
    park(m, T0, T0 + 20)
    empty(m, T0 + 20, T0 + 31)
    cross(m, T0 + 3000, inbound=False)
    assert sessions(m)[0].closed_by == "space"


def test_gate_direction_filter(services):
    m = make_module(services, gate_params={"direction": "in", "in_side": "right"})
    park(m, T0, T0 + 20)
    cross(m, T0 + 100, inbound=False)
    assert sessions(m)[0].exit_ts is None
    assert "gate_cross" not in services.types()


def test_gate_in_side_left(services):
    m = make_module(services, gate_params={"direction": "both", "in_side": "left"})
    cross(m, T0, inbound=False)          # moving up = towards the left side
    ev = [e for e in services.events if e.type == "gate_cross"][0]
    assert ev.data["direction"] == "in"


def test_presessions_expire_on_tick(services):
    m = make_module(services)
    cross(m, T0)
    assert len(m._pre) == 1
    m.on_tick(T0 + 601 + 1)
    assert m._pre == []


# ---------------------------------------------------------------- live state and restart

def test_live_state_and_running_amount(services):
    m = make_module(services)
    park(m, T0, T0 + 20)
    services.clock = T0 + 15 * 60 + 1
    st = m.live_state(None)
    [item] = st["sessions"]
    assert item["state"] == "billable" and item["amount_kzt"] == 54
    services.clock = T0 + 60
    assert m.live_state(SPACE_CAM)["items"][0]["state"] == "grace"
    assert m.live_state(99)["items"] == []


def test_recently_closed_sessions_stay_in_items(services):
    m = make_module(services)
    park(m, T0, T0 + 20)
    empty(m, T0 + 20, T0 + 31)
    services.clock = T0 + 100
    st = m.live_state(None)
    assert len(st["items"]) == 1 and st["items"][0]["state"] == "closed" and st["sessions"] == []
    services.clock = T0 + 2000
    assert m.live_state(None)["items"] == []


def test_restart_restores_occupied_spaces(services):
    m = make_module(services)
    park(m, T0, T0 + 20)
    m2 = create_module()
    services.settings["_db_engine"] = m.engine
    m2.start(services)
    assert m2._spaces[(SPACE_CAM, 30)].occupied
    empty(m2, T0 + 100, T0 + 111)
    assert sessions(m2)[0].exit_ts is not None
