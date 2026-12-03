from tests.api.helpers import add_camera


def Z(kind="yellow_1_4", label="A", poly=None, id=0, **params):
    return {"id": id, "camera_id": 0, "kind": kind, "label": label,
            "polygon": poly or [[10, 10], [100, 10], [100, 80], [10, 80]], "params": params}


def test_zones_new_ids_and_replace(api):
    cam = add_camera(api)
    cid = cam["id"]
    assert api.get(f"/api/cameras/{cid}/zones").json() == []
    r = api.put(f"/api/cameras/{cid}/zones", json=[Z(label="A", grace_s=60), Z("space", "P1", tag="ev"),
                                                    Z("gate", "G", poly=[[0, 0], [50, 50]], direction="in")])
    assert r.status_code == 200, r.text
    zones = r.json()
    ids = [z["id"] for z in zones]
    assert all(i > 0 for i in ids) and len(set(ids)) == 3
    assert all(z["camera_id"] == cid for z in zones)
    assert zones[1]["params"] == {"tag": "ev"}
    # keep A (same id, edited), drop P1 and G, add a new one
    a = dict(zones[0], label="A2", polygon=[[0, 0], [5, 0], [5, 5]])
    r = api.put(f"/api/cameras/{cid}/zones", json=[a, Z("yellow_1_10", "B")])
    out = r.json()
    assert out[0]["id"] == ids[0] and out[0]["label"] == "A2" and out[0]["polygon"] == [[0, 0], [5, 0], [5, 5]]
    assert out[1]["id"] not in ids
    assert [z["id"] for z in api.get(f"/api/cameras/{cid}/zones").json()] == [out[0]["id"], out[1]["id"]]
    # the runtime and Services see the new geometry
    assert [z.id for z in api.ctx.runtime.zones_for(cid)] == [out[0]["id"], out[1]["id"]]


def test_zone_validation(api):
    cid = add_camera(api)["id"]
    assert api.put(f"/api/cameras/{cid}/zones", json=[Z("lava")]).status_code == 422
    assert api.put(f"/api/cameras/{cid}/zones", json=[Z(poly=[[0, 0], [1, 1]])]).status_code == 422
    assert api.put(f"/api/cameras/{cid}/zones", json=[Z("gate", poly=[[0, 0], [1, 1], [2, 2]])]).status_code == 422
    assert api.put("/api/cameras/999/zones", json=[Z()]).status_code == 404


def test_zone_ids_belong_to_their_camera(api):
    c1 = add_camera(api)["id"]
    c2 = add_camera(api)["id"]
    z1 = api.put(f"/api/cameras/{c1}/zones", json=[Z()]).json()[0]
    # reusing camera 1's zone id on camera 2 creates a new zone instead of stealing it
    z2 = api.put(f"/api/cameras/{c2}/zones", json=[dict(z1, camera_id=c2)]).json()[0]
    assert z2["id"] != z1["id"]
    assert len(api.get(f"/api/cameras/{c1}/zones").json()) == 1


def test_copy_zones_with_transform(api):
    c1 = add_camera(api)["id"]
    c2 = add_camera(api)["id"]
    api.put(f"/api/cameras/{c1}/zones", json=[Z(label="A"), Z("space", "P1")])
    api.put(f"/api/cameras/{c2}/zones", json=[Z(label="old")])
    shift = [[1, 0, 100], [0, 1, 50], [0, 0, 1]]
    r = api.post(f"/api/cameras/{c1}/zones/copy", json={"to_camera_id": c2, "transform": shift})
    assert r.status_code == 200, r.text
    copied = api.get(f"/api/cameras/{c2}/zones").json()
    assert [z["label"] for z in copied] == ["A", "P1"]
    assert copied[0]["polygon"][0] == [110, 60]
    assert all(z["camera_id"] == c2 for z in copied)
    # plain copy without transform
    api.post(f"/api/cameras/{c1}/zones/copy", json={"to_camera_id": c2})
    assert api.get(f"/api/cameras/{c2}/zones").json()[0]["polygon"][0] == [10, 10]
    assert api.post(f"/api/cameras/{c1}/zones/copy", json={"to_camera_id": c1}).status_code == 422
    assert api.post(f"/api/cameras/{c1}/zones/copy", json={"to_camera_id": c2, "transform": [[1]]}).status_code == 422


def test_delete_camera_removes_zones(api):
    cid = add_camera(api)["id"]
    api.put(f"/api/cameras/{cid}/zones", json=[Z()])
    api.delete(f"/api/cameras/{cid}")
    with api.ctx.db.connect() as conn:
        assert conn.exec_driver_sql("select count(*) from zones").scalar() == 0
