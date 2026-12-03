"""Localised alert text. `tr(key, default)` comes from api/i18n/{lang}.json."""
from __future__ import annotations

import datetime as dt
from typing import Callable
from zoneinfo import ZoneInfo

Tr = Callable[[str, str], str]


def fmt_ts(ts: float, tz: str = "Asia/Almaty") -> str:
    return dt.datetime.fromtimestamp(ts, ZoneInfo(tz)).strftime("%d.%m.%Y %H:%M:%S")


def fmt_duration(s: float) -> str:
    s = int(max(0, s))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def fmt_kzt(v: float) -> str:
    return f"{int(round(v)):,}".replace(",", " ") + " ₸"


def describe(tr: Tr, cls: str | None, body: str | None, colour: str | None) -> str:
    parts = []
    if cls:
        parts.append(tr(f"enum.cls.{cls}", cls))
    if body and body != "unknown":
        parts.append(tr(f"enum.body.{body}", body))
    if colour and colour != "unknown":
        parts.append(tr(f"enum.colour.{colour}", colour))
    return " · ".join(parts)


def caption(event: dict, tr: Tr, camera_name: str = "", zone_label: str = "", tz: str = "Asia/Almaty") -> str:
    et = event.get("type", "")
    data = event.get("data") or {}
    lines = [tr(f"enum.alert.{et}", tr(f"enum.event.{et}", et))]
    cam = camera_name or f"#{event.get('camera_id')}"
    lines.append(f"{tr('alert.camera', 'Camera')}: {cam}")
    if event.get("ts"):
        lines.append(f"{tr('alert.time', 'Time')}: {fmt_ts(float(event['ts']), tz)}")
    desc = describe(tr, event.get("cls"), event.get("body"), event.get("colour"))
    if desc:
        lines.append(f"{tr('alert.vehicle', 'Vehicle')}: {desc}")
    kind = data.get("zone_kind")
    if zone_label or kind:
        z = tr(f"enum.zone.{kind}", kind) if kind else ""
        lines.append(f"{tr('alert.zone', 'Zone')}: {' · '.join(x for x in (z, zone_label) if x)}")
    if "duration_s" in data:
        lines.append(f"{tr('alert.duration', 'Duration')}: {fmt_duration(float(data['duration_s']))}")
    if "fine_kzt" in data:
        lines.append(f"{tr('alert.fine', 'Fine (reference)')}: {fmt_kzt(float(data['fine_kzt']))}")
    if "amount_kzt" in data:
        lines.append(f"{tr('alert.amount', 'Amount')}: {fmt_kzt(float(data['amount_kzt']))}")
    if "occupancy_pct" in data:
        occ = f"{data.get('occupied', '?')}/{data.get('total', '?')} ({int(float(data['occupancy_pct']))}%)"
        lines.append(f"{tr('alert.occupancy', 'Occupied')}: {occ}")
    if data.get("error"):
        lines.append(str(data["error"]))
    return "\n".join(lines)
