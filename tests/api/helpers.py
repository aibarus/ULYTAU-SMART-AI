"""Shared test helpers."""
from __future__ import annotations

import time

from fastapi.testclient import TestClient

ADMIN = {"username": "admin", "password": "admin-pass", "language": "kk", "modules": ["yellow_line", "parking"]}

CAMERA = {"name": "Абай / Сатпаев", "location": "Жезқазған", "group": "Street A", "source_type": "rtsp",
          "url": "rtsp://10.0.0.5:554/stream1", "username": "admin", "password": "cam-secret", "preset": "hikvision",
          "channel": 1, "modules": ["yellow_line"], "enabled": True, "fps_cap": 8, "infer_size": 640}

ROAD_ZONE = {"id": 0, "camera_id": 0, "kind": "yellow_1_4", "label": "Road",
             "polygon": [[0, 250], [960, 250], [960, 540], [0, 540]], "params": {"grace_s": 60}}


class Api:
    """TestClient plus a token, so tests read like the console's calls."""

    def __init__(self, client: TestClient, token: str | None):
        self.c = client
        self.token = token

    def _h(self, kw):
        h = dict(kw.pop("headers", {}) or {})
        if self.token:
            h.setdefault("Authorization", f"Bearer {self.token}")
        return h

    def get(self, url, **kw):
        return self.c.get(url, headers=self._h(kw), **kw)

    def post(self, url, **kw):
        return self.c.post(url, headers=self._h(kw), **kw)

    def put(self, url, **kw):
        return self.c.put(url, headers=self._h(kw), **kw)

    def delete(self, url, **kw):
        return self.c.delete(url, headers=self._h(kw), **kw)

    def as_(self, token: str | None) -> "Api":
        return Api(self.c, token)

    @property
    def ctx(self):
        return self.c.app.state.ctx


def make_user(api: Api, username: str, role: str) -> Api:
    r = api.post("/api/users", json={"username": username, "password": "pass-1234", "role": role, "language": "ru"})
    assert r.status_code == 201, r.text
    r = api.c.post("/api/login", json={"username": username, "password": "pass-1234"})
    assert r.status_code == 200, r.text
    return api.as_(r.json()["token"])


def add_camera(api: Api, **over) -> dict:
    r = api.post("/api/cameras", json={**CAMERA, **over})
    assert r.status_code == 201, r.text
    return r.json()


def wait_for(fn, timeout: float = 8.0, step: float = 0.05):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return fn()
