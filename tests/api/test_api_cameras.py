import base64

from tests.api.helpers import CAMERA, ROAD_ZONE, add_camera, wait_for


def test_camera_crud(api):
    assert api.get("/api/cameras").json() == []
    cam = add_camera(api)
    assert cam["id"] > 0 and cam["password"] == "***" and cam["modules"] == ["yellow_line"]
    assert set(cam["health"]) == {"state", "fps", "latency_ms", "last_frame_ts", "error"}
    # editing with the masked password keeps the stored one
    r = api.put(f"/api/cameras/{cam['id']}", json={**CAMERA, "name": "Renamed", "password": "***"})
    assert r.status_code == 200 and r.json()["name"] == "Renamed"
    with api.ctx.db.connect() as conn:
        pw = conn.exec_driver_sql("select password from cameras").scalar()
    assert pw == "cam-secret"
    # partial update
    r = api.put(f"/api/cameras/{cam['id']}", json={"enabled": False})
    assert r.json()["enabled"] is False and r.json()["health"]["state"] == "disabled"
    assert api.put(f"/api/cameras/{cam['id']}", json={"source_type": "carrier-pigeon"}).status_code == 422
    assert api.put(f"/api/cameras/{cam['id']}", json={"modules": ["speeding"]}).status_code == 422
    assert api.put("/api/cameras/999", json={"name": "x"}).status_code == 404
    assert len(api.get("/api/cameras").json()) == 1
    assert api.delete(f"/api/cameras/{cam['id']}").status_code == 204
    assert api.get("/api/cameras").json() == []
    assert api.delete(f"/api/cameras/{cam['id']}").status_code == 404


def test_groups_presets_test_discover(api):
    add_camera(api, group="Street A")
    add_camera(api, group="Lot 1", modules=["parking"])
    add_camera(api, group="Street A")
    groups = {g["name"]: g["camera_ids"] for g in api.get("/api/camera-groups").json()}
    assert groups == {"Street A": [1, 3], "Lot 1": [2]}
    presets = api.get("/api/cameras/presets").json()
    assert {p["key"] for p in presets} == {"hikvision", "dahua", "uniview", "ezviz"}
    assert all("{ip}" in p["url_template"] for p in presets)
    ok = api.post("/api/cameras/test", json=CAMERA).json()
    assert ok["ok"] and ok["width"] > 0 and base64.b64decode(ok["snapshot_b64"])[:2] == b"\xff\xd8"
    # the wizard tests before the camera has a name
    assert api.post("/api/cameras/test", json={**CAMERA, "name": ""}).json()["ok"]
    bad = api.post("/api/cameras/test", json={**CAMERA, "url": "rtsp://fail.local/x"}).json()
    assert bad["ok"] is False and bad["error"]
    found = api.post("/api/cameras/discover").json()
    assert isinstance(found, list) and all("ip" in d and "xaddr" in d for d in found)


def test_snapshot_and_stream_need_token(api):
    cam = add_camera(api)
    anon = api.as_(None)
    url = f"/api/cameras/{cam['id']}/snapshot"
    assert anon.get(url).status_code == 401
    r = wait_for(lambda: (x := anon.get(f"{url}?token={api.token}")).status_code == 200 and x)
    assert r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
    assert anon.get(f"{url}?token={api.token}&overlay=1").status_code == 200
    assert anon.get(f"/api/cameras/{cam['id']}/stream?overlay=0").status_code == 401
    assert api.get("/api/cameras/999/snapshot").status_code == 404


def test_mjpeg_stream(app, api):
    """Read the first part of the multipart stream through a real server socket."""
    import threading
    import time

    import cv2
    import numpy as np
    import requests
    import uvicorn

    cam = add_camera(api)
    wait_for(lambda: api.get(f"/api/cameras/{cam['id']}/snapshot").status_code == 200)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", lifespan="off"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    assert wait_for(lambda: server.started, 5)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        for overlay in (0, 1):
            with requests.get(f"http://127.0.0.1:{port}/api/cameras/{cam['id']}/stream?overlay={overlay}&token={api.token}",
                              stream=True, timeout=5) as r:
                assert r.status_code == 200
                assert r.headers["content-type"].startswith("multipart/x-mixed-replace")
                buf = b""
                t0 = time.time()
                for chunk in r.iter_content(4096):
                    buf += chunk
                    if b"\xff\xd9" in buf or time.time() - t0 > 4:
                        break
                assert b"--frame" in buf and b"\xff\xd8" in buf
        # small wall tiles ask for a downscaled stream; zones stay in the full-size space the list reports
        full = next(c for c in api.get("/api/cameras").json() if c["id"] == cam["id"])["frame_size"]
        assert full and full[0] > 320
        for overlay in (0, 1):
            with requests.get(f"http://127.0.0.1:{port}/api/cameras/{cam['id']}/stream?overlay={overlay}&max_width=320"
                              f"&fps=4&token={api.token}", stream=True, timeout=5) as r:
                assert r.status_code == 200
                buf = b""
                t0 = time.time()
                for chunk in r.iter_content(4096):
                    buf += chunk
                    if b"\xff\xd9" in buf or time.time() - t0 > 4:
                        break
                jpg = buf[buf.index(b"\xff\xd8"):buf.index(b"\xff\xd9") + 2]
                img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
                assert img is not None and img.shape[1] == 320
                assert abs(img.shape[0] - round(full[1] * 320 / full[0])) <= 1
    finally:
        server.should_exit = True
        th.join(5)


def test_disabled_camera_has_no_frames(api):
    cam = add_camera(api, enabled=False)
    assert api.get(f"/api/cameras/{cam['id']}/snapshot").status_code == 503
    live = api.get("/api/live").json()
    assert live["cameras"][0]["health"]["state"] == "disabled"


def test_live_shows_tracks_and_module_state(api, stub):
    cam = add_camera(api)
    api.put(f"/api/cameras/{cam['id']}/zones", json=[ROAD_ZONE])

    def has_tracks():
        live = api.get("/api/live").json()
        return live if live["cameras"] and live["cameras"][0]["tracks"] else None

    live = wait_for(has_tracks)
    t = live["cameras"][0]["tracks"][0]
    assert set(t) >= {"camera_id", "track_id", "bbox", "cls", "body", "colour", "speed",
                      "stationary_s", "zone_ids"}
    assert "global_id" not in t
    assert "parking" in live["modules"]
    assert "yellow_line" in live["modules"]
    assert wait_for(lambda: stub.updates > 0 and stub.ticks > 0)


def test_upload_video_for_file_camera(api, tmp_path):
    import cv2
    import numpy as np
    p = tmp_path / "my clip.mp4"
    w = cv2.VideoWriter(str(p), cv2.VideoWriter_fourcc(*"mp4v"), 10, (320, 240))
    for _ in range(10):
        w.write(np.full((240, 320, 3), 90, np.uint8))
    w.release()
    r = api.post("/api/cameras/upload-video", files={"video": ("../my clip.mp4", p.read_bytes(), "video/mp4")})
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["width"] == 320 and v["height"] == 240 and v["filename"] == "my clip.mp4"
    stored = api.ctx.data_dir / "videos"
    assert v["path"].startswith(str(stored.resolve())) and v["path"].endswith("_my_clip.mp4")
    assert api.post("/api/cameras/upload-video", files={"video": ("x.txt", b"hi", "text/plain")}).status_code == 422
    assert api.post("/api/cameras/upload-video", files={"video": ("bad.mp4", b"not a video", "video/mp4")}).status_code == 422
    assert len(list(stored.iterdir())) == 1
    assert api.as_(None).post("/api/cameras/upload-video", files={"video": ("a.mp4", b"x", "video/mp4")}).status_code == 401


def test_stream_width_is_snapped_and_jpeg_cache_is_bounded():
    import gc

    import numpy as np

    from api.engine_adapter import BaseAdapter
    from api.routes.cameras import _snap_width

    assert [_snap_width(w) for w in (0, -5, 100, 480, 481, 1300, 5000)] == [0, 0, 320, 480, 640, 1920, 1920]
    a = BaseAdapter()
    img = None
    for w in range(64, 364):
        img = np.zeros((108, 192, 3), np.uint8)
        a.encode_jpeg(1, img, 75, w)
    del img
    gc.collect()
    assert len(a._jpeg_cache) <= a.JPEG_CACHE_MAX
    assert not any(ref() is not None for ref, _ in a._jpeg_cache.values())   # no frames pinned
    a.forget_jpeg(1)
    assert not a._jpeg_cache
