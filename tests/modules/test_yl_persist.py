"""A flagged violation never vanishes: camera removal / retention keep it, a stale twin does not block a real one."""
from __future__ import annotations

from sqlmodel import Session, select

from mod_fixtures import make_track, make_update
from modules.yellow_line.models import YLViolation
from test_round2_modules import BOX, T0, park_and_drive_off, yl_module, yl_rows


def test_camera_removed_closes_but_keeps_violation():
    s, m = yl_module()
    for t in range(0, 50):
        m.on_update(make_update(1, T0 + t, [make_track(1, 1, BOX, ts=T0 + t, stationary_since=T0)]))
    (v,) = yl_rows(m)
    assert v.ended_ts is None
    m.camera_removed(1)
    (v,) = yl_rows(m)
    assert v.ended_ts is not None and v.status == "pending"
    assert m.live_state(1)["items"] == []


def test_protected_snapshot_ids_cover_start_end_and_flag():
    s, m = yl_module()
    park_and_drive_off(m)
    (v,) = yl_rows(m)
    ids = m.protected_snapshot_ids()
    assert set(v.snapshot_ids) <= ids
    if v.end_snapshot_id:
        assert v.end_snapshot_id in ids


def test_decided_violations_stay_listed():
    s, m = yl_module()
    park_and_drive_off(m)
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(m.router(), prefix="/api/yellow_line")
    c = TestClient(app)
    vid = c.get("/api/yellow_line/violations").json()["items"][0]["id"]
    assert c.post(f"/api/yellow_line/violations/{vid}/reject", json={"reason": "other"}).status_code == 200
    assert c.get("/api/yellow_line/violations").json()["total"] == 1       # default list hides nothing
    assert c.get("/api/yellow_line/violations", params={"status": "rejected"}).json()["total"] == 1
