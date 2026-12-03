"""Auto parking-zone proposals: endpoint wiring with a stub detector (no models)."""
from __future__ import annotations

import threading

import numpy as np

from api.routes import autozones as az
from engine import autozones
from tests.api.helpers import add_camera, make_user


class _Det:
    """Three parked cars in a row, identical in every frame."""

    def detect(self, img, size=None, offset=(0.0, 0.0), clip=None, conf=None):
        # cars sit at fixed places of the full frame; a tile sees those inside it, in full-frame pixels
        W, H = clip or (img.shape[1], img.shape[0])
        h, w = img.shape[:2]
        ox, oy = offset
        out = []
        for i in range(3):
            x1 = W * (0.2 + 0.15 * i)
            box = (x1, H * 0.5, x1 + W * 0.11, H * 0.62)
            if box[0] >= ox and box[2] <= ox + w and box[1] >= oy and box[3] <= oy + h:
                out.append((*box, 0.9, "car"))
        return out


def _frames(api, monkeypatch, img):
    monkeypatch.setattr(az, "INTERVAL_S", 0.0)
    monkeypatch.setattr(api.ctx.adapter, "latest_frame", lambda cid: img.copy())


def _textured():
    rng = np.random.default_rng(1)
    return rng.integers(60, 200, (360, 640, 3), dtype=np.uint8)


def test_auto_zones_proposes_spaces_in_pixels(api, monkeypatch):
    cid = add_camera(api)["id"]
    _frames(api, monkeypatch, _textured())
    monkeypatch.setattr(az, "_detector", lambda: _Det())
    r = api.post(f"/api/cameras/{cid}/zones/auto")
    assert r.status_code == 200, r.text
    out = r.json()
    spaces = [z for z in out["zones"] if z["kind"] == "space"]
    assert len(spaces) >= 3 and out["reason"] is None
    assert out["width"] == 640 and out["height"] == 360
    for z in out["zones"]:
        assert all(0 <= x <= 640 and 0 <= y <= 360 for x, y in z["polygon"])
    # nothing is saved
    assert api.get(f"/api/cameras/{cid}/zones").json() == []


def test_auto_zones_flat_frame_gives_reason_not_garbage(api, monkeypatch):
    cid = add_camera(api)["id"]
    _frames(api, monkeypatch, np.full((360, 640, 3), 40, np.uint8))
    monkeypatch.setattr(az, "_detector", lambda: _Det())
    out = api.post(f"/api/cameras/{cid}/zones/auto").json()
    assert out["zones"] == [] and out["reason"] in (autozones.NO_SIGNAL, autozones.TOO_DARK)


def test_auto_zones_detector_missing(api, monkeypatch):
    cid = add_camera(api)["id"]
    _frames(api, monkeypatch, _textured())

    def boom():
        raise RuntimeError("models missing")
    monkeypatch.setattr(az, "_detector", boom)
    out = api.post(f"/api/cameras/{cid}/zones/auto").json()
    assert out["zones"] == [] and out["reason"] == autozones.NO_DETECTOR


def test_auto_zones_busy_and_auth(api, monkeypatch):
    cid = add_camera(api)["id"]
    lock = az._locks.setdefault(cid, threading.Lock())
    lock.acquire()
    try:
        assert api.post(f"/api/cameras/{cid}/zones/auto").status_code == 409
    finally:
        lock.release()
    viewer = make_user(api, "vv", "viewer")
    assert viewer.post(f"/api/cameras/{cid}/zones/auto").status_code == 403
    assert api.post("/api/cameras/9999/zones/auto").status_code == 404


def test_propose_empty_inputs():
    assert autozones.propose([], []).zones == []
    img = np.zeros((100, 100, 3), np.uint8)
    res = autozones.propose([img], [[]])
    assert res.zones == [] and res.reason


def test_divide_row_splits_into_requested_count_in_perspective(api, monkeypatch):
    cid = add_camera(api)["id"]
    _frames(api, monkeypatch, _textured())
    monkeypatch.setattr(az, "_detector", lambda: _Det())
    quad = [[100, 100], [500, 100], [560, 300], [60, 300]]          # a trapezoid: far side shorter
    r = api.post(f"/api/cameras/{cid}/zones/divide", json={"polygon": quad, "count": 4})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["count"] == 4 and len(out["spaces"]) == 4 and out["pitch_source"] == "given"
    tops = [sp[1][0] - sp[0][0] for sp in out["spaces"]]
    assert abs(sum(tops) - 400) < 1 and all(50 <= t <= 150 for t in tops)   # dividers may snap, stalls stay sane
    # stalls tile the row: neighbours share their dividing edge
    for a, b in zip(out["spaces"], out["spaces"][1:]):
        assert a[1] == b[0] and a[2] == b[3]
    assert api.get(f"/api/cameras/{cid}/zones").json() == []        # nothing saved


def test_divide_row_estimates_count_and_validates(api, monkeypatch):
    cid = add_camera(api)["id"]
    _frames(api, monkeypatch, _textured())
    monkeypatch.setattr(az, "_detector", lambda: _Det())
    out = api.post(f"/api/cameras/{cid}/zones/divide", json={"polygon": [[0, 150], [640, 150], [640, 300], [0, 300]]}).json()
    assert 1 <= out["count"] <= 60 and len(out["spaces"]) == out["count"]
    assert api.post(f"/api/cameras/{cid}/zones/divide", json={"polygon": [[0, 0], [10, 0], [10, 10]]}).status_code == 422
    assert api.post(f"/api/cameras/{cid}/zones/divide", json={"polygon": [[0, 0], [9, 0], [9, 9], [0, 9]], "count": 0}).status_code == 422
    viewer = make_user(api, "dv", "viewer")
    assert viewer.post(f"/api/cameras/{cid}/zones/divide", json={"polygon": [[0, 0], [9, 0], [9, 9], [0, 9]]}).status_code == 403
