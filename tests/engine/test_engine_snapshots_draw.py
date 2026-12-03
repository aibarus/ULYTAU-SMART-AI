import os
import time

import numpy as np

from engine import drawing, snapshots
from engine.pipeline import roi_for
from engine.types import Frame, Track, TrackUpdate, VehicleClass, Zone

ZONES = [
    Zone(1, 1, "yellow_1_4", "A", [(10, 10), (200, 10), (200, 60), (10, 60)]),
    Zone(2, 1, "yellow_1_10", "B", [(10, 80), (200, 80), (200, 120), (10, 120)]),
    Zone(3, 1, "yellow_1_17", "C", [(220, 10), (300, 10), (300, 120), (220, 120)]),
    Zone(4, 1, "space", "7", [(10, 150), (90, 150), (90, 230), (10, 230)], {"tag": "disabled"}),
    Zone(5, 1, "gate", "G", [(100, 200), (300, 200)], {"direction": "in", "in_side": "left"}),
]


def _track():
    t = Track(camera_id=1, track_id=3, bbox=(20, 150, 80, 220), cls=VehicleClass.car, conf=0.9,
              first_ts=0, last_ts=10, speed_px_s=0, stationary_since=2.0)
    return t


def test_drawing_all_zone_kinds_and_labels():
    img = np.zeros((240, 320, 3), np.uint8)
    out = drawing.draw_overlay(img, ZONES, [_track()], now=70.0, extra={(1, 3): {"text": "1:08/5:00", "state": "counting"}})
    assert out.shape == img.shape and out.any() and not img.any()
    out2 = drawing.draw_overlay(img, [], [_track()], now=70.0)   # no label: just the thin box
    assert out2.any()


def test_overlay_is_quiet_no_plate_badge_for_unlabelled_cars():
    img = np.zeros((240, 320, 3), np.uint8)
    out = drawing.draw_overlay(img, [], [_track()], now=70.0)
    ys, xs = np.nonzero(out.any(axis=2))
    # nothing outside the box (20,150)-(80,220): no plate badge, no id, no "still" timer
    assert xs.min() >= 18 and xs.max() <= 82 and ys.min() >= 148 and ys.max() <= 222
    labelled = drawing.draw_overlay(img, [], [_track()], now=70.0, extra={(1, 3): {"text": "200 KZT", "state": "due"}})
    ys, _ = np.nonzero(labelled.any(axis=2))
    assert ys.min() < 148                                             # the chip sits above the box


def test_zone_states_ride_in_extra_and_labels_avoid_each_other():
    from engine import draw
    img = np.zeros((240, 320, 3), np.uint8)
    space = ZONES[3]
    taken = drawing.draw_overlay(img, [space], [], now=0, extra={"__zones__": {space.id: "taken"}})
    free = drawing.draw_overlay(img, [space], [], now=0)
    assert not np.array_equal(taken, free)
    placed = []
    a = draw.text(img.copy(), "P-01", (10, 20), placed=placed)
    b = draw.text(img.copy(), "P-02", (12, 22), placed=placed, force=False)
    c = draw.text(img.copy(), "P-03", (12, 22), placed=placed, tries=[(12, 60)], force=False)
    assert a and b is None and c and c[1] > a[3]


def test_overlay_labels_for_parking_and_yellow():
    from api.overlay_labels import parking_extra, yellow_extra
    st = {"sessions": [
        {"camera_id": 1, "track_id": 5, "space_zone_id": 30, "exit_ts": None, "state": "billable", "amount_kzt": 400, "duration_s": 4000},
        {"camera_id": 1, "track_id": 6, "space_zone_id": 31, "exit_ts": None, "state": "grace", "amount_kzt": 0, "duration_s": 300},
        {"camera_id": 1, "track_id": 7, "space_zone_id": 32, "exit_ts": 99.0, "state": "closed", "amount_kzt": 100, "duration_s": 60},
        {"camera_id": 2, "track_id": 8, "space_zone_id": 40, "exit_ts": None, "state": "grace", "amount_kzt": 0, "duration_s": 1},
    ]}
    ex = parking_extra(st, 1, grace_min=15)
    assert ex[(1, 5)] == {"text": "400 KZT", "state": "due"}
    assert ex[(1, 6)] == {"text": "10:00", "state": "taken"}
    assert (1, 7) not in ex and (1, 8) not in ex and (2, 8) not in ex
    assert ex["__zones__"] == {30: "due", 31: "taken"}
    y = yellow_extra({"timers": [{"track_id": 3, "elapsed_s": 68, "limit_s": 300, "state": "counting"}]}, 1)
    assert y == {(1, 3): {"text": "1:08/5:00", "state": "counting"}}


def test_snapshot_save_and_prune(tmp_path):
    img = np.full((240, 320, 3), 90, np.uint8)
    upd = TrackUpdate(Frame(1, time.time(), img, 1), [_track()], [])
    res = snapshots.save(upd, _track(), ZONES[3], ZONES, tmp_path, "s1")
    assert set(res) == {"frame", "car"} and all(os.path.exists(p) for p in res.values())
    files = snapshots.save_snapshot(img, time.time() - 30 * 86400, 1, "zone_enter", ZONES, _track(), base_dir=tmp_path)
    assert os.path.exists(files.frame_path) and files.rel["frame"].count("/") == 3
    snapshots.save_snapshot(img, time.time(), 1, "zone_exit", ZONES, None, base_dir=tmp_path)
    removed = snapshots.prune(14, base_dir=tmp_path)
    assert removed == 2      # the old frame + car crop
    assert not os.path.exists(files.frame_path)


def test_roi_for():
    assert roi_for([], (640, 480)) is None
    small = [Zone(1, 1, "space", "1", [(300, 300), (340, 300), (340, 340), (300, 340)])]
    x1, y1, x2, y2 = roi_for(small, (640, 480), pad_frac=0.05)
    assert x1 < 300 and x2 > 340 and y1 < 300 and y2 > 340
    big = [Zone(1, 1, "space", "1", [(0, 0), (640, 0), (640, 480), (0, 480)])]
    assert roi_for(big, (640, 480)) is None
