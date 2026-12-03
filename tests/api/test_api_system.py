import pytest
from fastapi.testclient import TestClient

from api import engine_adapter
from api.main import create_app
from tests.api.fake_engine import FakeEngine
from tests.api.helpers import ADMIN, CAMERA, Api, add_camera, wait_for


def test_settings_roundtrip(api):
    s = api.get("/api/settings").json()
    assert s["mrp_kzt"] == 4325 and s["yl"]["limit_1_10"] == 300 and s["engine"]["workers"] == 2
    r = api.put("/api/settings", json={**s, "mrp_kzt": 4500, "yl": {"grace_1_4": 90}})
    assert r.status_code == 200
    s2 = r.json()
    assert s2["mrp_kzt"] == 4500 and s2["yl"] == {**s["yl"], "grace_1_4": 90}
    assert api.get("/api/yellow_line/ping").json()["mrp"] == 4500
    assert api.ctx.runtime.services["yellow_line"].setting("yl.grace_1_4") == 90
    assert api.put("/api/settings", json={"language_default": "de"}).status_code == 422
    assert api.put("/api/settings", json={"modules_enabled": ["x"]}).status_code == 422


def test_module_switch_stops_updates(api, stub):
    api.put("/api/settings", json={"modules_enabled": ["parking"]})
    add_camera(api)
    import time
    time.sleep(0.6)
    assert stub.updates == 0
    api.put("/api/settings", json={"modules_enabled": ["yellow_line", "parking"]})
    assert wait_for(lambda: stub.updates > 0)


def test_system_health_and_logs(api):
    add_camera(api)
    h = wait_for(lambda: (x := api.get("/api/system/health").json())["cameras"] and x)
    assert set(h) >= {"cpu_pct", "mem_mb", "workers", "cameras", "uptime_s"}
    assert h["engine"] == "fake" and h["engine_error"] is None and h["workers"][0]["id"] == 0
    logs = api.get("/api/system/logs", params={"lines": 50}).json()
    assert isinstance(logs["lines"], list)
    mods = api.get("/api/modules").json()
    assert {m["name"]: m["loaded"] for m in mods} == {"yellow_line": True, "parking": True}


def test_missing_modules_are_tolerated(tmp_path):
    def broken():
        raise RuntimeError("boom")

    app = create_app(tmp_path / "d", testing=True, engine=FakeEngine(fast=True),
                     module_factories={"yellow_line": broken})
    with TestClient(app) as c:
        token = c.post("/api/setup", json=ADMIN).json()["token"]
        h = {"Authorization": f"Bearer {token}"}
        assert c.get("/api/live", headers=h).json()["modules"] == {}
        assert c.get("/api/yellow_line/ping", headers=h).status_code == 404


def test_discovery_of_real_module_packages():
    from api.runtime import discover_modules
    found = discover_modules(("does_not_exist",))
    assert found == {}


def test_state_survives_restart(tmp_path):
    def boot():
        return TestClient(create_app(tmp_path / "d", testing=True, engine=FakeEngine(fast=True), module_factories={}))

    with boot() as c:
        token = c.post("/api/setup", json=ADMIN).json()["token"]
        h = {"Authorization": f"Bearer {token}"}
        cid = c.post("/api/cameras", headers=h, json={"name": "A", "url": "rtsp://x", "modules": ["parking"]}).json()["id"]
        c.put(f"/api/cameras/{cid}/zones", headers=h, json=[{"id": 0, "kind": "space", "label": "P1",
                                                             "polygon": [[0, 0], [9, 0], [9, 9]], "params": {}}])
    with boot() as c:
        h = {"Authorization": f"Bearer {token}"}      # same secret.key: tokens survive a restart
        assert c.get("/api/setup/status").json() == {"needs_setup": False}
        assert c.get("/api/cameras", headers=h).json()[0]["name"] == "A"
        assert c.app.state.ctx.runtime.zones_for(cid)[0].label == "P1"
        with c.app.state.ctx.db.connect() as conn:
            assert conn.exec_driver_sql("pragma journal_mode").scalar() == "wal"


@pytest.mark.parametrize("path", ["/", "/index.html", "/some/deep/route"])
def test_console_static_with_spa_fallback(tmp_path, path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>console</title>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    app = create_app(tmp_path / "d", testing=True, engine=FakeEngine(fast=True), module_factories={},
                     console_dir=dist)
    with TestClient(app) as c:
        r = c.get(path)
        assert r.status_code == 200 and "<title>console</title>" in r.text
        assert c.get("/assets/app.js").text == "console.log(1)"
        assert c.get("/api/nope").status_code == 404
        assert c.get("/api/setup/status").json() == {"needs_setup": True}


def test_plate_routes_are_gone(api):
    assert api.get("/api/plates").status_code == 404
    assert api.get("/api/plates/export.csv").status_code == 404


# ------------------------------------------------------------------ no simulated fallback

def _boot_unavailable(tmp_path):
    """create_app with no adapter, as app.py does in production."""
    return TestClient(create_app(tmp_path / "d", testing=True, module_factories={}))


def _assert_unavailable(c: TestClient, reason_part: str) -> None:
    api = Api(c, c.post("/api/setup", json=ADMIN).json()["token"])
    h = api.get("/api/system/health").json()
    assert h["engine"] == "unavailable" and reason_part in h["engine_error"]
    cam = add_camera(api)
    health = wait_for(lambda: (x := api.get("/api/cameras").json()[0]["health"])["state"] == "error" and x)
    assert health["state"] == "error" and reason_part in health["error"] and health["fps"] == 0
    assert cam["health"]["state"] == "error"                                        # already when created
    assert api.get(f"/api/cameras/{cam['id']}/snapshot").status_code == 503      # no frames, synthetic or other
    t = api.post("/api/cameras/test", json={k: CAMERA[k] for k in ("name", "source_type", "url")}).json()
    assert t["ok"] is False and reason_part in t["error"]
    assert api.get("/api/system/health").json()["cameras"][0]["state"] == "error"
    assert api.get("/api/settings").status_code == 200                            # the rest of the console works


def test_engine_failure_keeps_api_up_and_reports_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINE", "fake")                    # the old switch must not select a simulation
    monkeypatch.setattr(engine_adapter, "missing_models", lambda: None)

    def broken(self):
        raise ImportError("No module named 'openvino'")

    monkeypatch.setattr(engine_adapter.RealEngine, "__init__", broken)
    with _boot_unavailable(tmp_path) as c:
        assert isinstance(c.app.state.ctx.adapter, engine_adapter.UnavailableEngine)
        _assert_unavailable(c, "openvino")


def test_missing_models_reported_by_name(tmp_path, monkeypatch):
    from engine import paths
    empty = tmp_path / "models"
    monkeypatch.setattr(paths, "YOLO_OPENVINO_DIR", empty / "yolo11n_openvino_model")
    monkeypatch.setattr(paths, "YOLO_OPENVINO_INT8_DIR", empty / "yolo11n_int8_openvino_model")
    monkeypatch.setattr(paths, "YOLO_ONNX", empty / "yolo11n.onnx")
    reason = engine_adapter.missing_models()
    assert reason and reason.startswith("models missing:") and "yolo11n_openvino_model" in reason
    with _boot_unavailable(tmp_path) as c:
        _assert_unavailable(c, "models missing")


def test_engine_start_failure_turns_cameras_to_error(tmp_path, monkeypatch):
    """The detector fails to load when the engine starts (corrupt model, ...): same outcome."""
    from engine.camera_manager import CameraManager

    monkeypatch.setattr(engine_adapter, "missing_models", lambda: None)

    def fail(self):
        raise RuntimeError("Exception from src/inference/src/cpp/core.cpp: model is corrupted")

    monkeypatch.setattr(CameraManager, "start", fail)
    with _boot_unavailable(tmp_path) as c:
        adapter = c.app.state.ctx.adapter
        assert isinstance(adapter, engine_adapter.RealEngine) and adapter.kind == "unavailable"
        _assert_unavailable(c, "model is corrupted")


def test_testing_job_refused_when_engine_unavailable():
    eng = engine_adapter.UnavailableEngine("models missing: models/yolo11n_openvino_model")
    with pytest.raises(engine_adapter.EngineUnavailable, match="vision engine unavailable: models missing"):
        eng.run_test(None)  # type: ignore[arg-type]
    assert eng.latest_frame(1) is None and eng.stats()["workers"] == []


def test_no_simulated_engine_ships():
    import importlib.util
    assert importlib.util.find_spec("api.fake_engine") is None
