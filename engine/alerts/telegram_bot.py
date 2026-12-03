"""Telegram Bot API client for the subscription bot, plus the localised notification texts.

The client only wraps HTTP (requests): every failure becomes a TelegramError whose `kind` says
what the caller should do (retry later, drop the chat, stop polling...). Nothing here talks to the
database; api/telegram_bot.py drives it.
"""
from __future__ import annotations

import html
import threading
import time
from typing import Callable

import requests

from .captions import fmt_duration, fmt_ts

API = "https://api.telegram.org"
NBSP = " "
Tr = Callable[..., str]


class TelegramError(Exception):
    """kind: network | rate_limited | blocked | unauthorized | conflict | bad_request | server"""

    def __init__(self, kind: str, message: str, retry_after: float | None = None, status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after
        self.status = status


class TelegramClient:
    def __init__(self, token: str, timeout: float = 10.0, session: requests.Session | None = None):
        self.token = token.strip()
        self.timeout = timeout
        self.http = session or requests.Session()

    def close(self) -> None:
        try:
            self.http.close()
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- low level
    def call(self, method: str, *, json: dict | None = None, data: dict | None = None, files: dict | None = None,
             timeout: float | None = None):
        url = f"{API}/bot{self.token}/{method}"
        try:
            r = self.http.post(url, json=json, data=data, files=files, timeout=timeout or self.timeout)
        except requests.RequestException as e:
            raise TelegramError("network", f"telegram unreachable: {e.__class__.__name__}") from None
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code == 200 and body.get("ok"):
            return body.get("result")
        desc = str(body.get("description") or r.text or r.status_code)[:200]
        code = int(body.get("error_code") or r.status_code)
        if code == 429:
            ra = (body.get("parameters") or {}).get("retry_after")
            raise TelegramError("rate_limited", desc, retry_after=float(ra) if ra else 5.0, status=code)
        if code == 403:
            raise TelegramError("blocked", desc, status=code)
        if code in (401, 404):     # a wrong or revoked token answers 401 (sometimes 404)
            raise TelegramError("unauthorized", desc, status=code)
        if code == 409:
            raise TelegramError("conflict", desc, status=code)
        if code >= 500:
            raise TelegramError("server", desc, status=code)
        raise TelegramError("bad_request", desc, status=code)

    # ---------------------------------------------------------------- methods
    def get_me(self) -> dict:
        return self.call("getMe") or {}

    def delete_webhook(self) -> None:
        self.call("deleteWebhook", json={"drop_pending_updates": False})

    def get_updates(self, offset: int | None, timeout: int = 25) -> list[dict]:
        body: dict = {"timeout": timeout, "allowed_updates": ["message", "my_chat_member"]}
        if offset is not None:
            body["offset"] = offset
        return self.call("getUpdates", json=body, timeout=timeout + 10) or []

    def send_message(self, chat_id: int, text: str) -> None:
        self.call("sendMessage", json={"chat_id": chat_id, "text": text[:4096], "parse_mode": "HTML",
                                       "disable_web_page_preview": True})

    def send_photo(self, chat_id: int, photo: bytes | str, caption: str):
        """`photo` is JPEG bytes or the file_id of an earlier upload. Returns the sent Message."""
        if isinstance(photo, str):
            return self.call("sendPhoto", json={"chat_id": chat_id, "photo": photo, "caption": caption[:1024],
                                                "parse_mode": "HTML"})
        return self.call("sendPhoto", data={"chat_id": chat_id, "caption": caption[:1024], "parse_mode": "HTML"},
                         files={"photo": ("snapshot.jpg", photo, "image/jpeg")}, timeout=self.timeout + 20)

    def delete_message(self, chat_id: int, message_id: int) -> None:
        self.call("deleteMessage", json={"chat_id": chat_id, "message_id": message_id})


class RateLimiter:
    """Telegram's limits: about 30 messages/s overall and 1 message/s per chat. `wait` sleeps on
    the stop event, so a shutdown never waits for the limiter."""

    def __init__(self, global_per_s: float = 25.0, per_chat_s: float = 1.05):
        self.min_gap = 1.0 / global_per_s if global_per_s > 0 else 0.0
        self.per_chat_s = per_chat_s
        self._last = 0.0
        self._chat: dict[int, float] = {}
        self._lock = threading.Lock()
        self._paused_until = 0.0

    def pause(self, seconds: float) -> None:
        with self._lock:
            self._paused_until = max(self._paused_until, time.monotonic() + seconds)

    def delay_for(self, chat_id: int) -> float:
        with self._lock:
            now = time.monotonic()
            return max(0.0, self._paused_until - now, self._last + self.min_gap - now,
                       self._chat.get(chat_id, -1e9) + self.per_chat_s - now)

    def mark(self, chat_id: int) -> None:
        with self._lock:
            now = time.monotonic()
            self._last = now
            self._chat[chat_id] = now
            if len(self._chat) > 5000:
                cut = now - 60
                self._chat = {k: v for k, v in self._chat.items() if v > cut}

    def wait(self, chat_id: int, stop: threading.Event) -> bool:
        """Sleep until `chat_id` may be messaged. False if `stop` was set meanwhile."""
        while True:
            d = self.delay_for(chat_id)
            if d <= 0:
                return not stop.is_set()
            if stop.wait(min(d, 1.0)):
                return False


# -------------------------------------------------------------------- texts

def fmt_kzt(v: float) -> str:
    """21625 → '21 625 ₸' with non-breaking spaces, like the console."""
    s = f"{int(round(float(v))):,}".replace(",", NBSP)
    return f"{s}{NBSP}₸"


def _e(v) -> str:
    return html.escape(str(v), quote=False)


def plate_text(v) -> str | None:
    p = str(v or "").strip()
    return p if p and p.upper() != "NA" else None


def _line(tr: Tr, key: str, default: str, value: str) -> str:
    return f"{_e(tr(f'telegram.{key}', default))}: {value}"


def toll_text(event: dict, tr: Tr, camera_name: str, tz: str = "Asia/Almaty") -> str:
    d = event.get("data") or {}
    lines = [f"<b>{_e(tr('telegram.toll_title', 'Parking fee'))}: {_e(fmt_kzt(d.get('amount_kzt') or 0))}</b>"]
    lines.append(_line(tr, "camera", "Camera", _e(camera_name)))
    if d.get("space_label"):
        lines.append(_line(tr, "space", "Space", _e(d["space_label"])))
    plate = plate_text(d.get("plate"))
    lines.append(_line(tr, "plate", "Plate", f"<code>{_e(plate)}</code>" if plate else
                       _e(tr("telegram.plate_unknown", "not read"))))
    if d.get("entry_ts"):
        lines.append(_line(tr, "entry", "Entry", _e(fmt_ts(float(d["entry_ts"]), tz))))
    end = d.get("exit_ts") or event.get("ts")
    if end:
        lines.append(_line(tr, "exit", "Exit", _e(fmt_ts(float(end), tz))))
    if d.get("duration_s") is not None:
        lines.append(_line(tr, "duration", "Duration", _e(fmt_duration(float(d["duration_s"])))))
    lines.append(_line(tr, "amount", "Amount", f"<b>{_e(fmt_kzt(d.get('amount_kzt') or 0))}</b>"))
    return "\n".join(lines)


def fine_text(event: dict, tr: Tr, camera_name: str, tz: str = "Asia/Almaty") -> str:
    d = event.get("data") or {}
    kind = d.get("zone_kind") or ""
    zone = tr(f"enum.zone.{kind}", kind) if kind else ""
    lines = [f"<b>{_e(tr('telegram.fine_title', 'Violation'))}: {_e(zone)}</b>" if zone else
             f"<b>{_e(tr('telegram.fine_title', 'Violation'))}</b>"]
    lines.append(_line(tr, "camera", "Camera", _e(camera_name)))
    if event.get("ts"):
        lines.append(_line(tr, "time", "Time", _e(fmt_ts(float(event["ts"]), tz))))
    if d.get("zone_label"):
        lines.append(_line(tr, "zone", "Zone", _e(d["zone_label"])))
    plate = plate_text(d.get("plate"))
    lines.append(_line(tr, "plate", "Plate", f"<code>{_e(plate)}</code>" if plate else
                       _e(tr("telegram.plate_unknown", "not read"))))
    if d.get("elapsed_s") is not None:
        stood = fmt_duration(float(d["elapsed_s"]))
        if d.get("limit_s"):
            stood += f" ({tr('telegram.limit', 'limit')} {fmt_duration(float(d['limit_s']))})"
        lines.append(_line(tr, "stood", "Stood", _e(stood)))
    if d.get("fine_kzt") is not None:
        fine = f"<b>{_e(fmt_kzt(d['fine_kzt']))}</b>"
        if d.get("fine_mrp"):
            fine += f" ({_e(tr('telegram.mrp', '{n} MRP').replace('{n}', _num(d['fine_mrp'])))})"
        lines.append(_line(tr, "fine", "Fine", fine))
    if d.get("repeat"):
        lines.append(_e(tr("telegram.repeat", "Repeat violation")))
    return "\n".join(lines)


def offline_text(event: dict, tr: Tr, camera_name: str, tz: str = "Asia/Almaty") -> str:
    d = event.get("data") or {}
    lines = [f"<b>{_e(tr('telegram.offline_title', 'Camera offline'))}</b>",
             _line(tr, "camera", "Camera", _e(camera_name))]
    if event.get("ts"):
        lines.append(_line(tr, "time", "Time", _e(fmt_ts(float(event["ts"]), tz))))
    if d.get("error"):
        lines.append(_e(str(d["error"])[:300]))
    return "\n".join(lines)


def _num(v) -> str:
    f = float(v)
    return str(int(f)) if f == int(f) else f"{f:g}"


TEXTS = {"session_close": toll_text, "violation_candidate": fine_text, "camera_offline": offline_text}
