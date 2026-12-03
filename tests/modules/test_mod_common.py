"""Shared helpers and protocol conformance."""
from __future__ import annotations

import pytest

from modules.base import Module
from modules.common.geometry import bottom_half_overlap, point_in_polygon, segments_intersect
from modules.common import appearance as ap
from modules.common.runtime import Settings, fmt_dt, fmt_duration, fmt_kzt
from modules.parking import create_module as parking
from modules.yellow_line import create_module as yellow_line


@pytest.mark.parametrize("factory,name,kinds", [
    (yellow_line, "yellow_line", {"yellow_1_4", "yellow_1_10", "yellow_1_17"}),
    (parking, "parking", {"space", "gate"}),
])
def test_modules_follow_protocol(factory, name, kinds):
    m = factory()
    assert isinstance(m, Module)
    assert m.name == name and set(m.zone_kinds) == kinds


def test_point_in_concave_polygon():
    poly = [(0, 0), (10, 0), (10, 10), (5, 4), (0, 10)]     # notch at the top centre
    assert point_in_polygon((2, 2), poly)
    assert not point_in_polygon((5, 8), poly)
    assert not point_in_polygon((11, 5), poly)


def test_bottom_half_overlap():
    sq = [(0, 0), (100, 0), (100, 100), (0, 100)]
    assert bottom_half_overlap((0, 0, 100, 100), sq) == pytest.approx(1.0)
    assert bottom_half_overlap((50, 0, 150, 100), sq) == pytest.approx(0.5)
    assert bottom_half_overlap((0, 80, 100, 180), sq) == 0.0     # bottom half (130..180) outside
    assert bottom_half_overlap((200, 0, 300, 100), sq) == 0.0


def test_segments_intersect():
    assert segments_intersect((5, 0), (5, 10), (0, 5), (10, 5))
    assert not segments_intersect((15, 0), (15, 10), (0, 5), (10, 5))


def test_appearance_only_disproves_identity():
    white_sedan = ("car", "sedan", "white")
    assert not ap.differs(white_sedan, ("car", "sedan", "white"))
    assert not ap.differs(white_sedan, ("car", "sedan", "silver"))       # lighting: same family
    assert not ap.differs(white_sedan, ("truck", "sedan", "white"))      # car/truck flicker is noise
    assert not ap.differs(white_sedan, ("car", "unknown", "unknown"))    # unknown never differs
    assert not ap.differs(white_sedan, None) and not ap.differs(None, None)
    assert ap.differs(white_sedan, ("car", "sedan", "red"))
    assert ap.differs(white_sedan, ("car", "pickup", "white"))
    assert ap.differs(white_sedan, ("bus", "unknown", "white"))
    assert not ap.differs(("car", "suv", "black"), ("car", "crossover", "grey"))


def test_formatting_in_almaty():
    assert fmt_dt(1_764_150_000) == "26.11.2025 14:40:00"
    assert fmt_duration(301) == "5:01" and fmt_duration(3725) == "1:02:05"
    assert fmt_kzt(21625) == "21 625 ₸"


def test_settings_dotted_and_nested():
    class S:
        def setting(self, key, default=None):
            return {"yl": {"grace_1_4": 45}, "mrp_kzt": 4325}.get(key, default)

    st = Settings(S())
    assert st.get("yl.grace_1_4", 60) == 45
    assert st.get("yl.limit_1_10", 300) == 300
    assert st.get("mrp_kzt") == 4325


def test_get_engine_adds_columns_a_newer_model_gained():
    """An existing DB created before YLViolation.category must keep working (no manual migration)."""
    from sqlalchemy import inspect, text
    from sqlalchemy.pool import StaticPool
    from sqlmodel import create_engine

    from modules.common.runtime import get_engine
    from modules.yellow_line.models import YLViolation

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE yl_violation (id INTEGER PRIMARY KEY, camera_id INTEGER, zone_id INTEGER, "
                       "zone_kind VARCHAR, zone_label VARCHAR, track_id INTEGER, plate VARCHAR, plate_conf FLOAT, "
                       "plate_manual BOOLEAN, vehicle_cls VARCHAR, body VARCHAR, colour VARCHAR, started_ts FLOAT, "
                       "flagged_ts FLOAT, ended_ts FLOAT, duration_s FLOAT, limit_s FLOAT, status VARCHAR, "
                       "reject_reason VARCHAR, decided_ts FLOAT, repeat BOOLEAN, fine_mrp INTEGER, fine_kzt INTEGER, "
                       "snapshot_ids_json VARCHAR, end_snapshot_id INTEGER)"))

    class S:
        def setting(self, key, default=None):
            return eng if key == "_db_engine" else default

    get_engine(S(), [YLViolation])
    assert "category" in {c["name"] for c in inspect(eng).get_columns("yl_violation")}
