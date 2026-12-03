"""Shared data contracts. Every worker codes against these; change only via the orchestrator."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Literal

import numpy as np

Point = tuple[float, float]          # pixel coords in the camera's native frame
Polygon = list[Point]


class VehicleClass(str, Enum):
    car = "car"
    truck = "truck"
    bus = "bus"
    motorcycle = "motorcycle"


class BodyType(str, Enum):
    sedan = "sedan"
    hatchback = "hatchback"
    suv = "suv"
    crossover = "crossover"
    minivan = "minivan"
    pickup = "pickup"
    van = "van"
    unknown = "unknown"


class Colour(str, Enum):
    white = "white"; black = "black"; grey = "grey"; silver = "silver"; red = "red"
    blue = "blue"; green = "green"; yellow = "yellow"; brown = "brown"; beige = "beige"
    orange = "orange"; unknown = "unknown"


NA_PLATE = "NA"


@dataclass(slots=True)
class Frame:
    camera_id: int
    ts: float                    # unix seconds (wall clock, or video time + offset in testing mode)
    image: np.ndarray            # BGR
    seq: int


@dataclass(slots=True)
class Detection:
    bbox: tuple[float, float, float, float]   # x1, y1, x2, y2
    cls: VehicleClass
    conf: float


@dataclass(slots=True)
class PlateRead:
    text: str                    # normalised KZ text, or NA_PLATE
    conf: float
    valid_kz: bool
    crop: np.ndarray | None = None


@dataclass(slots=True)
class VehicleAttrs:
    cls: VehicleClass
    body: BodyType = BodyType.unknown
    colour: Colour = Colour.unknown


@dataclass(slots=True)
class Track:
    camera_id: int
    track_id: int                # unique per camera
    bbox: tuple[float, float, float, float]
    cls: VehicleClass
    conf: float
    first_ts: float
    last_ts: float
    speed_px_s: float            # smoothed centroid speed
    stationary_since: float | None   # ts when it became stationary, None if moving
    plate: PlateRead | None = None
    attrs: VehicleAttrs | None = None
    global_id: str | None = None     # unused (cross-camera linking was plate-based and is gone); always None

    @property
    def anchor(self) -> Point:
        """Bottom-centre of the box: the ground contact point used for zone tests."""
        x1, _, x2, y2 = self.bbox
        return ((x1 + x2) / 2, y2)


ZoneKind = Literal["yellow_1_4", "yellow_1_10", "yellow_1_17", "space", "gate", "boundary"]


@dataclass(slots=True)
class Zone:
    id: int
    camera_id: int
    kind: ZoneKind
    label: str
    polygon: Polygon             # for a gate this has exactly 2 points (a line)
    params: dict = field(default_factory=dict)
    # yellow zones: {"grace_s": int}; spaces: {"tag": "regular|disabled|reserved|ev"};
    # gate: {"direction": "in|out|both", "in_side": "left|right"}


@dataclass(slots=True)
class TrackUpdate:
    """What the engine hands to modules once per processed frame per camera."""
    frame: Frame
    tracks: list[Track]
    ended: list[Track]           # tracks that disappeared this frame


EventType = Literal[
    "zone_enter", "zone_exit", "stationary", "violation_candidate",
    "space_occupied", "space_freed", "gate_cross", "session_open", "session_close",
    "camera_online", "camera_offline",
]


@dataclass(slots=True)
class Event:
    type: EventType
    camera_id: int
    ts: float
    module: Literal["core", "yellow_line", "parking"]
    zone_id: int | None = None
    track_id: int | None = None
    plate: str = NA_PLATE
    attrs: VehicleAttrs | None = None
    data: dict = field(default_factory=dict)
    snapshot_ids: list[int] = field(default_factory=list)
