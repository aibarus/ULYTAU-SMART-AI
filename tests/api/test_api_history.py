import time

from sqlmodel import Session

from api.models import SnapshotRow
from tests.api.helpers import ROAD_ZONE, add_camera, wait_for


def seed(api, base: float):
    rows = [
        SnapshotRow(camera_id=1, ts=base + 10, reason="zone_enter", plate="123ABC02", colour="white", body="sedan",
                    zone_id=5, module="yellow_line"),
        SnapshotRow(camera_id=1, ts=base + 70, reason="violation", plate="123ABC02", colour="white", body="sedan",
                    zone_id=5, module="yellow_line"),
        SnapshotRow(camera_id=2, ts=base + 130, reason="space_occupied", plate="777KZ15", colour="black", body="suv",
                    zone_id=9, module="parking"),
        SnapshotRow(camera_id=2, ts=base - 40 * 86400, reason="space_freed", plate="NA", colour="grey",
                    module="parking"),
    ]
    with Session(api.ctx.db) as s:
        for r in rows:
            s.add(r)
        s.commit()


def test_history_filters(api):
    base = time.time() - 3600
    seed(api, base)
    h = lambda **q: api.get("/api/history", params=q).json()  # noqa: E731
    all_ = h()
    assert all_["total"] == 4 and [i["reason"] for i in all_["items"]][:3] == ["space_occupied", "violation", "zone_enter"]
    item = all_["items"][0]
    assert item["frame_url"] == f"/api/snapshots/{item['id']}/frame.jpg"
    assert h(camera_id=1)["total"] == 2
    assert h(colour="black")["total"] == 1
    assert h(body="sedan", reason="violation")["total"] == 1
    assert h(zone_id=9)["total"] == 1
    assert h(module="parking")["total"] == 2
    assert h(**{"from": base, "to": base + 100})["total"] == 2
    page = h(limit=2, offset=2)
    assert page["total"] == 4 and len(page["items"]) == 2


def test_timeline(api):
    base = float(int(time.time()) - 3600)
    seed(api, base)
    tl = api.get("/api/history/timeline", params={"from": base, "to": base + 180, "bucket": 60}).json()
    assert [b["count"] for b in tl] == [1, 1, 1]
    assert tl[0]["ts"] == base
    tl1 = api.get("/api/history/timeline", params={"from": base, "to": base + 180, "bucket": 60, "camera_id": 1}).json()
    assert [b["count"] for b in tl1] == [1, 1, 0]


def test_prune(api):
    seed(api, time.time() - 3600)
    viewer_like = api.post("/api/history/prune", json={"older_than_days": 30})
    assert viewer_like.json() == {"deleted": 1}
    assert api.get("/api/history").json()["total"] == 3


def test_module_snapshots_land_in_history_and_need_token(api, stub):
    cam = add_camera(api)
    api.put(f"/api/cameras/{cam['id']}/zones", json=[ROAD_ZONE])
    first = wait_for(lambda: api.get("/api/history", params={"camera_id": cam["id"]}).json()["items"])
    snap = first[-1]
    assert snap["reason"] == "zone_enter" and snap["module"] == "yellow_line" and snap["zone_id"] > 0
    anon = api.as_(None)
    assert anon.get(snap["frame_url"]).status_code == 401
    for kind in ("frame", "car"):
        url = snap[f"{kind}_url"]
        if not url:
            continue
        r = anon.get(f"{url}?token={api.token}")
        assert r.status_code == 200 and r.content[:2] == b"\xff\xd8", kind
    assert api.get(f"/api/snapshots/{snap['id']}/frame.jpg").status_code == 200
    assert api.get(f"/api/snapshots/{snap['id']}/thumb.jpg").status_code == 404
    assert api.get(f"/api/snapshots/{snap['id']}/plate.jpg").status_code == 404      # plates are gone
    assert "plate" not in snap and "plate_url" not in snap
    # the module's event was persisted, with the snapshot attached
    ev = api.get("/api/events", params={"type": "zone_enter"}).json()["items"]
    assert ev and ev[0]["snapshot_ids"]
