"""Yellow Line: plates on violations, repeat fines (КоАП 597), the violation_candidate event contract
and the false-fine guards (bus flicker, paid space over a yellow zone, lane congestion, plate churn)."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlmodel import Session, select

from engine.types import PlateRead, VehicleClass, Zone
from mod_fixtures import FakeServices, make_track, make_update, square
from modules.common.plates import contradicts, normalize, same
from modules.common.runtime import get_engine
from modules.yellow_line import create_module
from modules.yellow_line.models import YLViolation

IN = (100, 100, 200, 200)
OTHER = (500, 100, 600, 200)
DAY = 86400.0


def make_module(services: FakeServices, kind="yellow_1_4", params=None, extra_zones=()):
    services.zones_by_cam[1] = [Zone(id=10, camera_id=1, kind=kind, label="Abay 1",
                                     polygon=square(0, 0, 1000, 1000), params=params or {})] + list(extra_zones)
    m = create_module()
    m.start(services)
    return m


def car(ts, plate=None, conf=0.95, **kw):
    t = make_track(ts=ts, **kw)
    if plate is not None:
        t.plate = PlateRead(text=plate, conf=conf, valid_kz=True)
    return t


def stand(m, t0, secs, plate=None, conf=0.95, track_id=1, bbox=IN, end=True, **kw):
    """A car stands still from t0 for `secs` seconds, then its track ends."""
    for i in range(secs):
        m.on_update(make_update(1, t0 + i, [car(t0 + i, plate, conf, track_id=track_id, bbox=bbox,
                                                stationary_since=float(t0), **kw)]))
    if end:
        m.on_update(make_update(1, t0 + secs + 60, [], ended=[make_track(track_id=track_id, ts=t0 + secs,
                                                                          bbox=bbox)]))


def rows(m) -> list[YLViolation]:
    with Session(m.engine) as s:
        return list(s.exec(select(YLViolation).order_by(YLViolation.id)).all())


def candidates(services):
    return [e for e in services.events if e.type == "violation_candidate"]


def set_status(m, vid, status):
    with Session(m.engine) as s:
        v = s.get(YLViolation, vid)
        v.status = status
        s.add(v)
        s.commit()


# ---------------------------------------------------------------- helpers

def test_plate_helpers():
    assert normalize(" 123 abc-02 ") == "123ABC02"
    assert normalize("123АВС02") == "123ABC02"          # Cyrillic look-alikes
    assert normalize("NA") is None and normalize("") is None and normalize(None) is None
    assert same("123ABC02", "123ABC07") and not same("123ABC02", None)
    assert contradicts("123ABC02", "777XYZ01") and not contradicts("123ABC02", "123ABG02")


# ---------------------------------------------------------------- plate on the violation

def test_violation_keeps_the_best_plate_read(services):
    m = make_module(services)
    for i in range(80):
        p, c = ("123ABC02", 0.80) if i < 20 else (("123ABC02", 0.96) if i < 30 else ("NA", 0.99))
        m.on_update(make_update(1, i, [car(i, p, c, stationary_since=0.0)]))
    v = rows(m)[0]
    assert v.plate == "123ABC02" and abs(v.plate_conf - 0.96) < 1e-6
    assert v.dto()["plate"] == "123ABC02" and v.dto()["plate_conf"] == 0.96
    assert m.live_state(1)["items"][0]["plate"] == "123ABC02"


def test_plate_read_after_the_flag_updates_the_violation(services):
    m = make_module(services)
    for i in range(70):
        m.on_update(make_update(1, i, [car(i, None, stationary_since=0.0)]))
    assert rows(m)[0].plate == "NA"
    assert candidates(services)[0].data["plate"] is None
    for i in range(70, 75):
        m.on_update(make_update(1, i, [car(i, "123ABC02", 0.9, stationary_since=0.0)]))
    v = rows(m)[0]
    assert v.plate == "123ABC02" and v.plate_conf == 0.9 and len(rows(m)) == 1


def test_no_plate_gives_na_and_base_fine(services):
    m = make_module(services)
    stand(m, 0, 70)
    v = rows(m)[0]
    assert v.plate == "NA" and v.dto()["plate"] is None and v.fine_mrp == 5


# ---------------------------------------------------------------- event contract

def test_violation_candidate_event_contract(services):
    m = make_module(services)
    stand(m, 0, 70, plate="123ABC02", conf=0.93)
    [ev] = candidates(services)
    v = rows(m)[0]
    assert ev.module == "yellow_line" and ev.zone_id == 10 and ev.track_id == 1 and ev.camera_id == 1
    assert {"violation_id", "zone_kind", "zone_label", "limit_s", "elapsed_s", "started_ts", "repeat",
            "fine_mrp", "fine_kzt", "plate", "plate_conf"} <= set(ev.data)
    assert ev.data["violation_id"] == v.id
    assert ev.data["zone_kind"] == "yellow_1_4" and ev.data["zone_label"] == "Abay 1"
    assert ev.data["limit_s"] == 60 and ev.data["elapsed_s"] > 60
    assert ev.data["repeat"] is False and ev.data["fine_mrp"] == 5 and ev.data["fine_kzt"] == 5 * 4325
    assert ev.data["plate"] == "123ABC02" and ev.data["plate_conf"] == 0.93
    assert ev.snapshot_ids and ev.attrs is not None
    import json
    json.dumps(ev.data)        # stored on EventRow / sent over WS and Telegram as JSON


# ---------------------------------------------------------------- repeat fine

def test_repeat_within_a_year_by_plate_is_10_mrp(services):
    m = make_module(services)
    stand(m, 0, 70, plate="123ABC02")
    stand(m, 10 * DAY, 70, plate="123ABC02", track_id=2)
    v1, v2 = rows(m)
    assert v1.repeat is False and v1.fine_mrp == 5
    assert v2.repeat is True and v2.fine_mrp == 10 and v2.fine_kzt == 10 * 4325
    ev = candidates(services)[-1]
    assert ev.data["repeat"] is True and ev.data["fine_mrp"] == 10 and ev.data["fine_kzt"] == 43250


def test_repeat_uses_mrp_setting(services):
    services.settings["mrp_kzt"] = 5000
    m = make_module(services)
    stand(m, 0, 70, plate="123ABC02")
    stand(m, DAY, 70, plate="123ABC02", track_id=2)
    assert rows(m)[1].fine_kzt == 50000


def test_no_repeat_after_a_year_or_for_other_plates_or_rejected(services):
    m = make_module(services)
    stand(m, 0, 70, plate="123ABC02")
    stand(m, 366 * DAY, 70, plate="123ABC02", track_id=2)          # more than a year later
    stand(m, 367 * DAY, 70, plate="777XYZ01", track_id=3)          # another car
    assert [v.repeat for v in rows(m)] == [False, False, False]
    set_status(m, rows(m)[1].id, "rejected")
    stand(m, 368 * DAY, 70, plate="123ABC02", track_id=4)          # the only prior offence was rejected
    assert rows(m)[-1].repeat is False and rows(m)[-1].fine_mrp == 5


def test_no_repeat_on_a_weak_plate_read(services):
    m = make_module(services)
    stand(m, 0, 70, plate="123ABC02", conf=0.95)
    stand(m, DAY, 70, plate="123ABC02", conf=0.78, track_id=2)     # below yl.plate_min_conf
    v = rows(m)[-1]
    assert v.plate == "123ABC02" and v.repeat is False and v.fine_mrp == 5
    services.settings["yl"]["plate_min_conf"] = 0.7
    m.settings.clear()
    stand(m, 2 * DAY, 70, plate="123ABC02", conf=0.78, track_id=3)
    assert rows(m)[-1].repeat is True


def test_confirmed_prior_by_any_camera_counts(services):
    m = make_module(services)
    stand(m, 0, 70, plate="123ABC02")
    with Session(m.engine) as s:
        v = s.get(YLViolation, rows(m)[0].id)
        v.camera_id, v.status = 7, "confirmed"
        s.add(v)
        s.commit()
    stand(m, 30 * DAY, 70, plate="123ABC02", track_id=2)
    assert rows(m)[-1].repeat is True


# ---------------------------------------------------------------- one car, one fine

def test_same_plate_new_track_after_the_reid_window_continues_the_violation(services):
    """The track id churns and the new one is born well after the re-id window (or somewhere the
    box test fails): the plate says it is the same car standing there, so no second fine."""
    m = make_module(services)
    stand(m, 0, 70, plate="123ABC02", track_id=1)             # flagged, track ends at 130
    stand(m, 200, 70, plate="123ABC02", track_id=2, bbox=OTHER, end=False)
    assert len(rows(m)) == 1 and len(candidates(services)) == 1
    v = rows(m)[0]
    assert v.ended_ts is None                                   # reopened: the car still stands there


def test_same_plate_much_later_is_a_new_violation(services):
    m = make_module(services)
    stand(m, 0, 70, plate="123ABC02", track_id=1)
    stand(m, 5000, 70, plate="123ABC02", track_id=2)
    assert len(rows(m)) == 2 and len(candidates(services)) == 2


def test_rejected_violation_is_not_reopened(services):
    m = make_module(services)
    stand(m, 0, 70, plate="123ABC02", track_id=1)
    set_status(m, rows(m)[0].id, "rejected")
    stand(m, 200, 70, plate="123ABC02", track_id=2)
    assert len(rows(m)) == 2


def test_different_plate_at_the_same_spot_is_not_adopted(services):
    """Car A (flagged) disappears; within the re-id window car B with another confident plate stands
    on the same spot: B must not inherit A's violation, and gets its own after its own wait."""
    services.settings["yl"]["grace_1_4"] = 20
    m = make_module(services)
    for i in range(30):
        m.on_update(make_update(1, i, [car(i, "123ABC02", track_id=1, stationary_since=0.0)]))
    m.on_update(make_update(1, 30, [], ended=[make_track(track_id=1, ts=30, bbox=IN)]))
    for i in range(32, 70):
        m.on_update(make_update(1, i, [car(i, "777XYZ01", track_id=2, stationary_since=32.0, first_ts=32.0)]))
    vs = rows(m)
    assert len(vs) == 2
    assert (vs[0].plate, vs[1].plate) == ("123ABC02", "777XYZ01")
    assert vs[1].started_ts == 32.0


def test_same_plate_at_the_spot_is_adopted_with_its_plate(services):
    services.settings["yl"]["grace_1_4"] = 20
    m = make_module(services)
    for i in range(30):
        m.on_update(make_update(1, i, [car(i, "123ABC02", track_id=1, stationary_since=0.0)]))
    m.on_update(make_update(1, 30, [], ended=[make_track(track_id=1, ts=30, bbox=IN)]))
    for i in range(32, 70):
        m.on_update(make_update(1, i, [car(i, None, track_id=2, stationary_since=32.0, first_ts=32.0)]))
    assert len(rows(m)) == 1 and m.live_state(1)["items"][0]["plate"] == "123ABC02"


# ---------------------------------------------------------------- false-fine guards

def test_bus_flicker_on_1_17_does_not_fine_the_bus(services):
    """A bus at the stop is classified bus most of the time, truck for single frames."""
    m = make_module(services, "yellow_1_17")
    for i in range(120):
        cls = VehicleClass.truck if i % 20 == 19 else VehicleClass.bus
        m.on_update(make_update(1, i, [make_track(ts=i, cls=cls, stationary_since=0.0)]))
    assert rows(m) == [] and not candidates(services)


def test_car_on_1_17_still_flagged(services):
    m = make_module(services, "yellow_1_17")
    stand(m, 0, 40)
    assert len(rows(m)) == 1


def test_car_in_a_paid_space_over_a_yellow_zone_is_not_fined(services):
    space = Zone(id=20, camera_id=1, kind="space", label="P1", polygon=square(50, 50, 250, 250))
    m = make_module(services, extra_zones=[space])
    stand(m, 0, 120)                                   # anchor (150, 200) inside the space
    assert rows(m) == []
    stand(m, 1000, 120, bbox=OTHER, track_id=2)        # next to the space: still a violation
    assert len(rows(m)) == 1


def test_space_exemption_can_be_switched_off(services):
    services.settings["yl"]["space_exempt"] = False
    space = Zone(id=20, camera_id=1, kind="space", label="P1", polygon=square(50, 50, 250, 250))
    m = make_module(services, extra_zones=[space])
    stand(m, 0, 120)
    assert len(rows(m)) == 1


def test_queue_in_the_lane_pauses_the_kerb_timer(services):
    """One car stopped on the kerb zone while the drawn traffic lane next to it is jammed."""
    lane = [[0, 1000], [1000, 1000], [1000, 2000], [0, 2000]]
    m = make_module(services, params={"lane": lane})
    for i in range(200):
        tracks = [car(i, track_id=1, stationary_since=0.0)] + [
            make_track(track_id=10 + k, ts=i, bbox=(100 * k, 1300, 100 * k + 90, 1400), stationary_since=0.0)
            for k in range(3)]
        m.on_update(make_update(1, i, tracks))
    assert rows(m) == []
    assert m.live_state(1)["items"][0]["state"] == "paused"


# ---------------------------------------------------------------- storage / overlay / exports

def test_old_database_gets_the_plate_columns():
    from sqlalchemy.pool import StaticPool
    from sqlmodel import create_engine
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE yl_violation (id INTEGER PRIMARY KEY, camera_id INTEGER NOT NULL, "
                       "zone_id INTEGER NOT NULL, zone_kind VARCHAR NOT NULL, track_id INTEGER NOT NULL, "
                       "started_ts FLOAT NOT NULL, flagged_ts FLOAT NOT NULL)"))
        c.execute(text("INSERT INTO yl_violation (camera_id, zone_id, zone_kind, track_id, started_ts, flagged_ts) "
                       "VALUES (1, 10, 'yellow_1_4', 1, 0, 61)"))

    class Svc:
        def setting(self, key, default=None):
            return eng if key == "_db_engine" else default

    get_engine(Svc(), [YLViolation])
    cols = {c["name"] for c in inspect(eng).get_columns("yl_violation")}
    assert {"plate", "plate_conf", "repeat", "fine_mrp", "status", "category"} <= cols
    with Session(eng) as s:
        v = s.exec(select(YLViolation)).one()
        assert v.plate == "NA" and v.plate_conf == 0.0 and v.status == "pending" and v.dto()["plate"] is None


def test_overlay_label_shows_the_plate_only_on_a_violation():
    from api.overlay_labels import yellow_extra
    st = {"timers": [{"track_id": 1, "elapsed_s": 312, "limit_s": 300, "state": "violation", "plate": "123ABC02"},
                     {"track_id": 2, "elapsed_s": 12, "limit_s": 300, "state": "counting", "plate": "777XYZ01"},
                     {"track_id": 3, "elapsed_s": 312, "limit_s": 300, "state": "violation", "plate": None}]}
    ex = yellow_extra(st, 1)
    assert ex[(1, 1)]["text"] == "5:12/5:00 · 123ABC02"
    assert ex[(1, 2)]["text"] == "0:12/5:00"
    assert ex[(1, 3)]["text"] == "5:12/5:00"


def test_csv_pdf_and_filter_carry_the_plate(services):
    m = make_module(services)
    stand(m, 0, 70, plate="123ABC02")
    stand(m, 10 * DAY, 70, plate="777XYZ01", track_id=2)
    app = FastAPI()
    app.include_router(m.router(), prefix="/api/yellow_line")
    c = TestClient(app)
    items = c.get("/api/yellow_line/violations", params={"plate": "123 abc"}).json()["items"]
    assert [v["plate"] for v in items] == ["123ABC02"]
    csv = c.get("/api/yellow_line/violations/export.csv", params={"lang": "ru"}).content.decode("utf-8-sig")
    assert "Госномер" in csv.splitlines()[0] and "123ABC02" in csv and "777XYZ01" in csv
    pdf = c.get(f"/api/yellow_line/violations/{items[0]['id']}/evidence.pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
