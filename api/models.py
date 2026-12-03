"""Platform tables. Modules declare their own SQLModel tables and share the same engine."""
from __future__ import annotations

import time
from typing import Any

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel


def _now() -> float:
    return time.time()


class User(SQLModel, table=True):
    __tablename__ = "users"
    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(index=True, unique=True)
    password_hash: str
    role: str = "viewer"                     # admin | operator | viewer
    language: str = "kk"
    created_ts: float = Field(default_factory=_now)


class ApiKey(SQLModel, table=True):
    __tablename__ = "api_keys"
    id: int | None = Field(default=None, primary_key=True)
    name: str
    scope: str = "read"                      # read | ingest
    key_hash: str = Field(index=True, unique=True)
    prefix: str = ""
    created_ts: float = Field(default_factory=_now)
    last_used_ts: float | None = None
    user_id: int | None = None


class Camera(SQLModel, table=True):
    __tablename__ = "cameras"
    id: int | None = Field(default=None, primary_key=True)
    name: str
    location: str = ""
    group: str = ""
    source_type: str = "rtsp"
    url: str = ""
    username: str = ""
    password: str = ""
    preset: str | None = None
    channel: int = 1
    modules: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    enabled: bool = True
    fps_cap: int = 8
    infer_size: int = 640
    created_ts: float = Field(default_factory=_now)


class ZoneRow(SQLModel, table=True):
    __tablename__ = "zones"
    id: int | None = Field(default=None, primary_key=True)
    camera_id: int = Field(index=True)
    kind: str
    label: str = ""
    polygon: list[list[float]] = Field(default_factory=list, sa_column=Column(JSON))
    params: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    position: int = 0


class SnapshotRow(SQLModel, table=True):
    __tablename__ = "snapshots"
    id: int | None = Field(default=None, primary_key=True)
    camera_id: int = Field(index=True)
    ts: float = Field(index=True)
    reason: str = "manual"
    track_id: int | None = None
    plate: str = Field(default="NA", index=True)     # unused: plates are not analysed (column kept)
    vehicle_cls: str = "car"
    body: str = "unknown"
    colour: str = "unknown"
    zone_id: int | None = None
    module: str = "core"
    frame_path: str = ""
    car_path: str = ""
    plate_path: str = ""


class AlertChannel(SQLModel, table=True):
    __tablename__ = "alert_channels"
    id: int | None = Field(default=None, primary_key=True)
    type: str
    name: str = ""
    config: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    enabled: bool = True


class AlertRule(SQLModel, table=True):
    __tablename__ = "alert_rules"
    id: int | None = Field(default=None, primary_key=True)
    event_type: str
    camera_ids: list[int] | None = Field(default=None, sa_column=Column(JSON))
    module: str | None = None
    channel_ids: list[int] = Field(default_factory=list, sa_column=Column(JSON))
    params: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    enabled: bool = True


class AlertEvent(SQLModel, table=True):
    __tablename__ = "alert_events"
    id: int | None = Field(default=None, primary_key=True)
    ts: float = Field(default_factory=_now, index=True)
    event_type: str
    channel_id: int
    status: str = "pending"                  # pending | sent | failed
    message: str = ""
    error: str | None = None
    attempts: int = 0
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))


class Setting(SQLModel, table=True):
    __tablename__ = "settings"
    key: str = Field(primary_key=True)
    value: Any = Field(default=None, sa_column=Column(JSON))


class EventRow(SQLModel, table=True):
    __tablename__ = "events"
    id: int | None = Field(default=None, primary_key=True)
    type: str = Field(index=True)
    camera_id: int = Field(index=True)
    ts: float = Field(index=True)
    module: str = "core"
    zone_id: int | None = None
    track_id: int | None = None
    plate: str = "NA"
    vehicle_cls: str | None = None
    body: str | None = None
    colour: str | None = None
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    snapshot_ids: list[int] = Field(default_factory=list, sa_column=Column(JSON))


class JobRow(SQLModel, table=True):
    __tablename__ = "test_jobs"
    id: str = Field(primary_key=True)
    created_ts: float = Field(default_factory=_now)
    filename: str = ""
    state: str = "uploaded"                  # uploaded | ready | processing | done | error
    progress: float = 0.0
    fps: float = 0.0
    events_count: int = 0
    error: str | None = None
    modules: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    speedup: float = 1.0
    zones: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    width: int = 0
    height: int = 0
    duration_s: float = 0.0
    video_fps: float = 0.0


from .telegram_models import TelegramSubscriber  # noqa: E402,F401  (registers the bot's table)
