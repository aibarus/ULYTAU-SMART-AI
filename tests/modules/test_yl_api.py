"""Yellow Line HTTP API through FastAPI's TestClient."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from engine.types import Zone
from mod_fixtures import FakeServices, make_track, make_update, square
from modules.yellow_line import create_module

IN = (100, 100, 200, 200)
T0 = 1_764_150_000.0     # 2025-11-26 09:40 UTC = 14:40 Almaty


def run_car(m, t0, kind_limit=60, track_id=1):
    for i in range(0, kind_limit + 2):
        m.on_update(make_update(1, t0 + i, [make_track(track_id=track_id, ts=t0 + i, bbox=IN,
                                                       stationary_since=t0)]))
    end = make_track(track_id=track_id, ts=t0 + 100, bbox=IN)
    m.on_update(make_update(1, t0 + 100, [], ended=[end]))


@pytest.fixture
def ctx(services: FakeServices):
    services.zones_by_cam[1] = [Zone(id=10, camera_id=1, kind="yellow_1_4", label="Abay 1",
                                     polygon=square(0, 0, 1000, 1000))]
    m = create_module()
    m.start(services)
    app = FastAPI()
    app.include_router(m.router(), prefix="/api/yellow_line")
    return m, TestClient(app), services


def test_list_and_filters(ctx):
    m, c, _ = ctx
    run_car(m, T0)
    run_car(m, T0 + 1000, track_id=2)
    r = c.get("/api/yellow_line/violations")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2 and len(body["items"]) == 2
    first = body["items"][0]
    assert set(first) == {"id", "camera_id", "zone_id", "zone_kind", "zone_label", "track_id",
                          "cls", "body", "colour", "started_ts", "flagged_ts", "ended_ts",
                          "duration_s", "status", "reject_reason", "repeat", "fine_mrp", "fine_kzt",
                          "snapshot_ids", "category", "plate", "plate_conf"}
    assert first["plate"] is None and first["plate_conf"] == 0.0     # no plate read
    assert first["started_ts"] == T0 + 1000          # newest first
    assert c.get("/api/yellow_line/violations", params={"status": "confirmed"}).json()["total"] == 0
    assert c.get("/api/yellow_line/violations", params={"from": T0 + 500}).json()["total"] == 1
    assert c.get("/api/yellow_line/violations", params={"camera_id": 2}).json()["total"] == 0


def test_confirm_needs_no_plate(ctx):
    m, c, _ = ctx
    run_car(m, T0)
    vid = c.get("/api/yellow_line/violations").json()["items"][0]["id"]
    r = c.post(f"/api/yellow_line/violations/{vid}/confirm")
    assert r.status_code == 200 and r.json()["status"] == "confirmed" and r.json()["plate"] is None
    assert c.put(f"/api/yellow_line/violations/{vid}/plate", json={"plate": "123ABC02"}).status_code in (404, 405)


def test_category_edit(ctx):
    m, c, _ = ctx
    run_car(m, T0)
    vid = c.get("/api/yellow_line/violations").json()["items"][0]["id"]
    assert c.get("/api/yellow_line/categories").json()["items"][:2] == ["taxi", "route"]
    assert c.put(f"/api/yellow_line/violations/{vid}/category", json={"category": "x"}).status_code == 422
    assert c.put("/api/yellow_line/violations/999/category", json={"category": "taxi"}).status_code == 404
    r = c.put(f"/api/yellow_line/violations/{vid}/category", json={"category": "Taxi"})
    assert r.status_code == 200 and r.json()["category"] == "taxi" and r.json()["id"] == vid
    assert c.get("/api/yellow_line/violations").json()["items"][0]["category"] == "taxi"
    assert c.put(f"/api/yellow_line/violations/{vid}/category", json={"category": ""}).json()["category"] is None


def test_reject_needs_reason(ctx):
    m, c, _ = ctx
    run_car(m, T0)
    vid = c.get("/api/yellow_line/violations").json()["items"][0]["id"]
    assert c.post(f"/api/yellow_line/violations/{vid}/reject", json={"reason": "  "}).status_code == 422
    r = c.post(f"/api/yellow_line/violations/{vid}/reject", json={"reason": "loading"})
    assert r.json()["status"] == "rejected" and r.json()["reject_reason"] == "loading"
    assert c.post("/api/yellow_line/violations/999/confirm").status_code == 404


def test_repeat_offence_is_not_tracked_without_plates(ctx):
    m, c, _ = ctx
    run_car(m, T0)
    v1 = c.get("/api/yellow_line/violations").json()["items"][0]["id"]
    c.post(f"/api/yellow_line/violations/{v1}/confirm")
    run_car(m, T0 + 86400, track_id=2)
    v2 = c.get("/api/yellow_line/violations", params={"status": "pending"}).json()["items"][0]
    assert v2["repeat"] is False and v2["fine_mrp"] == 5 and v2["fine_kzt"] == 21625


def test_stats(ctx):
    m, c, _ = ctx
    run_car(m, T0)
    run_car(m, T0 + 3600, track_id=2)
    vid = c.get("/api/yellow_line/violations").json()["items"][0]["id"]
    c.post(f"/api/yellow_line/violations/{vid}/reject", json={"reason": "police"})
    st = c.get("/api/yellow_line/stats", params={"from": T0 - 10, "to": T0 + 7200}).json()
    assert st["by_zone_kind"] == {"yellow_1_4": 2}
    assert len(st["by_hour"]) == 24 and sum(st["by_hour"]) == 2
    assert st["by_hour"][14] == 1 and st["by_hour"][15] == 1     # Almaty hours (UTC+5)
    assert (st["confirmed"], st["rejected"], st["pending"]) == (0, 1, 1)


def test_csv_export(ctx):
    m, c, _ = ctx
    run_car(m, T0)
    r = c.get("/api/yellow_line/violations/export.csv", params={"lang": "ru"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    text = r.content.decode("utf-8-sig")
    lines = text.strip().splitlines()
    assert len(lines) == 2
    assert "Номер" not in lines[0]
    assert "26.11.2025 14:40:00" in lines[1] and "21625" in lines[1]


@pytest.mark.parametrize("lang", ["kk", "ru", "en"])
def test_evidence_pdf(ctx, lang):
    m, c, _ = ctx
    run_car(m, T0)
    vid = c.get("/api/yellow_line/violations").json()["items"][0]["id"]
    r = c.get(f"/api/yellow_line/violations/{vid}/evidence.pdf", params={"lang": lang})
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF") and len(r.content) > 5000
    assert b"DejaVuSans" in r.content


def test_evidence_pdf_without_images(ctx):
    m, c, s = ctx
    s.with_images = False
    run_car(m, T0)
    vid = c.get("/api/yellow_line/violations").json()["items"][0]["id"]
    r = c.get(f"/api/yellow_line/violations/{vid}/evidence.pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert c.get("/api/yellow_line/violations/999/evidence.pdf").status_code == 404
