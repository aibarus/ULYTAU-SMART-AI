"""Telegram subscription bot. ALL Telegram HTTP is faked: no request ever leaves the process."""
from __future__ import annotations

import threading
import time

import pytest

from api.telegram_bot import TelegramService
from engine.alerts.telegram_bot import RateLimiter, TelegramError
from engine.types import Event

TOKEN = "123456789:AAEhBOweik6ad9r_QXMENQjcrGbqCr4K-tA"
TOKEN2 = "987654321:BBEhBOweik6ad9r_QXMENQjcrGbqCr4K-tB"


class FakeClient:
    """Stands in for engine.alerts.telegram_bot.TelegramClient."""

    def __init__(self, token, hub):
        self.token, self.hub = token, hub

    def close(self):
        pass

    def get_me(self):
        return {"id": 1, "username": "cctv_test_bot", "first_name": "CCTV"}

    def get_updates(self, offset, timeout=25):
        self.hub.polls.append((self.token, offset))
        try:
            return self.hub.updates.pop(0)
        except IndexError:
            time.sleep(0.02)
            return []

    def delete_webhook(self):
        self.hub.calls.append(("deleteWebhook", None, None))

    def delete_message(self, chat_id, mid):
        self.hub.calls.append(("deleteMessage", chat_id, mid))

    def _maybe_fail(self, chat_id):
        f = self.hub.fail.get(chat_id)
        if f:
            err = f.pop(0)
            if not f:
                self.hub.fail.pop(chat_id)
            raise err

    def send_message(self, chat_id, text):
        self._maybe_fail(chat_id)
        self.hub.calls.append(("sendMessage", chat_id, text))

    def send_photo(self, chat_id, photo, caption):
        self._maybe_fail(chat_id)
        self.hub.calls.append(("sendPhoto", chat_id, caption))
        return {"photo": [{"file_id": "F1"}]}


class Hub:
    def __init__(self):
        self.updates: list[list[dict]] = []
        self.polls: list = []
        self.calls: list = []
        self.fail: dict[int, list[TelegramError]] = {}

    def texts(self, chat_id):
        return [c[2] for c in self.calls if c[1] == chat_id and c[0] in ("sendMessage", "sendPhoto")]


@pytest.fixture
def hub(app, monkeypatch):
    import requests

    def no_net(*a, **k):
        raise AssertionError("real HTTP attempted")
    monkeypatch.setattr(requests.Session, "request", no_net)
    h = Hub()
    tg: TelegramService = app.state.ctx.runtime.telegram
    tg.client_factory = lambda token: FakeClient(token, h)
    tg.limiter = RateLimiter(global_per_s=1000, per_chat_s=0.0)
    tg.min_poll_gap = 0.01
    tg.backoff = (0.01, 0.01, 0.01)
    return h


def msg(chat_id, text, mid=1, lang="ru", ctype="private"):
    return {"update_id": mid, "message": {"message_id": mid, "text": text, "chat": {"id": chat_id, "type": ctype},
                                          "from": {"id": chat_id, "username": f"u{chat_id}", "first_name": "Aru",
                                                   "language_code": lang}}}


def configure(api, **body):
    r = api.put("/api/telegram", json={"token": TOKEN, "password": "s3cret-pw", **body})
    assert r.status_code == 200, r.text
    return r.json()


def tg_of(api) -> TelegramService:
    return api.ctx.runtime.telegram


def subscribe(api, hub, chat_id=42):
    tg_of(api).handle_update(msg(chat_id, "s3cret-pw", mid=chat_id), FakeClient(TOKEN, hub))


def test_masked_token_roundtrip(api, hub):
    st = configure(api)
    assert st["token"] == "***" and st["token_hint"] == "123456789:…" and st["has_password"]
    assert TOKEN not in api.get("/api/telegram").text
    assert "s3cret" not in api.get("/api/telegram").text
    r = api.put("/api/telegram", json={"token": "***", "notify": {"camera_offline": True}})
    assert r.status_code == 200
    assert tg_of(api).config()["token"] == TOKEN and r.json()["notify"]["camera_offline"] is True
    assert api.put("/api/telegram", json={"token": "nope"}).status_code == 422
    assert api.put("/api/telegram", json={"password": "ab"}).status_code == 422
    assert api.get("/api/settings").json().get("telegram_bot") is None       # never in public settings
    assert api.put("/api/telegram", json={"token": ""}).json()["configured"] is False


def test_writes_need_admin(api, hub):
    from tests.api.helpers import make_user
    op = make_user(api, "op", "operator")
    assert op.put("/api/telegram", json={"enabled": False}).status_code == 403
    assert op.post("/api/telegram/test").status_code == 403
    assert op.get("/api/telegram").status_code == 200


def test_subscribe_flow_stop_and_admin_remove(api, hub):
    configure(api)
    tg = tg_of(api)
    c = FakeClient(TOKEN, hub)
    tg.handle_update(msg(42, "/start"), c)
    assert "пароль" in hub.texts(42)[-1]
    tg.handle_update(msg(42, "s3cret-pw", mid=7), c)
    assert ("deleteMessage", 42, 7) in hub.calls                    # the password does not stay in the chat
    assert all("s3cret" not in t for t in hub.texts(42))            # never echoed
    subs = api.get("/api/telegram/subscribers").json()
    assert [s["chat_id"] for s in subs] == [42] and subs[0]["username"] == "u42"
    tg.handle_update(msg(42, "/stop"), c)
    assert api.get("/api/telegram/subscribers").json() == []
    subscribe(api, hub, 42)
    sid = api.get("/api/telegram/subscribers").json()[0]["id"]
    assert api.delete(f"/api/telegram/subscribers/{sid}").status_code == 204
    assert api.delete(f"/api/telegram/subscribers/{sid}").status_code == 404


def test_groups_are_not_subscribed(api, hub):
    configure(api)
    tg_of(api).handle_update(msg(-100, "s3cret-pw", ctype="group"), FakeClient(TOKEN, hub))
    assert api.get("/api/telegram/subscribers").json() == []


def test_wrong_password_lockout(api, hub):
    configure(api)
    tg = tg_of(api)
    c = FakeClient(TOKEN, hub)
    for i in range(5):
        tg.handle_update(msg(7, f"guess{i}", mid=i, lang="en"), c)
    assert "Try again" in hub.texts(7)[-1]
    tg.handle_update(msg(7, "s3cret-pw", mid=9, lang="en"), c)     # right password, but locked
    assert api.get("/api/telegram/subscribers").json() == []
    tg._chats[7]["locked_until"] = time.time() - 1                  # cooldown over
    tg.handle_update(msg(7, "s3cret-pw", mid=10, lang="en"), c)
    assert len(api.get("/api/telegram/subscribers").json()) == 1


def test_password_change_keeps_or_drops_subscribers(api, hub):
    configure(api)
    subscribe(api, hub)
    api.put("/api/telegram", json={"password": "another-pw"})
    assert len(api.get("/api/telegram/subscribers").json()) == 1
    api.put("/api/telegram", json={"password": "third-pw", "drop_subscribers": True})
    assert api.get("/api/telegram/subscribers").json() == []


def _alive(threads):
    return [t for t in threads if t.is_alive()]


def test_poller_start_restart_stop(api, hub):
    tg = tg_of(api)
    assert not [t for t in tg.threads() if t.name == "telegram-poll"]   # no token, no poller
    configure(api)
    hub.updates.append([msg(5, "/start", mid=100)])
    deadline = time.time() + 3
    while time.time() < deadline and not hub.texts(5):
        time.sleep(0.02)
    assert hub.texts(5), "poller did not answer /start"
    assert api.get("/api/telegram").json()["bot_username"] == "cctv_test_bot"
    old = [t for t in tg.threads() if t.name == "telegram-poll"]
    assert len(old) == 1
    api.put("/api/telegram", json={"token": TOKEN2})
    time.sleep(0.2)
    assert not _alive(old)
    assert any(tok == TOKEN2 for tok, _ in hub.polls)
    assert api.get("/api/telegram").json()["running"]
    api.put("/api/telegram", json={"enabled": False})
    time.sleep(0.2)
    assert not [t for t in tg.threads() if t.name == "telegram-poll"]
    assert api.get("/api/telegram").json()["state"] == "off"
    api.put("/api/telegram", json={"enabled": True})
    every = tg.threads()
    tg.stop()
    assert not _alive(every)
    assert not [t for t in threading.enumerate() if t.name.startswith("telegram")]


def test_conflict_deletes_webhook_once(api, hub):
    tg = tg_of(api)
    seq = [TelegramError("conflict", "Conflict: can't use getUpdates method while webhook is active", status=409)]

    class C(FakeClient):
        def get_updates(self, offset, timeout=25):
            if seq:
                raise seq.pop(0)
            return super().get_updates(offset, timeout)
    tg.client_factory = lambda token: C(token, hub)
    configure(api)
    deadline = time.time() + 3
    while time.time() < deadline and not hub.polls:
        time.sleep(0.02)
    assert ("deleteWebhook", None, None) in hub.calls and hub.polls


def _emit(api, type_, data, cam=3):
    api.ctx.runtime.handle_event(Event(type=type_, camera_id=cam, ts=time.time(), module="parking", data=data))


def test_notifications_tolls_fines_and_toggles(api, hub):
    configure(api)
    subscribe(api, hub, 42)
    tg = tg_of(api)
    base = len(hub.calls)
    _emit(api, "session_close", {"session_id": 1, "amount_kzt": 0, "closed_by": "space"})          # free: no message
    _emit(api, "session_close", {"session_id": 2, "amount_kzt": 21625, "closed_by": "space", "plate": "123ABC02",
                                 "space_label": "A-3", "entry_ts": time.time() - 3700, "duration_s": 3700})
    _emit(api, "violation_candidate", {"violation_id": 9, "zone_kind": "yellow_1_10", "zone_label": "Abay",
                                       "limit_s": 300, "elapsed_s": 312, "repeat": False, "fine_mrp": 5,
                                       "fine_kzt": 21625, "plate": "777AAA01", "plate_conf": 0.9})
    _emit(api, "camera_offline", {"camera_name": "Gate"})        # off by default
    assert tg.wait_idle(3)
    sent = [c for c in hub.calls[base:] if c[0] in ("sendMessage", "sendPhoto")]
    assert len(sent) == 2
    toll, fine = sent[0][2], sent[1][2]
    assert "21 625 ₸" in toll and "123ABC02" in toll and "A-3" in toll and "1:01:40" in toll
    assert "777AAA01" in fine and "21 625 ₸" in fine and "5" in fine
    api.put("/api/telegram", json={"notify": {"tolls": False, "camera_offline": True}})
    base = len(hub.calls)
    _emit(api, "session_close", {"session_id": 3, "amount_kzt": 500, "closed_by": "gate"})
    _emit(api, "camera_offline", {"camera_name": "Gate", "error": "timeout"})
    assert tg.wait_idle(3)
    sent = [c for c in hub.calls[base:] if c[0] == "sendMessage"]
    assert len(sent) == 1 and "Gate" in sent[0][2]


def test_photo_sent_when_snapshot_exists(api, hub):
    from sqlmodel import Session
    from api.models import SnapshotRow
    configure(api)
    subscribe(api, hub, 42)
    ctx = api.ctx
    (ctx.data_dir / "snapshots").mkdir(exist_ok=True)
    (ctx.data_dir / "snapshots" / "x_car.jpg").write_bytes(b"\xff\xd8jpeg")
    with Session(ctx.db) as s:
        row = SnapshotRow(camera_id=3, ts=time.time(), car_path="snapshots/x_car.jpg")
        s.add(row)
        s.commit()
        s.refresh(row)
    base = len(hub.calls)
    _emit(api, "session_close", {"session_id": 2, "amount_kzt": 900, "car_snapshot_id": row.id})
    assert tg_of(api).wait_idle(3)
    assert [c[0] for c in hub.calls[base:]] == ["sendPhoto"]


def test_429_retried_and_403_drops_subscriber(api, hub):
    configure(api)
    subscribe(api, hub, 42)
    subscribe(api, hub, 43)
    hub.fail[42] = [TelegramError("rate_limited", "Too Many Requests", retry_after=0.05, status=429)]
    hub.fail[43] = [TelegramError("blocked", "Forbidden: bot was blocked by the user", status=403)]
    base = len(hub.calls)
    _emit(api, "session_close", {"session_id": 2, "amount_kzt": 900})
    assert tg_of(api).wait_idle(3)
    assert len([c for c in hub.calls[base:] if c[1] == 42 and c[0] == "sendMessage"]) == 1
    assert [s["chat_id"] for s in api.get("/api/telegram/subscribers").json()] == [42]


def test_send_test_endpoint(api, hub):
    assert api.post("/api/telegram/test").status_code == 409
    configure(api)
    subscribe(api, hub, 42)
    r = api.post("/api/telegram/test")
    assert r.status_code == 200 and r.json()["sent"] == 1


def test_event_path_does_not_block(api, hub):
    configure(api)
    subscribe(api, hub, 42)
    gate = threading.Event()

    class Slow(FakeClient):
        def send_message(self, chat_id, text):
            gate.wait(2)
            super().send_message(chat_id, text)
    tg_of(api).client_factory = lambda token: Slow(token, hub)
    t0 = time.monotonic()
    _emit(api, "session_close", {"session_id": 2, "amount_kzt": 900})
    _emit(api, "session_close", {"session_id": 3, "amount_kzt": 900})
    assert time.monotonic() - t0 < 1.0
    gate.set()
    assert tg_of(api).wait_idle(5)
