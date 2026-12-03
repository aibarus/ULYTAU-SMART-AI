"""Generate a synthetic 'traffic' clip: grey road, yellow kerb line, boxes that drive by and one that parks.

    python tools/make_synthetic_clip.py out.mp4 [--seconds 40] [--fps 15]

Only for exercising the plumbing (sources, scheduler, runner, MP4 writer) when no real clip is
available. YOLO will not detect these rectangles as vehicles.
"""
from __future__ import annotations

import argparse

import cv2
import numpy as np


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--seconds", type=float, default=40)
    ap.add_argument("--fps", type=float, default=15)
    a = ap.parse_args()
    W, H = 640, 360
    vw = cv2.VideoWriter(a.out, cv2.VideoWriter_fourcc(*"mp4v"), a.fps, (W, H))
    rng = np.random.default_rng(1)
    cars = []  # [x, y, w, h, vx, colour, park_at]
    n = int(a.seconds * a.fps)
    for i in range(n):
        img = np.full((H, W, 3), (95, 98, 100), np.uint8)
        cv2.rectangle(img, (0, 0), (W, 90), (70, 120, 80), -1)
        cv2.line(img, (0, 300), (W, 300), (0, 210, 255), 4)
        for x in range(0, W, 60):
            cv2.line(img, (x, 200), (x + 30, 200), (230, 230, 230), 3)
        if rng.random() < 0.04 or i == 5:
            park = (i == 5)
            cars.append([-120.0, 230.0 if park else 130.0, 110, 55, 6.0 if not park else 4.0,
                         tuple(int(c) for c in rng.integers(30, 230, 3)), 260.0 if park else None])
        for c in cars:
            if c[6] is not None and c[0] >= c[6]:
                c[4] = 0.0
            c[0] += c[4]
            x, y, w, h = int(c[0]), int(c[1]), c[2], c[3]
            cv2.rectangle(img, (x, y), (x + w, y + h), c[5], -1)
            cv2.rectangle(img, (x + 20, y + 5), (x + w - 20, y + 20), (40, 40, 40), -1)
        cars = [c for c in cars if c[0] < W + 20]
        img = np.clip(img.astype(int) + rng.integers(-4, 5, img.shape), 0, 255).astype(np.uint8)
        vw.write(img)
    vw.release()
    print(f"wrote {a.out} ({n} frames)")


if __name__ == "__main__":
    main()
