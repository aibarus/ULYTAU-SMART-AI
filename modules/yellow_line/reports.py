"""Evidence PDF for one violation."""
from __future__ import annotations

from modules.common.i18n import describe_vehicle, tr
from modules.common.pdf import build_pdf
from modules.common.runtime import fmt_dt, fmt_duration, fmt_kzt, snapshot_bytes

from .models import YLViolation


def evidence_pdf(mod, v: YLViolation, lang: str) -> bytes:
    snaps = v.snapshot_ids
    start_id = snaps[0] if snaps else None
    flag_id = snaps[1] if len(snaps) > 1 else start_id
    svc = mod.services
    status = tr(lang, f"enum.vstatus.{v.status}")
    if v.status == "rejected" and v.reject_reason:
        status += f" ({v.reject_reason})"
    mrp = tr(lang, "yl.mrp")
    fine = f"{v.fine_mrp} {mrp} = {fmt_kzt(v.fine_kzt)}"
    if v.repeat:
        fine += f" ({tr(lang, 'yl.repeat')})"
    plate = v.plate if v.plate and v.plate != "NA" else None
    rows = [
        (tr(lang, "yl.description"), describe_vehicle(lang, v.vehicle_cls, v.body, v.colour)),
    ] + ([(tr(lang, "plate"), f"{plate} ({round((v.plate_conf or 0.0) * 100)}%)")] if plate else []) + [
        (tr(lang, "camera"), f"#{v.camera_id}"),
        (tr(lang, "yl.zone"), f"{tr(lang, 'enum.zone.' + v.zone_kind)} · {v.zone_label}"),
        (tr(lang, "yl.meaning"), tr(lang, f"legal.{v.zone_kind}")),
        (tr(lang, "yl.limit"), fmt_duration(v.limit_s)),
        (tr(lang, "yl.started"), fmt_dt(v.started_ts)),
        (tr(lang, "yl.flagged"), fmt_dt(v.flagged_ts)),
        (tr(lang, "yl.ended"), fmt_dt(v.ended_ts)),
        (tr(lang, "duration"), fmt_duration(v.duration_s)),
        (tr(lang, "yl.fine_ref"), fine),
    ] + ([(tr(lang, "category"), tr(lang, "enum.category." + v.category))] if v.category else []) + [
        (tr(lang, "status"), status),
    ]
    note = None if v.status == "confirmed" else tr(lang, "yl.candidate_note")
    return build_pdf(
        title=f"{tr(lang, 'yl.title')} #{v.id}",
        note=note,
        rows=rows,
        photos=[(f"{tr(lang, 'yl.photo_start')} · {fmt_dt(v.started_ts)}", snapshot_bytes(svc, start_id, "frame")),
                (f"{tr(lang, 'yl.photo_flag')} · {fmt_dt(v.flagged_ts)}", snapshot_bytes(svc, flag_id, "frame"))],
        footer=[tr(lang, "tz_note"), tr(lang, "yl.law"), tr(lang, "yl.disclaimer")],
        missing_photo=tr(lang, "no_photo"),
    )
