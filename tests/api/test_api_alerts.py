import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from engine.alerts import Rule, caption, matches
from engine.alerts.dispatcher import AlertDispatcher
from engine.types import Event
from api.locale import translator
from tests.api.helpers import ROAD_ZONE, add_camera, wait_for


@pytest.fixture
def hook():
    received: list[dict] = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            n = int(self.headers.get("Content-Length", 0))
            received.append(json.loads(self.rfile.read(n)))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield f"http://127.0.0.1:{srv.server_port}/hook", received
    srv.shutdown()


def test_rule_matching():
    ev = {"type": "violation_candidate", "camera_id": 3, "module": "yellow_line", "data": {}}
    assert matches(Rule(1, "violation_candidate", [1]), ev)
    assert not matches(Rule(1, "camera_offline", [1]), ev)
    assert matches(Rule(1, "violation_candidate", [1], camera_ids=[3, 4]), ev)
    assert not matches(Rule(1, "violation_candidate", [1], camera_ids=[4]), ev)
    assert not matches(Rule(1, "violation_candidate", [1], module="parking"), ev)
    full = {"type": "lot_almost_full", "camera_id": 1, "module": "parking", "data": {"occupancy_pct": 80}}
    assert not matches(Rule(1, "lot_almost_full", [1], params={"threshold_pct": 90}), full)
    assert matches(Rule(1, "lot_almost_full", [1], params={"threshold_pct": 75}), full)
    off = {"type": "camera_offline", "camera_id": 1, "module": "core", "data": {}}
    assert matches(Rule(1, "camera_offline", [1], module="parking"), off)


def test_captions_localised():
    ev = {"type": "violation_candidate", "camera_id": 1, "ts": 1795600000, "cls": "car",
          "body": "sedan", "colour": "white", "data": {"zone_kind": "yellow_1_10", "duration_s": 330, "fine_kzt": 21625}}
    kk = caption(ev, translator("kk"), "Абай көш.", "А-1")
    ru = caption(ev, translator("ru"), "Абай көш.", "А-1")
    en = caption(ev, translator("en"), "Абай көш.", "А-1")
    assert kk.splitlines()[0] == "Жаңа бұзушылық" and "Көлік" in kk
    assert ru.splitlines()[0] == "Новое нарушение" and "седан" in ru and "21 625 ₸" in ru
    assert en.splitlines()[0] == "New violation" and "Car · sedan · white" in en and "5:30" in en


class MemStore:
    def __init__(self, channels, rules):
        self._channels, self._rules, self.records = channels, rules, {}

    def rules(self):
        return self._rules

    def channel(self, cid):
        return self._channels.get(cid)

    def create_record(self, **kw):
        rid = len(self.records) + 1
        self.records[rid] = dict(kw, status="pending", attempts=0)
        return rid

    def update_record(self, rid, **kw):
        self.records[rid].update(kw)

    def get_record(self, rid):
        return self.records.get(rid)

    def image_for(self, payload):
        return None


def test_dispatcher_retries_then_fails():
    store = MemStore({1: {"type": "webhook", "config": {"url": "http://127.0.0.1:9/nothing"}}},
                     [Rule(1, "camera_offline", [1])])
    d = AlertDispatcher(store, lambda ev: "x", backoff=(0.05, 0.05))
    d.start()
    try:
        [rid] = d.handle_event({"type": "camera_offline", "camera_id": 1, "module": "core", "ts": 1})
        assert wait_for(lambda: store.records[rid]["status"] == "failed", 10)
        assert store.records[rid]["attempts"] == 3 and store.records[rid]["error"]
    finally:
        d.stop()


def test_webhook_alert_end_to_end(api, hook):
    url, received = hook
    ch = api.post("/api/alert-channels", json={"type": "webhook", "name": "CRM", "config": {"url": url}})
    assert ch.status_code == 201, ch.text
    cid = ch.json()["id"]
    assert api.post("/api/alert-channels/{}/test".format(cid)).json() == {"ok": True}
    assert received[-1]["type"] == "test"
    rule = api.post("/api/alert-rules", json={"event_type": "zone_enter", "camera_ids": None, "module": "yellow_line",
                                              "channel_ids": [cid], "params": {}})
    assert rule.status_code == 201, rule.text
    cam = add_camera(api)
    api.put(f"/api/cameras/{cam['id']}/zones", json=[ROAD_ZONE])
    rec = wait_for(lambda: [a for a in api.get("/api/alerts", params={"limit": 10}).json() if a["status"] == "sent"], 15)
    assert rec, api.get("/api/alerts").json()
    a = rec[0]
    assert set(a) >= {"id", "ts", "event_type", "channel_id", "status", "message", "error"}
    assert a["event_type"] == "zone_enter" and a["channel_id"] == cid
    assert any(p.get("type") == "zone_enter" and p.get("text") for p in received)
    # retry re-sends the stored message
    n = len(received)
    r = api.post(f"/api/alerts/{a['id']}/retry")
    assert r.status_code == 200
    assert wait_for(lambda: len(received) > n, 5)


def test_channel_crud_masks_secrets(api):
    r = api.post("/api/alert-channels", json={"type": "telegram", "name": "Duty",
                                              "config": {"bot_token": "123:abc", "chat_id": "-100"}})
    c = r.json()
    assert c["config"]["bot_token"] == "***"
    r = api.put(f"/api/alert-channels/{c['id']}", json={**c, "name": "Duty 2"})
    assert r.status_code == 200
    with api.ctx.db.connect() as conn:
        cfg = json.loads(conn.exec_driver_sql("select config from alert_channels").scalar())
    assert cfg["bot_token"] == "123:abc"
    assert api.post("/api/alert-channels", json={"type": "telegram", "config": {}}).status_code == 422
    assert api.post("/api/alert-channels", json={"type": "pigeon", "config": {}}).status_code == 422
    rule = api.post("/api/alert-rules", json={"event_type": "lot_almost_full", "camera_ids": [1], "module": "parking",
                                              "channel_ids": [c["id"]], "params": {"threshold_pct": 90}}).json()
    assert rule["params"] == {"threshold_pct": 90}
    assert api.delete(f"/api/alert-channels/{c['id']}").status_code == 204
    assert api.get("/api/alert-rules").json()[0]["channel_ids"] == []
    assert api.post("/api/alert-rules", json={"event_type": "nope", "channel_ids": []}).status_code == 422


def test_lot_almost_full(api, hook):
    url, received = hook
    cid = api.post("/api/alert-channels", json={"type": "webhook", "name": "w", "config": {"url": url}}).json()["id"]
    cam = add_camera(api, modules=["parking"], enabled=False)
    spaces = [{"id": 0, "camera_id": 0, "kind": "space", "label": f"P{i}",
               "polygon": [[i * 10, 0], [i * 10 + 9, 0], [i * 10 + 9, 9]], "params": {}} for i in range(4)]
    zones = api.put(f"/api/cameras/{cam['id']}/zones", json=spaces).json()
    api.post("/api/alert-rules", json={"event_type": "lot_almost_full", "module": "parking", "channel_ids": [cid],
                                       "params": {"threshold_pct": 75}})
    svc = api.ctx.runtime.services["parking"]
    now = time.time()
    for z in zones[:3]:
        svc.emit(Event(type="space_occupied", camera_id=cam["id"], ts=now, module="parking", zone_id=z["id"]))
    assert wait_for(lambda: any(p["type"] == "lot_almost_full" for p in received), 10)
    full = [p for p in received if p["type"] == "lot_almost_full"][0]
    assert full["data"]["occupied"] == 3 and full["data"]["total"] == 4
    # latched: a 4th car does not alert again
    svc.emit(Event(type="space_occupied", camera_id=cam["id"], ts=now, module="parking", zone_id=zones[3]["id"]))
    time.sleep(0.5)
    assert sum(p["type"] == "lot_almost_full" for p in received) == 1
    types = [e["type"] for e in api.get("/api/events", params={"limit": 50}).json()["items"]]
    assert "lot_almost_full" in types
