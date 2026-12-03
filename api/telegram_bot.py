"""Telegram subscription bot: the admin pastes a bot token and sets a password in the console;
anyone who sends that password to the bot gets parking fees, fines (and optionally camera
outages) as Telegram messages.

Two daemon threads, both stopped through Events (Ctrl+C / app shutdown on Windows and Linux):
- the poller long-polls getUpdates (runs only while a token is set and the bot is enabled;
  restarted when the token changes) and answers /start, /stop, /help and password attempts;
- the sender turns runtime events into messages and delivers them within Telegram's rate limits
  (≤ 25 msg/s overall, ~1 msg/s per chat, 429 retry_after honoured, 403 drops the subscriber).
Runtime.handle_event only calls `on_event`, which queues and returns at once.
"""
from __future__ import annotations

import heapq
import itertools
import logging
import re
import threading
import time
from typing import Callable

from sqlmodel import Session, col, select

from engine.alerts.telegram_bot import TEXTS, RateLimiter, TelegramClient, TelegramError

from .auth import check_password, hash_password
from .locale import LANGS, translator
from .models import SnapshotRow
from .telegram_models import TelegramSubscriber

log = logging.getLogger("telegram")

SETTINGS_KEY = "telegram_bot"
MASK = "***"
TOKEN_RE = re.compile(r"^\d{3,}:[A-Za-z0-9_-]{20,}$")
NOTIFY_KEYS = ("tolls", "fines", "camera_offline")
EVENT_TOGGLE = {"session_close": "tolls", "violation_candidate": "fines", "camera_offline": "camera_offline"}
DEFAULT_CFG: dict = {"token": "", "enabled": True, "password_hash": "",
                     "notify": {"tolls": True, "fines": True, "camera_offline": False}}
MAX_FAILURES = 5              # wrong passwords in a row before a lockout
LOCK_BASE_S = 3600.0          # first lockout 1 h, then 2 h, 4 h ... up to a day
LOCK_MAX_S = 86400.0
SEND_ATTEMPTS = 4
SEND_BACKOFF = (2.0, 10.0, 30.0)
MAX_PENDING = 2000


def _lang_of(code: str | None, default: str) -> str:
    c = (code or "").lower()[:2]
    if c in LANGS:
        return c
    if c in ("uk", "be"):        # neighbours read Russian more readily than the default
        return "ru"
    return default if default in LANGS else "kk"


class _Poller:
    def __init__(self, token: str, client: TelegramClient):
        self.token = token
        self.client = client
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None

    def alive(self) -> bool:
        return self.thread is not None and self.thread.is_alive()


class TelegramService:
    def __init__(self, ctx, runtime=None, *, client_factory: Callable[[str], TelegramClient] = TelegramClient,
                 poll_timeout: int = 25, limiter: RateLimiter | None = None, min_poll_gap: float = 1.0,
                 backoff: tuple[float, ...] = SEND_BACKOFF):
        self.ctx = ctx
        self.rt = runtime
        self.client_factory = client_factory
        self.poll_timeout = poll_timeout
        self.min_poll_gap = min_poll_gap
        self.backoff = backoff
        self.limiter = limiter or RateLimiter()
        self._lock = threading.RLock()
        self._started = False
        self._poller: _Poller | None = None
        self._old_pollers: list[_Poller] = []
        self._status: dict = {"state": "off", "error": None, "since": time.time(), "last_poll_ts": None}
        self._bot: dict | None = None
        self._chats: dict[int, dict] = {}            # wrong-password counters and lockouts per chat
        # sender
        self._heap: list[tuple[float, int, dict]] = []
        self._seq = itertools.count()
        self._cv = threading.Condition()
        self._send_stop = threading.Event()
        self._sender: threading.Thread | None = None
        self._busy = False
        self._send_client: TelegramClient | None = None
        self.stats = {"sent": 0, "failed": 0, "dropped": 0}

    # ================================================================ configuration
    def config(self) -> dict:
        stored = self.ctx.settings.get(SETTINGS_KEY, None) or {}
        cfg = {**DEFAULT_CFG, **{k: v for k, v in stored.items() if k in DEFAULT_CFG}}
        cfg["notify"] = {k: bool((stored.get("notify") or {}).get(k, DEFAULT_CFG["notify"][k])) for k in NOTIFY_KEYS}
        return cfg

    def _save(self, cfg: dict) -> None:
        self.ctx.settings.set(SETTINGS_KEY, cfg)

    def update_config(self, *, token: str | None = None, password: str | None = None, enabled: bool | None = None,
                      notify: dict | None = None, drop_subscribers: bool = False) -> None:
        """Raise ValueError on bad input. A masked token ("***") or None keeps the stored one."""
        with self._lock:
            cfg = self.config()
            if token is not None and token != MASK:
                token = token.strip()
                if token and not TOKEN_RE.match(token):
                    raise ValueError("token: expected the form 123456789:AA... given by @BotFather")
                if token != cfg["token"]:
                    cfg["token"] = token
                    self._bot = None
            if password:
                if not 4 <= len(password) <= 128:
                    raise ValueError("password: 4 to 128 characters")
                cfg["password_hash"] = hash_password(password)
                self._chats.clear()                  # fresh password, fresh attempts
            if enabled is not None:
                cfg["enabled"] = bool(enabled)
            if notify:
                for k in NOTIFY_KEYS:
                    if k in notify:
                        cfg["notify"][k] = bool(notify[k])
            self._save(cfg)
            if drop_subscribers:
                with Session(self.ctx.db) as s:
                    for r in s.exec(select(TelegramSubscriber)).all():
                        s.delete(r)
                    s.commit()
        self.apply()

    def status(self) -> dict:
        cfg = self.config()
        tok = cfg["token"]
        with self._lock:
            st = dict(self._status)
            bot = dict(self._bot) if self._bot else None
            running = bool(self._poller and self._poller.alive())
        if not tok or not cfg["enabled"]:
            st = {**st, "state": "off", "error": None}
        return {
            "configured": bool(tok), "enabled": cfg["enabled"], "token": MASK if tok else "",
            "token_hint": f"{tok.split(':', 1)[0]}:…" if tok else "", "has_password": bool(cfg["password_hash"]),
            "notify": cfg["notify"], "running": running, "state": st["state"], "error": st["error"],
            "since": st["since"], "last_poll_ts": st["last_poll_ts"],
            "bot_username": bot.get("username") if bot else None, "bot_name": bot.get("first_name") if bot else None,
            "link": f"https://t.me/{bot['username']}" if bot and bot.get("username") else None,
            "subscribers": self.subscriber_count(), "language": self._lang(),
        }

    def _set_status(self, poller: _Poller | None, state: str, error: str | None = None, **extra) -> None:
        with self._lock:
            if poller is not None and poller is not self._poller:
                return                               # a stale poller does not speak for the bot
            if self._status.get("state") != state:
                self._status["since"] = time.time()
            self._status.update(state=state, error=error, **extra)

    def _lang(self) -> str:
        return self.ctx.settings.get("language_default", "kk") or "kk"

    # ================================================================ lifecycle
    def start(self) -> None:
        with self._lock:
            self._started = True
            if self._sender is None or not self._sender.is_alive():
                self._send_stop.clear()
                self._sender = threading.Thread(target=self._send_loop, name="telegram-send", daemon=True)
                self._sender.start()
        self.apply()

    def stop(self, timeout: float = 2.0) -> None:
        with self._lock:
            self._started = False
            pollers = [p for p in [self._poller, *self._old_pollers] if p is not None]
            self._poller = None
            self._old_pollers = []
            sender, self._sender = self._sender, None
        self._send_stop.set()
        with self._cv:
            self._cv.notify_all()
        for p in pollers:
            p.stop.set()
        for p in pollers:
            if p.thread is not None:
                p.thread.join(timeout=timeout)
            p.client.close()
        if sender is not None:
            sender.join(timeout=timeout)
        if self._send_client is not None:
            self._send_client.close()
            self._send_client = None

    def apply(self) -> None:
        """Start, restart or stop the poller to match the stored token / enabled switch."""
        cfg = self.config()
        want = cfg["token"] if (cfg["token"] and cfg["enabled"] and self._started) else None
        with self._lock:
            cur = self._poller
            if cur is not None and cur.token == want and cur.alive():
                return
            if cur is not None:
                cur.stop.set()                       # it exits after its current long poll
                self._old_pollers = [p for p in self._old_pollers if p.alive()] + [cur]
                self._poller = None
            if want is None:
                self._status.update(state="off", error=None, since=time.time())
                return
            p = _Poller(want, self.client_factory(want))
            self._poller = p
            self._status.update(state="starting", error=None, since=time.time())
            p.thread = threading.Thread(target=self._poll_loop, args=(p,), name="telegram-poll", daemon=True)
            p.thread.start()

    def threads(self) -> list[threading.Thread]:
        """Live threads of this service (tests check that none leak)."""
        with self._lock:
            ps = [p for p in [self._poller, *self._old_pollers] if p is not None]
            out = [p.thread for p in ps if p.thread is not None and p.thread.is_alive()]
            if self._sender is not None and self._sender.is_alive():
                out.append(self._sender)
        return out

    # ================================================================ polling
    def _poll_loop(self, p: _Poller) -> None:
        offset: int | None = None
        backoff = 1.0
        conflicts = 0
        webhook_dropped = False
        while not p.stop.is_set():
            try:
                if self._bot is None or self._bot.get("_token") != p.token:
                    me = p.client.get_me()
                    with self._lock:
                        if p is self._poller:
                            self._bot = {"username": me.get("username"), "first_name": me.get("first_name"),
                                         "id": me.get("id"), "_token": p.token}
                t0 = time.monotonic()
                updates = p.client.get_updates(offset, timeout=self.poll_timeout)
                if p.stop.is_set() or p is not self._poller:
                    return                           # stale: leave its updates for the new poller
                self._set_status(p, "running", None, last_poll_ts=time.time())
                backoff, conflicts = 1.0, 0
                for u in updates:
                    offset = int(u.get("update_id", 0)) + 1
                    try:
                        self.handle_update(u, p.client, p.stop)
                    except Exception:  # noqa: BLE001
                        log.exception("telegram update could not be handled")
                if not updates and time.monotonic() - t0 < 0.5:
                    p.stop.wait(self.min_poll_gap)   # an instant empty answer must not become a busy loop
            except TelegramError as e:
                if e.kind == "unauthorized":
                    log.warning("telegram bot token rejected: %s", e)
                    self._set_status(p, "unauthorized", str(e))
                    return                           # waits for a new token
                if e.kind == "conflict":
                    conflicts += 1
                    if not webhook_dropped and "webhook" in str(e).lower():
                        webhook_dropped = True
                        try:
                            p.client.delete_webhook()
                            log.info("telegram webhook removed so that getUpdates can be used")
                            continue
                        except TelegramError:
                            pass
                    if conflicts >= 3:
                        self._set_status(p, "conflict", str(e))
                    delay = min(60.0, 5.0 * conflicts)
                elif e.kind == "rate_limited":
                    delay = float(e.retry_after or 5.0)
                else:
                    self._set_status(p, "error", str(e))
                    delay = backoff
                    backoff = min(60.0, backoff * 2)
                p.stop.wait(delay)
            except Exception as e:  # noqa: BLE001
                log.exception("telegram polling failed")
                self._set_status(p, "error", f"{e.__class__.__name__}: {e}")
                p.stop.wait(backoff)
                backoff = min(60.0, backoff * 2)

    # ================================================================ dialogue
    def handle_update(self, upd: dict, client: TelegramClient, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        cm = upd.get("my_chat_member")
        if cm:
            chat = cm.get("chat") or {}
            status = (cm.get("new_chat_member") or {}).get("status")
            if chat.get("type") == "private" and status in ("kicked", "left"):
                self.remove_chat(int(chat["id"]))
            return
        msg = upd.get("message")
        if not msg:
            return
        chat = msg.get("chat") or {}
        chat_id = chat.get("id")
        text = (msg.get("text") or "").strip()
        if chat_id is None or not text:
            return
        chat_id = int(chat_id)
        sender = msg.get("from") or {}
        lang = _lang_of(sender.get("language_code"), self._lang())
        tr = translator(lang)
        cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else None

        def reply(key: str, default: str, **kw) -> None:
            s = tr(f"telegram.{key}", default)
            for k, v in kw.items():
                s = s.replace("{" + k + "}", str(v))
            self._reply(client, chat_id, s, stop)

        if chat.get("type") != "private":
            if cmd in ("/start", "/stop", "/help"):
                reply("private_only", "Please write to me in a private chat.")
            return
        sub = self._subscriber(chat_id)
        if cmd == "/start":
            if sub:
                reply("already", "You are already subscribed. Send /stop to unsubscribe.")
            elif not self.config()["password_hash"]:
                reply("no_password", "The bot is not ready yet: the administrator has not set a password.")
            else:
                reply("ask_password", "Hello! Send the password to receive notifications.")
        elif cmd == "/stop":
            if sub:
                self.remove_chat(chat_id)
                reply("stopped", "You have unsubscribed. Send /start to subscribe again.")
            else:
                reply("not_subscribed", "You are not subscribed. Send /start.")
        elif cmd is not None:
            reply("subscribed_help" if sub else "help",
                  "/start — subscribe, /stop — unsubscribe")
        elif sub:
            reply("already", "You are already subscribed. Send /stop to unsubscribe.")
        else:
            self._try_password(client, chat_id, msg, text, sender, lang, reply, stop)

    def _try_password(self, client, chat_id: int, msg: dict, text: str, sender: dict, lang: str, reply,
                      stop: threading.Event) -> None:
        now = time.time()
        with self._lock:
            st = self._chats.setdefault(chat_id, {"failures": 0, "lockouts": 0, "locked_until": 0.0,
                                                  "told_locked": 0.0})
            if len(self._chats) > 10000:
                self._chats = {k: v for k, v in self._chats.items() if v["locked_until"] > now or k == chat_id}
            locked = st["locked_until"] > now
        if locked:
            if now - st["told_locked"] > 60:          # do not answer a spammer every time
                st["told_locked"] = now
                reply("locked", "Too many wrong attempts. Try again in {minutes} min.",
                      minutes=max(1, int((st["locked_until"] - now + 59) // 60)))
            return
        h = self.config()["password_hash"]
        if not h:
            reply("no_password", "The bot is not ready yet: the administrator has not set a password.")
            return
        ok = check_password(text, h)
        self._forget_message(client, chat_id, msg)    # the attempt should not stay in the chat history
        if ok:
            with self._lock:
                self._chats.pop(chat_id, None)
            self._add_subscriber(chat_id, sender, lang)
            log.info("telegram: chat %s subscribed", chat_id)
            reply("subscribed", "Subscribed. You will receive notifications.")
            return
        with self._lock:
            st["failures"] += 1
            if st["failures"] >= MAX_FAILURES:
                st["failures"] = 0
                st["lockouts"] += 1
                st["locked_until"] = now + min(LOCK_MAX_S, LOCK_BASE_S * 2 ** (st["lockouts"] - 1))
                st["told_locked"] = now
                left = 0
            else:
                left = MAX_FAILURES - st["failures"]
        if left:
            reply("wrong_password", "Wrong password. Attempts left: {n}.", n=left)
        else:
            log.warning("telegram: chat %s locked out after %d wrong passwords", chat_id, MAX_FAILURES)
            reply("locked", "Too many wrong attempts. Try again in {minutes} min.",
                  minutes=int((st["locked_until"] - now + 59) // 60))

    def _forget_message(self, client, chat_id: int, msg: dict) -> None:
        mid = msg.get("message_id")
        if mid is None:
            return
        try:
            client.delete_message(chat_id, int(mid))
        except TelegramError:
            pass

    def _reply(self, client, chat_id: int, text: str, stop: threading.Event) -> None:
        if not self.limiter.wait(chat_id, stop):
            return
        self.limiter.mark(chat_id)
        try:
            client.send_message(chat_id, text)
        except TelegramError as e:
            if e.kind == "rate_limited":
                self.limiter.pause(float(e.retry_after or 5))
            elif e.kind == "blocked":
                self.remove_chat(chat_id)
            log.info("telegram reply to %s failed: %s", chat_id, e)

    # ================================================================ subscribers
    def _subscriber(self, chat_id: int) -> TelegramSubscriber | None:
        with Session(self.ctx.db) as s:
            return s.exec(select(TelegramSubscriber).where(TelegramSubscriber.chat_id == chat_id)).first()

    def _add_subscriber(self, chat_id: int, sender: dict, lang: str) -> None:
        with Session(self.ctx.db) as s:
            row = s.exec(select(TelegramSubscriber).where(TelegramSubscriber.chat_id == chat_id)).first()
            if row is None:
                row = TelegramSubscriber(chat_id=chat_id)
            row.username = str(sender.get("username") or "")[:64]
            row.first_name = " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x)[:128]
            row.language = str(sender.get("language_code") or lang)[:8]
            s.add(row)
            s.commit()

    def remove_chat(self, chat_id: int) -> bool:
        with Session(self.ctx.db) as s:
            row = s.exec(select(TelegramSubscriber).where(TelegramSubscriber.chat_id == chat_id)).first()
            if row is None:
                return False
            s.delete(row)
            s.commit()
        log.info("telegram: chat %s unsubscribed", chat_id)
        return True

    def remove_subscriber(self, sub_id: int) -> bool:
        with Session(self.ctx.db) as s:
            row = s.get(TelegramSubscriber, sub_id)
            if row is None:
                return False
            s.delete(row)
            s.commit()
        return True

    def subscribers(self) -> list[dict]:
        with Session(self.ctx.db) as s:
            rows = s.exec(select(TelegramSubscriber).order_by(col(TelegramSubscriber.subscribed_ts).desc())).all()
        return [{"id": r.id, "chat_id": r.chat_id, "username": r.username or None, "first_name": r.first_name,
                 "language": r.language, "subscribed_ts": r.subscribed_ts, "last_sent_ts": r.last_sent_ts,
                 "sent_count": r.sent_count} for r in rows]

    def subscriber_count(self) -> int:
        with Session(self.ctx.db) as s:
            return len(s.exec(select(TelegramSubscriber.id)).all())

    def _chat_ids(self) -> list[int]:
        with Session(self.ctx.db) as s:
            return [int(x) for x in s.exec(select(TelegramSubscriber.chat_id)).all()]

    def _mark_sent(self, chat_id: int) -> None:
        with Session(self.ctx.db) as s:
            row = s.exec(select(TelegramSubscriber).where(TelegramSubscriber.chat_id == chat_id)).first()
            if row is not None:
                row.last_sent_ts = time.time()
                row.sent_count = (row.sent_count or 0) + 1
                s.add(row)
                s.commit()

    # ================================================================ notifications
    @staticmethod
    def wants(event: dict, cfg: dict) -> bool:
        toggle = EVENT_TOGGLE.get(event.get("type", ""))
        if toggle is None or not cfg["token"] or not cfg["enabled"] or not cfg["notify"].get(toggle):
            return False
        if event["type"] == "session_close":
            try:
                return float((event.get("data") or {}).get("amount_kzt") or 0) > 0
            except (TypeError, ValueError):
                return False
        return True

    def on_event(self, event: dict) -> bool:
        """Called on the event path: decide cheaply and queue. Never blocks, never raises."""
        try:
            if not self._started or event.get("type") not in EVENT_TOGGLE:
                return False
            if not self.wants(event, self.config()):
                return False
            return self._push({"kind": "event", "event": dict(event)})
        except Exception:  # noqa: BLE001
            log.exception("telegram notification could not be queued")
            return False

    def _push(self, job: dict, delay: float = 0.0) -> bool:
        with self._cv:
            if len(self._heap) >= MAX_PENDING:
                self.stats["dropped"] += 1
                return False
            heapq.heappush(self._heap, (time.monotonic() + delay, next(self._seq), job))
            self._cv.notify()
        return True

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """True once nothing is queued or being sent (tests)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._cv:
                if not self._heap and not self._busy:
                    return True
            time.sleep(0.01)
        return False

    def _send_loop(self) -> None:
        while not self._send_stop.is_set():
            with self._cv:
                while not self._send_stop.is_set() and (not self._heap or self._heap[0][0] > time.monotonic()):
                    wait = None if not self._heap else max(0.01, self._heap[0][0] - time.monotonic())
                    self._cv.wait(timeout=wait if wait is not None else 1.0)
                if self._send_stop.is_set():
                    return
                _, _, job = heapq.heappop(self._heap)
                self._busy = True
            try:
                if job["kind"] == "event":
                    self._expand(job["event"])
                else:
                    self._deliver(job)
            except Exception:  # noqa: BLE001
                log.exception("telegram delivery failed")
            finally:
                with self._cv:
                    self._busy = False

    def _client(self, token: str) -> TelegramClient:
        if self._send_client is None or self._send_client.token != token:
            if self._send_client is not None:
                self._send_client.close()
            self._send_client = self.client_factory(token)
        return self._send_client

    def render(self, event: dict) -> str:
        cid = event.get("camera_id")
        spec = self.rt.cameras.get(cid) if self.rt is not None else None
        name = spec.name if spec else ((event.get("data") or {}).get("camera_name") or f"#{cid}")
        if event.get("zone_id") is not None and self.rt is not None:
            data = event.setdefault("data", {})
            for z in self.rt.zones_for(cid):
                if z.id == event["zone_id"]:
                    data.setdefault("zone_kind", z.kind)
                    if event["type"] == "violation_candidate":
                        data.setdefault("zone_label", z.label)
                    elif not data.get("space_label") and z.kind == "space":
                        data["space_label"] = z.label
                    break
        return TEXTS[event["type"]](event, translator(self._lang()), name)

    def photo_for(self, event: dict) -> bytes | None:
        """Tolls: the car standing in the space (crop, else its frame); fines: the newest evidence frame."""
        d = event.get("data") or {}
        tries: list[tuple[int, str]] = []
        car_snap = d.get("car_snapshot_id")
        if car_snap:
            tries += [(int(car_snap), "car"), (int(car_snap), "frame")]
        for sid in reversed([int(x) for x in event.get("snapshot_ids") or [] if x]):
            if event.get("type") == "session_close" and car_snap:
                break                        # the exit photo of a freed space shows an empty space
            tries += [(sid, "frame"), (sid, "car")]
        if not tries:
            return None
        with Session(self.ctx.db) as s:
            for sid, kind in tries:
                row = s.get(SnapshotRow, sid)
                rel = getattr(row, f"{kind}_path", "") if row is not None else ""
                if rel:
                    p = self.ctx.data_dir / rel
                    try:
                        if p.is_file():
                            return p.read_bytes()
                    except OSError:
                        continue
        return None

    def _expand(self, event: dict) -> None:
        cfg = self.config()
        if not self.wants(event, cfg):
            return
        chats = self._chat_ids()
        if not chats:
            return
        text = self.render(event)
        photo = None
        if event["type"] != "camera_offline":
            photo = self.photo_for(event)
        shared = {"bytes": photo, "file_id": None}
        for chat in chats:
            self._push({"kind": "send", "chat_id": chat, "text": text, "photo": shared, "attempt": 0,
                        "token": cfg["token"]})

    def _deliver(self, job: dict) -> None:
        cfg = self.config()
        if not cfg["token"] or cfg["token"] != job["token"] or not cfg["enabled"]:
            return                                     # bot switched off or replaced meanwhile
        chat = job["chat_id"]
        if not self.limiter.wait(chat, self._send_stop):
            return
        self.limiter.mark(chat)
        client = self._client(cfg["token"])
        photo = job.get("photo") or {}
        try:
            if photo.get("file_id") or photo.get("bytes"):
                try:
                    res = client.send_photo(chat, photo.get("file_id") or photo["bytes"], job["text"])
                    sizes = (res or {}).get("photo") if isinstance(res, dict) else None
                    if sizes and not photo.get("file_id"):
                        photo["file_id"] = sizes[-1].get("file_id")   # later chats reuse the upload
                except TelegramError as e:
                    if e.kind != "bad_request":
                        raise
                    client.send_message(chat, job["text"])          # a photo Telegram refuses: text only
            else:
                client.send_message(chat, job["text"])
        except TelegramError as e:
            self._failed(job, e)
            return
        self.stats["sent"] += 1
        self._mark_sent(chat)

    def _failed(self, job: dict, e: TelegramError) -> None:
        chat = job["chat_id"]
        if e.kind == "blocked":
            log.info("telegram: chat %s blocked the bot, unsubscribed", chat)
            self.remove_chat(chat)
            return
        if e.kind == "unauthorized":
            self._set_status(None, "unauthorized", str(e))
            self.stats["failed"] += 1
            return
        if e.kind in ("rate_limited", "network", "server") and job["attempt"] + 1 < SEND_ATTEMPTS:
            if e.kind == "rate_limited":
                delay = float(e.retry_after or 5.0)
                self.limiter.pause(delay)
            else:
                delay = self.backoff[min(job["attempt"], len(self.backoff) - 1)]
            self._push({**job, "attempt": job["attempt"] + 1}, delay=delay)
            return
        self.stats["failed"] += 1
        log.warning("telegram message to %s failed: %s", chat, e)

    # ================================================================ test message
    def send_test(self) -> dict:
        cfg = self.config()
        if not cfg["token"]:
            raise RuntimeError("telegram bot is not configured")
        text = translator(self._lang())("telegram.test", "Test notification from the CCTV platform.")
        client = self.client_factory(cfg["token"])
        sent = failed = removed = 0
        errors: list[str] = []
        stop = threading.Event()
        try:
            for chat in self._chat_ids():
                self.limiter.wait(chat, stop)
                self.limiter.mark(chat)
                try:
                    client.send_message(chat, text)
                    sent += 1
                    self._mark_sent(chat)
                except TelegramError as e:
                    if e.kind == "blocked":
                        self.remove_chat(chat)
                        removed += 1
                    else:
                        failed += 1
                        if str(e) not in errors:
                            errors.append(str(e))
                        if e.kind == "unauthorized":
                            break
        finally:
            client.close()
        return {"sent": sent, "failed": failed, "removed": removed, "errors": errors[:3]}
