"""Parking identity regressions (no plates: time, position and appearance): exit time from the last
real sighting, car swaps on one spot, id churn, manual close, gate hysteresis, testing-mode clock scale."""
from __future__ import annotations

from engine.types import BodyType, Colour
from mod_fixtures import FakeServices, make_track, make_update
from test_pk_module import GATE_CAM, PARKED, SPACE_CAM, cross, empty, make_module, sessions


def frame(m, ts, *tracks, ended=()):
    m.on_update(make_update(SPACE_CAM, float(ts), list(tracks), ended=list(ended)))


def car(ts, track_id=1, colour=Colour.white, still=0.0, first=0.0, last=None, bbox=PARKED, attrs=True,
        body=BodyType.sedan):
    t = make_track(camera_id=SPACE_CAM, track_id=track_id, ts=ts, bbox=bbox, stationary_since=still,
                   colour=colour, body=body, attrs=attrs, first_ts=first)
    if last is not None:
        t.last_ts = float(last)       # a hidden track reported at its last box
    return t


def test_exit_time_is_the_last_real_sighting_not_the_hidden_track():
    m = make_module(FakeServices())
    for ts in range(0, 100):
        frame(m, ts, car(ts))
    for ts in range(100, 130):                # tracker keeps reporting the vanished car for 30 s
        frame(m, ts, car(ts, last=99))
    empty(m, 130, 145)
    (r,) = sessions(m)
    assert r.exit_ts == 99


def test_another_car_on_the_same_spot_after_a_gap_is_a_new_session():
    """QA D5: A leaves at ~100 s, B (a different car) is on the spot at 105 s under the same track id."""
    m = make_module(FakeServices())
    for ts in range(0, 100):
        frame(m, ts, car(ts))
    for ts in range(100, 105):                # hidden
        frame(m, ts, car(ts, last=99))
    for ts in range(105, 200):                # the same track id now looks like a red car
        frame(m, ts, car(ts, colour=Colour.red))
    a, b = sessions(m)
    assert (a.colour, a.exit_ts) == ("white", 99)
    assert (b.colour, b.entry_ts, b.exit_ts) == ("red", 105, None)


def test_swap_needs_a_gap_and_a_clearly_different_look():
    for gap, colour, body in ((0, Colour.red, BodyType.sedan),            # no gap: a colour glitch only
                              (5, Colour.silver, BodyType.sedan),         # same colour family
                              (5, Colour.white, BodyType.hatchback),      # same body group
                              (5, Colour.unknown, BodyType.unknown)):     # nothing known
        m = make_module(FakeServices())
        for ts in range(0, 100):
            frame(m, ts, car(ts))
        for ts in range(100, 100 + gap):
            frame(m, ts, car(ts, last=99))
        for ts in range(100 + gap, 160):
            frame(m, ts, car(ts, colour=colour, body=body))
        assert len(sessions(m)) == 1, (gap, colour, body)


def test_a_single_odd_frame_after_a_gap_is_not_a_swap():
    m = make_module(FakeServices())
    for ts in range(0, 100):
        frame(m, ts, car(ts))
    for ts in range(100, 105):
        frame(m, ts, car(ts, last=99))
    for ts in range(105, 140):
        frame(m, ts, car(ts, colour=Colour.red if ts == 105 else Colour.white))
    assert len(sessions(m)) == 1


def test_swap_long_after_the_gap_is_not_believed():
    m = make_module(FakeServices())
    for ts in range(0, 100):
        frame(m, ts, car(ts))
    for ts in range(100, 105):
        frame(m, ts, car(ts, last=99))
    for ts in range(105, 140):
        frame(m, ts, car(ts, colour=Colour.red if ts >= 125 else Colour.white))
    assert len(sessions(m)) == 1


def test_look_arriving_late_is_stored_on_the_session_and_used_for_swaps():
    m = make_module(FakeServices())
    for ts in range(0, 30):
        frame(m, ts, car(ts, attrs=False))              # the attribute model has not run yet
    assert sessions(m)[0].colour == "unknown"
    for ts in range(30, 60):
        frame(m, ts, car(ts))
    assert sessions(m)[0].colour == "white" and sessions(m)[0].body == "sedan"
    for ts in range(60, 65):
        frame(m, ts, car(ts, last=59))
    for ts in range(65, 90):
        frame(m, ts, car(ts, colour=Colour.black))
    assert [r.colour for r in sessions(m)] == ["white", "black"]


def test_same_car_hidden_keeps_its_session():
    m = make_module(FakeServices())
    for ts in range(0, 60):
        frame(m, ts, car(ts))
    for ts in range(60, 78):
        frame(m, ts, car(ts, last=59))
    for ts in range(78, 140):
        frame(m, ts, car(ts))
    (r,) = sessions(m)
    assert r.exit_ts is None


def test_new_id_for_the_same_parked_car_continues_the_session():
    m = make_module(FakeServices())
    for ts in range(0, 60):
        frame(m, ts, car(ts))
    for ts in range(60, 140):                 # id churn: new track, still from birth, not described yet
        frame(m, ts, car(ts, track_id=2, attrs=False, still=60.0, first=60.0))
    (r,) = sessions(m)
    assert r.exit_ts is None and m._spaces[(SPACE_CAM, 30)].track_id == 2


def test_new_id_that_looks_different_is_another_car():
    m = make_module(FakeServices())
    for ts in range(0, 60):
        frame(m, ts, car(ts))
    for ts in range(60, 140):                 # born still on the spot, but red where the occupant was white
        frame(m, ts, car(ts, track_id=2, colour=Colour.red, still=60.0, first=60.0))
    a, b = sessions(m)
    assert a.exit_ts == 59 and b.colour == "red" and b.track_id == 2


def test_car_that_drove_in_after_the_occupant_left_is_a_new_session():
    m = make_module(FakeServices())
    for ts in range(0, 60):
        frame(m, ts, car(ts))
    for ts in range(60, 63):                  # the occupant drives off
        frame(m, ts, car(ts, still=None))
    for ts in range(63, 66):
        frame(m, ts)
    for ts in range(66, 100):                 # car B drove in (born at 50 far away), stands since 66
        frame(m, ts, car(ts, track_id=2, still=66.0, first=50.0))
    a, b = sessions(m)
    assert a.exit_ts == 62 and b.entry_ts == 66 and b.track_id == 2


def test_manual_close_frees_the_space_for_the_next_car():
    m = make_module(FakeServices())
    for ts in range(0, 40):
        frame(m, ts, car(ts))
    (r,) = sessions(m)
    m.services.clock = 1000.0
    m.manual_close(r.id)
    for ts in range(40, 60):                  # the same car still stands there: no new session
        frame(m, ts, car(ts))
    assert len(sessions(m)) == 1
    frame(m, 60)
    for ts in range(61, 90):                  # the next car gets one
        frame(m, ts, car(ts, track_id=5, colour=Colour.red, still=61.0, first=61.0))
    assert len(sessions(m)) == 2


def test_car_waiting_on_the_gate_line_counts_once():
    services = FakeServices()
    m = make_module(services)
    for i in range(30):                       # anchor jitters ±3 px around y=500
        ts = 10.0 + i
        y = 500 + (3 if i % 2 else -3)
        m.on_update(make_update(GATE_CAM, ts, [make_track(camera_id=GATE_CAM, track_id=7, ts=ts,
                                                          bbox=(450, y - 80, 550, y))]))
    assert services.types().count("gate_cross") == 0
    cross(m, 100.0, inbound=True)
    assert services.types().count("gate_cross") == 1


def test_gate_out_closes_the_session_whose_car_is_gone_not_a_neighbour_still_there():
    services = FakeServices()
    m = make_module(services)
    for ts in range(0, 30):
        frame(m, ts, car(ts),
              make_track(camera_id=SPACE_CAM, track_id=2, ts=ts, bbox=(450, 50, 650, 250),
                         stationary_since=5.0, first_ts=5.0))
    for ts in range(30, 50):                  # car 1 disappears, car 2 stays
        frame(m, ts, make_track(camera_id=SPACE_CAM, track_id=2, ts=ts, bbox=(450, 50, 650, 250),
                                stationary_since=5.0, first_ts=5.0))
    cross(m, 50.0, inbound=False, track_id=9)
    by_space = {r.space_zone_id: r for r in sessions(m)}
    assert by_space[30].closed_by == "gate" and by_space[31].exit_ts is None


def test_testing_mode_scales_physical_tolerances():
    services = FakeServices()
    services.clock_scale = 30.0               # a test job at 30× speed-up
    services.settings["pk.occupy_s"] = 10
    m = make_module(services)
    for ts in range(0, 200, 5):               # car parked: needs occupy_s × 30 = 300 scaled s
        frame(m, ts, car(ts))
    assert sessions(m) == []
    for ts in range(200, 400, 5):
        frame(m, ts, car(ts))
    assert len(sessions(m)) == 1

