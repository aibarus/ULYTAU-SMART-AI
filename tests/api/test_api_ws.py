import pytest
from starlette.websockets import WebSocketDisconnect

from tests.api.helpers import ROAD_ZONE, add_camera


def _recv_until(ws, want: str, limit: int = 300):
    for _ in range(limit):
        msg = ws.receive_json()
        if msg["type"] == want:
            return msg
    raise AssertionError(f"no {want} message")


def test_ws_rejects_bad_token(api):
    with pytest.raises(WebSocketDisconnect) as e:
        with api.c.websocket_connect("/ws?token=bogus") as ws:
            ws.receive_json()
    assert e.value.code == 4401


def test_ws_receives_tracks_health_events_and_timers(api):
    cam = add_camera(api)
    api.put(f"/api/cameras/{cam['id']}/zones", json=[ROAD_ZONE])
    with api.c.websocket_connect(f"/ws?token={api.token}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "camera_health" and hello["data"]["camera_id"] == cam["id"]
        msg = _recv_until(ws, "tracks")
        d = msg["data"]
        assert d["camera_id"] == cam["id"] and isinstance(d["ts"], float)
        ev = _recv_until(ws, "event")["data"]
        assert ev["type"] == "zone_enter" and ev["module"] == "yellow_line" and "cls" in ev and "attrs" not in ev
        timers = _recv_until(ws, "yl_timers")["data"]
        assert timers["camera_id"] == cam["id"] and timers["items"]
        assert set(timers["items"][0]) >= {"zone_id", "track_id", "elapsed_s", "limit_s", "state"}


def test_tracks_rate_limited(api):
    """≤ 4 Hz per camera even though the fake engine runs at 10 fps."""
    import time

    cam = add_camera(api, fps_cap=10)
    with api.c.websocket_connect(f"/ws?token={api.token}") as ws:
        _recv_until(ws, "tracks")
        t0 = time.time()
        stamps = []
        while time.time() - t0 < 2.0:
            m = ws.receive_json()
            if m["type"] == "tracks" and m["data"]["camera_id"] == cam["id"]:
                stamps.append(m["data"]["ts"])
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert stamps and min(gaps) >= 0.24
