import numpy as np

from engine.draw import YL_COUNT, YL_DUE, YL_YELLOW, draw_overlay, yellow_colour
from engine.types import Zone


def _zones():
    return [Zone(1, 1, "yellow_1_4", "a", [(20, 20), (300, 20), (300, 80), (20, 80)]),
            Zone(2, 1, "yellow_1_10", "b", [(20, 120), (300, 120), (300, 180), (20, 180)]),
            Zone(3, 1, "yellow_1_17", "c", [(20, 220), (300, 220), (300, 280), (20, 280)])]


def test_state_colours():
    assert yellow_colour(None) == YL_YELLOW
    assert yellow_colour("counting") == YL_COUNT
    assert yellow_colour("violation") == YL_DUE


def test_yellow_zones_drawn_loud_and_patterned():
    img = np.full((360, 640, 3), 128, np.uint8)
    out = draw_overlay(img, _zones())
    # every zone's outline carries full-strength yellow
    for y in (20, 120, 220):
        band = out[y - 6:y + 7, 40:280].reshape(-1, 3)
        assert (np.abs(band.astype(int) - YL_YELLOW).sum(1) < 60).any()
    # solid top edge is continuous; dashed one has gaps
    def coverage(y):
        row = out[y - 1:y + 2, 60:260]
        return (np.abs(row.astype(int) - YL_YELLOW).sum(2) < 90).any(0).mean()
    assert coverage(20) > 0.95
    assert coverage(120) < 0.92


def test_violation_turns_zone_red():
    img = np.full((360, 640, 3), 128, np.uint8)
    out = draw_overlay(img, _zones(), zone_states={1: "violation"})
    band = out[14:27, 40:280].reshape(-1, 3).astype(int)
    assert (np.abs(band - YL_DUE).sum(1) < 60).any()
