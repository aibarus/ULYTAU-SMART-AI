"""Key/value settings with defaults, deep merge and dotted-path lookup."""
from __future__ import annotations

import copy
import threading

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from .models import Setting

DEFAULTS: dict = {
    "language_default": "kk",
    "modules_enabled": ["yellow_line", "parking"],
    "mrp_kzt": 4325,
    "retention_days": 14,
    "yl": {"grace_1_4": 60, "limit_1_10": 300, "grace_1_17": 30, "congestion_pct": 60,
           "plate_min_conf": 0.85, "same_car_gap_s": 900, "space_exempt": True},
    "engine": {"workers": 2, "cpu_budget_pct": 80},
    # the computer running the server signs in as admin without a password (LAN still needs one)
    "auth": {"local_auto_login": True},
}
PUBLIC_KEYS = tuple(DEFAULTS)
_MISSING = object()


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class SettingsStore:
    def __init__(self, db: Engine):
        self.db = db
        self._lock = threading.RLock()
        self._cache: dict | None = None

    def _load(self) -> dict:
        with self._lock:
            if self._cache is None:
                with Session(self.db) as s:
                    stored = {r.key: r.value for r in s.exec(select(Setting)).all()}
                self._cache = deep_merge(DEFAULTS, stored)
            return self._cache

    def all(self) -> dict:
        return copy.deepcopy(self._load())

    def public(self) -> dict:
        d = self._load()
        return copy.deepcopy({k: d[k] for k in PUBLIC_KEYS})

    def get(self, path: str, default=None):
        node = self._load()
        for part in path.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                return default
        return copy.deepcopy(node)

    def set(self, key: str, value) -> None:
        """Set a top-level key, or a nested one with a dotted path."""
        with self._lock:
            top, _, rest = key.partition(".")
            current = self._load().get(top, _MISSING)
            if rest:
                base = copy.deepcopy(current) if isinstance(current, dict) else {}
                node = base
                parts = rest.split(".")
                for p in parts[:-1]:
                    node = node.setdefault(p, {})
                node[parts[-1]] = value
                value = base
            with Session(self.db) as s:
                row = s.get(Setting, top)
                if row is None:
                    row = Setting(key=top, value=value)
                else:
                    row.value = copy.deepcopy(value)
                s.add(row)
                s.commit()
            self._cache = None

    def update(self, patch: dict) -> dict:
        with self._lock:
            merged = deep_merge(self._load(), patch)
            for k in patch:
                self.set(k, merged[k])
            return self.public()
