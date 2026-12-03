"""Round-2 regressions: yellow-line adoption identity, hidden ghosts, parking swap / manual close /
removed zones."""
from __future__ import annotations

from types import SimpleNamespace

from sqlmodel import Session, select

from engine.types import Colour, Zone
from mod_fixtures import FakeServices, make_track, make_update, square
from modules.parking import create_module as pk_create
from modules.parking.models import PKSession
from modules.yellow_line import create_module as yl_create
from modules.yellow_line.models import YLViolation

T0 = 1_764_150_000.0
BOX = (100, 100, 300, 250)


def yl_module(kind="yellow_1_17"):
    s = FakeServices()
    s.zones_by_cam[1] = [Zone(id=10, camera_id=1, kind=kind, label="z", polygon=square(0, 0, 600, 400), params={})]
    m = yl_create()
    m.start(s)
    return s, m


def yl_rows(m):
    with Session(m.engine) as ss:
        return list(ss.exec(select(YLViolation).order_by(YLViolation.id)).all())


def park_and_drive_off(m):
    for t in range(0, 60):
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, BOX, ts=T0 + t, stationary_since=T0)]))
    for k, t in enumerate(range(60, 66)):
        x = 100 + 60 * k
        bb = (x, 100 + 80 * k, x + 200, 250 + 80 * k)
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, bb, ts=T0 + t)]))
    m.on_update(make_update(1, T0 + 66, [], ended=[make_track(1, 1, (900, 900, 1000, 1000), ts=T0 + 66)]))


# ---------------------------------------------------------------- N1
def test_other_car_does_not_inherit_a_departed_violation():
    """A (white) drives off; B (red) stops on the same spot after 5 / 15 / 25 s. B's look may only be
    known after a few frames (the attribute model is slower than the tracker)."""
    for gap, described_at_once in ((5, False), (15, True), (25, True)):
        s, m = yl_module()
        park_and_drive_off(m)
        tb = 66 + gap
        for t in range(tb, tb + 20):
            seen = described_at_once or t >= tb + 5
            m.on_update(make_update(1, T0 + t, [make_track(1, 2, (105, 102, 305, 252), ts=T0 + t,
                                                           stationary_since=T0 + tb, colour=Colour.red,
                                                           attrs=seen)]))
        (a,) = yl_rows(m)
        assert a.colour == "white" and a.ended_ts is not None and a.ended_ts <= T0 + 66
        live = m.live_state(1)["items"]
        assert len(live) == 1 and live[0]["elapsed_s"] < 25 and live[0]["state"] == "counting"


def test_id_churn_still_continues_violation():
    s, m = yl_module()
    for t in range(0, 50):
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, BOX, ts=T0 + t, stationary_since=T0)]))
    m.on_update(make_update(1, T0 + 50, [], ended=[make_track(1, 1, BOX, ts=T0 + 49)]))
    for t in range(51, 80):
        m.on_update(make_update(1, T0 + t, [make_track(1, 2, BOX, ts=T0 + t, stationary_since=T0 + 51,
                                                       first_ts=T0 + 51)]))
    (v,) = yl_rows(m)
    assert v.ended_ts is None


def test_adopted_then_different_look_splits_again():
    s, m = yl_module()
    for t in range(0, 50):
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, BOX, ts=T0 + t, stationary_since=T0)]))
    m.on_update(make_update(1, T0 + 50, [], ended=[make_track(1, 1, BOX, ts=T0 + 49)]))
    for t in range(51, 70):
        m.on_update(make_update(1, T0 + t, [make_track(1, 2, BOX, ts=T0 + t, stationary_since=T0 + 51,
                                                       first_ts=T0 + 51, colour=Colour.red, attrs=t >= 55)]))
    (v,) = yl_rows(m)
    assert v.ended_ts is not None
    assert m.live_state(1)["items"][0]["elapsed_s"] < 20


def test_orphan_past_window_is_not_adopted():
    s, m = yl_module(kind="yellow_1_4")
    for t in range(0, 70):
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, BOX, ts=T0 + t, stationary_since=T0)]))
    for t in range(70, 76):          # stationarity drops in place for more than the jitter
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, BOX, ts=T0 + t)]))
    m.on_update(make_update(1, T0 + 107, [make_track(1, 2, BOX, ts=T0 + 107, stationary_since=T0 + 107,
                                                     first_ts=T0 + 107)]))
    v1 = yl_rows(m)[0]
    assert v1.ended_ts is not None
    assert m.live_state(1)["items"][0]["elapsed_s"] == 0.0


# ---------------------------------------------------------------- N3 / N2
def test_hidden_ghost_does_not_run_a_timer():
    s, m = yl_module()
    for t in range(0, 10):
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, BOX, ts=T0 + t, stationary_since=T0)]))
    for t in range(10, 120):         # reported but never seen again
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, BOX, ts=T0 + 9, stationary_since=T0)]))
    assert yl_rows(m) == []


def test_hidden_duplicate_track_does_not_flag_a_second_violation():
    s, m = yl_module()
    for t in range(0, 40):
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, BOX, ts=T0 + t, stationary_since=T0)]))
    for t in range(40, 100):         # old id hidden, a new id (inheriting stationary_since) is seen
        m.on_update(make_update(1, T0 + t, [
            make_track(1, 1, BOX, ts=T0 + 39, stationary_since=T0),
            make_track(1, 2, BOX, ts=T0 + t, stationary_since=T0, first_ts=T0 + 40)]))
    assert len(yl_rows(m)) == 1


def test_long_hidden_then_same_track_ended_still_continues():
    s, m = yl_module(kind="yellow_1_4")
    for t in range(0, 70):
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, BOX, ts=T0 + t, stationary_since=T0)]))
    for t in range(70, 110):         # hidden 40 s, then the tracker ends it
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, BOX, ts=T0 + 69, stationary_since=T0)]))
    m.on_update(make_update(1, T0 + 110, [], ended=[make_track(1, 1, BOX, ts=T0 + 69)]))
    for t in range(111, 125):
        m.on_update(make_update(1, T0 + t, [make_track(1, 2, BOX, ts=T0 + t, stationary_since=T0 + 111,
                                                       first_ts=T0 + 111)]))
    (v,) = yl_rows(m)
    assert v.ended_ts is None


# ---------------------------------------------------------------- parking
def pk_module():
    s = FakeServices()
    s.zones_by_cam[3] = [Zone(id=30, camera_id=3, kind="space", label="A-01", polygon=square(0, 0, 300, 300), params={}),
                         Zone(id=31, camera_id=3, kind="space", label="A-02", polygon=square(400, 0, 700, 300), params={})]
    m = pk_create()
    m.start(s)
    return s, m


def pk_rows(m):
    with Session(m.engine) as ss:
        return list(ss.exec(select(PKSession).order_by(PKSession.id)).all())


PBOX = (50, 50, 250, 250)


def pk_run(m, frames, look_at):
    """Car 1 stands still; it is hidden (reported at its last box) for frames 20-24; `look_at(i)`
    gives the colour it shows at frame i."""
    last = T0
    for i in range(frames):
        ts = T0 + i
        if 20 <= i < 25:
            tr = make_track(3, 1, PBOX, ts=last, stationary_since=T0, first_ts=T0)
        else:
            last = ts
            tr = make_track(3, 1, PBOX, ts=ts, stationary_since=T0, colour=look_at(i), first_ts=T0)
        m.on_update(make_update(3, ts, [tr]))


def test_single_odd_frame_after_a_gap_does_not_split():
    for at in (25, 26, 1800):
        s, m = pk_module()
        pk_run(m, 2000 if at == 1800 else 60, lambda i, at=at: Colour.red if i == at else Colour.white)
        assert len(pk_rows(m)) == 1


def test_late_flip_long_after_the_gap_does_not_split():
    s, m = pk_module()
    pk_run(m, 200, lambda i: Colour.red if i >= 100 else Colour.white)
    assert len(pk_rows(m)) == 1


def test_real_swap_right_after_the_gap_still_splits():
    s, m = pk_module()
    pk_run(m, 60, lambda i: Colour.red if i >= 25 else Colour.white)
    rows = pk_rows(m)
    assert [r.colour for r in rows] == ["white", "red"] and rows[0].exit_ts == T0 + 19


def test_manual_close_ignores_reid_successor_born_still():
    s, m = pk_module()
    for i in range(30):
        m.on_update(make_update(3, T0 + i, [make_track(3, 1, PBOX, ts=T0 + i, stationary_since=T0, first_ts=T0)]))
    s.clock = T0 + 30
    m.manual_close(pk_rows(m)[0].id)
    for i in range(30, 35):
        m.on_update(make_update(3, T0 + i, [make_track(3, 1, PBOX, ts=T0 + i, stationary_since=T0, first_ts=T0)]))
    for i in range(35, 80):
        m.on_update(make_update(3, T0 + i, [make_track(3, 7, PBOX, ts=T0 + i, stationary_since=T0 + 35,
                                                       first_ts=T0 + 35)]))
    assert len(pk_rows(m)) == 1


def _open_session(m, n=30):
    for i in range(n):
        m.on_update(make_update(3, T0 + i, [make_track(3, 1, PBOX, ts=T0 + i, stationary_since=T0)]))


def test_session_closes_when_space_zone_is_deleted_on_next_update():
    s, m = pk_module()
    _open_session(m)
    s.zones_by_cam[3] = s.zones_by_cam[3][1:]
    m.on_update(make_update(3, T0 + 31, []))
    (r,) = pk_rows(m)
    assert r.closed_by == "zone_removed" and r.exit_ts == T0 + 29 and m.live_state(3)["sessions"] == []
    assert "session_close" in s.types("parking")


def test_zones_changed_hook_and_camera_removed_hook_close_sessions():
    s, m = pk_module()
    _open_session(m)
    s.zones_by_cam[3] = s.zones_by_cam[3][1:]
    s.clock = T0 + 100
    m.zones_changed(3, s.zones_by_cam[3])
    assert pk_rows(m)[0].closed_by == "zone_removed"
    s, m = pk_module()
    _open_session(m)
    m.camera_removed(3)
    assert pk_rows(m)[0].closed_by == "zone_removed"


def test_tick_closes_session_of_camera_that_stopped_sending():
    s, m = pk_module()
    _open_session(m)
    s.zones_by_cam[3] = s.zones_by_cam[3][1:]
    m.on_tick(T0 + 100)
    assert pk_rows(m)[0].exit_ts is None          # grace: one missing look is not enough
    m.on_tick(T0 + 110)
    assert pk_rows(m)[0].closed_by == "zone_removed"


def test_tick_keeps_session_while_zone_exists():
    s, m = pk_module()
    _open_session(m)
    for k in range(10):
        m.on_tick(T0 + 100 + k * 10)
    assert pk_rows(m)[0].exit_ts is None


# ---------------------------------------------------------------- runtime (U2 + hooks)
def test_runtime_publishes_final_empty_yl_timers_and_calls_hooks():
    from api.runtime import Runtime
    published = []
    hub = SimpleNamespace(client_count=1, publish=lambda t, d: published.append((t, d)))
    cams = {1: SimpleNamespace(modules=["yellow_line"], enabled=True)}
    items = [{"track_id": 1}]
    fake = SimpleNamespace(
        ctx=SimpleNamespace(hub=hub), cameras=cams, _had_live={},
        active_modules=lambda cid=None: [("yellow_line", object())],
        module_state=lambda n, c: {"timers": list(items)},
        _items=lambda st, key: st.get(key, []),
    )
    Runtime.broadcast_live_state(fake)
    assert published[-1] == ("yl_timers", {"camera_id": 1, "items": items})
    cams[1].enabled = False                       # disabled: clients must clear the stale timers once
    Runtime.broadcast_live_state(fake)
    assert published[-1] == ("yl_timers", {"camera_id": 1, "items": []})
    n = len(published)
    Runtime.broadcast_live_state(fake)
    assert len(published) == n
    cams[1].enabled, cams[1].modules = True, []   # lost the module
    items[:] = []
    del fake._had_live["yl:1"]
    fake._had_live["yl:1"] = True
    Runtime.broadcast_live_state(fake)
    assert published[-1] == ("yl_timers", {"camera_id": 1, "items": []})
