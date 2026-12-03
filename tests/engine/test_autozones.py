"""engine.autozones: precision-first proposals (no spaces in lanes, no fragments, seams fused)."""
from __future__ import annotations

import numpy as np

from engine import autozones as az
from engine.autozones import Box

W, H = 1280, 720


def _frame():
    """A still picture with structure (a gradient), so frame sanity sees a real image."""
    g = np.tile(np.linspace(40, 210, W, dtype=np.float32), (H, 1))
    g += np.linspace(0, 30, H, dtype=np.float32)[:, None]
    return np.repeat(g[:, :, None], 3, axis=2).astype(np.uint8)


def _spaces(dets, frames=3):
    res = az.propose([_frame()] * frames, [dets] * frames)
    return res, [z for z in res.zones if z.kind == "space"]


def test_one_space_per_parked_car_and_labels_in_reading_order():
    cars = [Box(100 + 130 * i, 300, 220 + 130 * i, 380, 0.9) for i in range(4)]
    res, sp = _spaces(cars)
    assert res.reason is None and len(sp) == 4
    assert [z["label"] for z in res.to_dict()["zones"] if z["kind"] == "space"] == ["P-01", "P-02", "P-03", "P-04"]
    # every space sits on the lower part of its car, inside the car's columns
    for z, c in zip(sp, cars):
        xs = [p[0] * W for p in z.polygon]
        ys = [p[1] * H for p in z.polygon]
        assert c.x1 <= min(xs) and max(xs) <= c.x2
        assert min(ys) >= c.y1 + 0.4 * c.h - 1


def test_empty_slot_only_between_two_cars_of_one_row():
    # pitch 130: cars at 0,1,2 then a one-car gap, then a car at 4
    cars = [Box(100 + 130 * i, 300, 220 + 130 * i, 380, 0.9) for i in (0, 1, 2, 4)]
    res, sp = _spaces(cars)
    assert res.stats["from_gaps"] == 1 and len(sp) == 5


def test_no_spaces_across_a_lane_or_between_rows():
    # two rows far apart vertically, and a lone car far to the right: nothing is invented between them
    row1 = [Box(100 + 130 * i, 200, 220 + 130 * i, 280, 0.9) for i in range(3)]
    row2 = [Box(100 + 130 * i, 560, 230 + 130 * i, 650, 0.9) for i in range(3)]
    lone = Box(1100, 380, 1220, 460, 0.9)
    res, sp = _spaces(row1 + row2 + [lone])
    assert len(sp) == 7 and res.stats["from_gaps"] == 0


def test_fragment_and_seam_halves_are_fused_away():
    car = Box(400, 300, 600, 400, 0.9)
    half = Box(400, 300, 500, 400, 0.6, cut=True)          # tile seam piece of the same car
    wheel = Box(420, 370, 450, 398, 0.5)                    # a piece inside the car
    assert az.fuse([car, half, wheel]) == [car]


def test_tiny_box_among_cars_is_dropped():
    cars = [Box(100 + 130 * i, 300, 220 + 130 * i, 380, 0.9) for i in range(4)]
    junk = Box(700, 330, 730, 352, 0.8)                     # manhole-sized thing at the same depth
    p = az.AutoParams(min_box_w=0.0, min_box_h=0.0)
    kept = az.stationary_boxes([cars + [junk]], W, H, p)
    assert junk not in kept and len(kept) == 4


def test_detect_frame_maps_tiles_back_to_frame_pixels():
    calls = []

    def detect(img, size=None, offset=(0.0, 0.0), clip=None, conf=None):
        calls.append((img.shape[1], size))
        h, w = img.shape[:2]
        # a car at fixed full-frame pixels; tiles report it only when it is inside them
        FW, FH = clip or (w, h)
        box = (0.3 * FW, 0.3 * FH, 0.4 * FW, 0.4 * FH)
        ox, oy = offset
        if box[0] >= ox and box[2] <= ox + w and box[1] >= oy and box[3] <= oy + h:
            return [(*box, 0.9, "car")]
        return []
    out = az.detect_frame(detect, np.zeros((360, 640, 3), np.uint8))
    assert len(calls) == 5                                  # whole frame + 2x2 tiles
    assert len(out) == 1
    b = out[0]
    assert abs(b.x1 - 192) < 2 and abs(b.y1 - 108) < 2 and abs(b.x2 - 256) < 2 and abs(b.y2 - 144) < 2


def test_field_never_leaves_the_sample_range():
    samples = [(100, 100, -0.3, 1), (200, 150, -0.2, 1), (150, 300, -0.25, 1), (900, 600, -0.15, 1)]
    f = az.fit_field(samples, W, H, -1.0, 1.0)
    for x, y in ((0, 0), (1280, 720), (1280, 0), (0, 720), (600, 400)):
        assert -0.3 <= f(x, y) <= -0.15
    assert az.fit_field([], W, H, -1, 1, default=0.0)(10, 10) == 0.0


def test_space_quad_follows_slope_and_slant():
    s = az._Space(100, 200, 300, 260, 0.9, "car")
    q = az.space_quad(s, k=-0.1, sl=-0.2)             # near edge rises to the right, sides lean back-left
    (tlx, tly), (trx, try_), (brx, bry), (blx, bly) = q
    assert bly == 260 and abs(bry - (260 - 20)) < 1e-6  # lowest point at the left end
    assert abs(tlx - (100 - 0.2 * 60)) < 1e-6 and abs(tly - 200) < 1e-6
    assert abs((trx - tlx) - (brx - blx)) < 1e-6       # a parallelogram


def test_divide_row_lands_parked_cars_inside_stalls():
    # a straight row 600 px long with cars every 100 px (stall centres at 50, 150, …): 6 stalls
    quad = [[100, 300], [700, 300], [700, 420], [100, 420]]
    cars = [Box(100 + 100 * i + 15, 330, 100 + 100 * i + 85, 420, 0.9) for i in (0, 1, 3, 4)]
    res = az.divide_row(_frame(), quad, cars)
    assert res["count"] == 6
    xs = sorted(sp[0][0] for sp in res["spaces"])
    assert all(abs(x - (100 + 100 * i)) < 1 for i, x in enumerate(xs))


def test_dividers_snap_to_painted_lines_not_even_positions():
    # a dark row 600 px long with bright painted separators at uneven places: 130, 240, 370, 470
    img = np.full((500, 800, 3), 70, np.uint8)
    for x in (100, 230, 340, 470, 570, 700):
        img[300:420, x - 2:x + 3] = 230
    quad = [[100, 300], [700, 300], [700, 420], [100, 420]]
    res = az.divide_row(img, quad, [], count=5)
    lefts = sorted(round(sp[0][0]) for sp in res["spaces"])
    assert res["count"] == 5
    for got, want in zip(lefts[1:], (230, 340, 470, 570)):
        assert abs(got - want) <= 4, lefts


def test_divider_avoids_cutting_a_car():
    img = np.full((500, 800, 3), 70, np.uint8)                       # no markings at all
    quad = [[100, 300], [500, 300], [500, 420], [100, 420]]
    car = Box(250, 340, 350, 420, 0.9)                               # sits across the even divider at 300
    res = az.divide_row(img, quad, [car], count=2)
    cut = sorted(round(sp[0][0]) for sp in res["spaces"])[1]
    assert not (275 < cut < 325)
