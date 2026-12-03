from __future__ import annotations

import json

from sqlmodel import Field, SQLModel


class YLViolation(SQLModel, table=True):
    __tablename__ = "yl_violation"

    id: int | None = Field(default=None, primary_key=True)
    camera_id: int = Field(index=True)
    zone_id: int
    zone_kind: str
    zone_label: str = ""
    track_id: int
    plate: str = Field(default="NA", index=True)   # best read of the offending car, "NA" when none
    plate_conf: float = 0.0
    plate_manual: bool = False          # reserved for an operator correction (not used yet)
    vehicle_cls: str = "car"
    body: str = "unknown"
    colour: str = "unknown"
    started_ts: float
    flagged_ts: float = Field(index=True)
    ended_ts: float | None = None
    duration_s: float = 0.0
    limit_s: float = 0.0
    status: str = Field(default="pending", index=True)
    reject_reason: str | None = None
    decided_ts: float | None = None
    repeat: bool = False
    fine_mrp: int = 5
    fine_kzt: int = 0
    snapshot_ids_json: str = "[]"
    end_snapshot_id: int | None = None
    category: str | None = None             # set by an operator: taxi, route, ...

    @property
    def snapshot_ids(self) -> list[int]:
        return json.loads(self.snapshot_ids_json or "[]")

    def dto(self) -> dict:
        return {
            "id": self.id, "camera_id": self.camera_id, "zone_id": self.zone_id,
            "zone_kind": self.zone_kind, "zone_label": self.zone_label, "track_id": self.track_id,
            "plate": self.plate if self.plate and self.plate != "NA" else None,
            "plate_conf": round(self.plate_conf or 0.0, 3),
            "cls": self.vehicle_cls,
            "body": self.body, "colour": self.colour, "started_ts": self.started_ts,
            "flagged_ts": self.flagged_ts, "ended_ts": self.ended_ts,
            "duration_s": round(self.duration_s, 1), "status": self.status,
            "reject_reason": self.reject_reason, "repeat": self.repeat,
            "fine_mrp": self.fine_mrp, "fine_kzt": self.fine_kzt, "snapshot_ids": self.snapshot_ids,
            "category": self.category,
        }
