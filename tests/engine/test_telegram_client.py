"""TelegramClient error classification and texts (HTTP fully faked)."""
from __future__ import annotations

import pytest
import requests

from engine.alerts.telegram_bot import TelegramClient, TelegramError, fine_text, fmt_kzt, toll_text


class Resp:
    def __init__(self, status, body):
        self.status_code, self._b, self.text = status, body, str(body)

    def json(self):
        return self._b


class Sess:
    def __init__(self, resp):
        self.resp, self.urls = resp, []

    def post(self, url, **kw):
        self.urls.append(url)
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp

    def close(self):
        pass


@pytest.mark.parametrize("status,body,kind", [
    (429, {"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 7}},
     "rate_limited"),
    (403, {"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked by the user"}, "blocked"),
    (401, {"ok": False, "error_code": 401, "description": "Unauthorized"}, "unauthorized"),
    (409, {"ok": False, "error_code": 409, "description": "Conflict"}, "conflict"),
    (502, {}, "server"),
    (400, {"ok": False, "error_code": 400, "description": "Bad Request"}, "bad_request"),
])
def test_errors_classified(status, body, kind):
    c = TelegramClient("1:x", session=Sess(Resp(status, body)))
    with pytest.raises(TelegramError) as e:
        c.send_message(1, "hi")
    assert e.value.kind == kind
    if kind == "rate_limited":
        assert e.value.retry_after == 7


def test_network_error_and_ok():
    with pytest.raises(TelegramError) as e:
        TelegramClient("1:x", session=Sess(requests.ConnectionError("down"))).get_me()
    assert e.value.kind == "network" and "1:x" not in str(e.value)
    s = Sess(Resp(200, {"ok": True, "result": {"username": "b"}}))
    assert TelegramClient("1:x", session=s).get_me() == {"username": "b"}
    assert s.urls == ["https://api.telegram.org/bot1:x/getMe"]


def test_texts_escape_and_format():
    tr = lambda k, d=None: d  # noqa: E731
    assert fmt_kzt(21625) == "21 625 ₸"
    t = toll_text({"ts": 0, "data": {"amount_kzt": 1200, "plate": "NA", "space_label": "<A1>"}}, tr, "Cam")
    assert "&lt;A1&gt;" in t and "not read" in t
    f = fine_text({"ts": 0, "data": {"zone_kind": "yellow_1_10", "fine_kzt": 21625, "fine_mrp": 5,
                                     "plate": "123ABC02", "elapsed_s": 312, "limit_s": 300}}, tr, "Cam")
    assert "123ABC02" in f and "5 MRP" in f and "5:12" in f
