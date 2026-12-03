"""Module plugin interface. Yellow Line and Parking each implement Module."""
from __future__ import annotations

from typing import Protocol, Callable, runtime_checkable

from fastapi import APIRouter

from engine.types import Event, TrackUpdate, Zone, Track


class Services(Protocol):
    """Provided by the platform to every module."""
    def emit(self, event: Event) -> None: ...                      # → DB + WS + alerts
    def snapshot(self, update: TrackUpdate, track: Track | None,
                 zone: Zone | None, reason: str) -> int: ...        # saves full frame + crops, returns snapshot id
    def setting(self, key: str, default=None): ...
    def zones(self, camera_id: int) -> list[Zone]: ...
    def now(self) -> float: ...                                     # wall clock, or scaled clock in testing mode


@runtime_checkable
class Module(Protocol):
    name: str                         # "yellow_line" | "parking"
    zone_kinds: tuple[str, ...]       # zone kinds this module owns

    def start(self, services: Services) -> None: ...
    def on_update(self, update: TrackUpdate) -> None: ...            # called per processed frame per camera
    def on_tick(self, now: float) -> None: ...                       # called ~1 Hz for timers/billing
    def router(self) -> APIRouter: ...                               # mounted at /api/{name}
    def live_state(self, camera_id: int | None) -> dict: ...         # for WS snapshots / the video wall


ModuleFactory = Callable[[], Module]
