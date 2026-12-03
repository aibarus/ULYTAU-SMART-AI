"""End-to-end check through the platform adapter: api.engine_adapter.RealEngine + a file camera.

    /home/aibar/hackathon-cctv/.venv/bin/python tools/e2e_adapter.py [--video tools/samples/parking_lot_cctv.mp4]
        [--seconds 40] [--zones] [--out /tmp/e2e]

Counts TrackUpdates, tracks and descriptions per camera, prints health and worker stats,
and saves one overlay frame + one snapshot set to --out.
"""
from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402

from api.engine_adapter import CameraSpec, RealEngine  # noqa: E402
from engine.types import Zone  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default="tools/samples/parking_lot_cctv.mp4")
    ap.add_argument("--seconds", type=float, default=40)
    ap.add_argument("--zones", action="store_true", help="add a zone over the lower half (exercises the ROI)")
    ap.add_argument("--out", default="/tmp/e2e_adapter")
    ap.add_argument("--infer-size", type=int, default=640)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    counts = Counter()
    descs = Counter()
    health_log = []
    last = {}

    def on_update(upd):
        counts["updates"] += 1
        counts["tracks"] += len(upd.tracks)
        counts["ended"] += len(upd.ended)
        last["upd"] = upd
        for t in upd.tracks:
            if t.attrs is not None:
                descs[f"{t.cls.value}/{t.attrs.body.value}/{t.attrs.colour.value}"] += 1
            if t.stationary_since is not None:
                counts["stationary_obs"] += 1

    eng = RealEngine()
    eng.subscribe(on_update=on_update, on_health=lambda cid, h: health_log.append((cid, h["state"])))
    eng.start()
    eng.upsert_camera(CameraSpec(id=1, name="file", source_type="file", url=a.video, fps_cap=8,
                                 infer_size=a.infer_size))
    if a.zones:
        while eng.latest_frame(1) is None:
            time.sleep(0.1)
        h, w = eng.latest_frame(1).shape[:2]
        eng.set_zones(1, [Zone(1, 1, "yellow_1_10", "A", [(0, h * 0.45), (w, h * 0.45), (w, h), (0, h)])])
    t0 = time.time()
    while time.time() - t0 < a.seconds:
        time.sleep(1)
    upd = last.get("upd")
    print("updates", counts["updates"], f"({counts['updates'] / a.seconds:.2f}/s)", "tracks/update",
          round(counts["tracks"] / max(1, counts["updates"]), 1), "ended", counts["ended"],
          "stationary obs", counts["stationary_obs"])
    print("health", eng.health(1))
    print("health transitions", health_log)
    print("stats", {k: v for k, v in eng.stats().items() if k in ("workers", "cpu_pct", "mem_mb", "detector", "cameras")})
    print("descriptions", descs.most_common(8))
    if upd is not None:
        img = eng.draw_overlay(upd.frame.image, [], upd.tracks, upd.frame.ts, None)
        cv2.imwrite(str(out / "overlay.jpg"), img)
        tr = max(upd.tracks, key=lambda t: (t.bbox[2] - t.bbox[0]) * (t.bbox[3] - t.bbox[1]), default=None)
        print("snapshot", eng.save_snapshot(upd, tr, None, [], out, "e2e"))
    eng.stop()


if __name__ == "__main__":
    main()
