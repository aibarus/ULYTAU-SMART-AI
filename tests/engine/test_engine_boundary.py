"""Boundary ("analysis area") masking and the detection false-positive filters."""
import numpy as np

from engine.detector import merge_duplicates, plausible
from engine.pipeline import CameraPipeline, PipelineOptions, boundary_polys, mask_detections, roi_for
from engine.tracker import CameraTracker
from engine.types import Detection, Frame, VehicleClass, Zone

W, H = 1920, 1080
BND = [(24, 536), (1600, 472), (1872, 1056), (24, 1056)]


def det(b, conf=0.8, cls=VehicleClass.car):
    return Detection(tuple(map(float, b)), cls, conf)


def zone(kind, poly, zid=1):
    return Zone(id=zid, camera_id=1, kind=kind, label="", polygon=poly, params={})


class FakeDetector:
    def __init__(self, dets):
        self.dets = dets

    def detect(self, img, size=None, offset=(0, 0), clip=None):
        return list(self.dets)


def test_mask_drops_anchor_outside_boundary():
    inside = det((500, 700, 700, 850))
    tree = det((800, 100, 900, 250))          # anchor y=250, far above the boundary
    road = det((1700, 300, 1900, 460))
    kept = mask_detections([inside, tree, road], [BND], (W, H))
    assert kept == [inside]


def test_mask_tolerates_clipped_car_at_frame_edge():
    # a car cut by the bottom frame edge: anchor y=1080, boundary ends at 1056
    cut = det((200, 800, 500, 1080))
    assert mask_detections([cut], [BND], (W, H)) == [cut]
    far = det((200, 800, 500, 1080 + 0))
    assert mask_detections([far], [BND], (W, H), tol_frac=0.0) == []


def test_no_boundary_keeps_everything():
    ds = [det((10, 10, 100, 80)), det((800, 100, 900, 250))]
    assert mask_detections(ds, [], (W, H)) == ds
    assert boundary_polys([zone("space", [(0, 0), (10, 0), (10, 10)])]) == []


def test_roi_uses_boundary_box_only():
    spaces = zone("space", [(100, 700), (200, 700), (200, 800), (100, 800)], 1)
    b = zone("boundary", BND, 2)
    roi = roi_for([spaces, b], (W, H))
    assert roi is not None
    x1, y1, x2, y2 = roi
    assert y1 > 250 and y1 < 472          # boundary top minus a small pad, not the whole upper frame
    assert x2 - x1 > 1700
    # without a boundary the old behaviour (padded union of the zones) is unchanged
    assert roi_for([spaces], (W, H)) is not None


def test_pipeline_drops_tree_before_tracking():
    img = np.zeros((H, W, 3), np.uint8)
    car, tree = det((500, 700, 700, 850)), det((800, 100, 900, 250), 0.9)
    pipe = CameraPipeline(1, detector=FakeDetector([car, tree]), options=PipelineOptions(plates=False, attributes=False, hires_size=640))
    zones = [zone("boundary", BND)]
    for i in range(4):
        upd = pipe.process(Frame(camera_id=1, ts=i * 0.25, image=img, seq=i), zones)
    assert len(upd.tracks) == 1 and upd.tracks[0].bbox[1] == 700
    # same detections, no boundary: both become tracks (cameras without a boundary are untouched)
    pipe = CameraPipeline(1, detector=FakeDetector([car, tree]), options=PipelineOptions(plates=False, attributes=False, hires_size=640))
    for i in range(4):
        upd = pipe.process(Frame(camera_id=1, ts=i * 0.25, image=img, seq=i), [])
    assert len(upd.tracks) == 2


def test_plausible_shape_and_size():
    assert plausible(det((500, 700, 700, 850)), (W, H))
    assert not plausible(det((500, 300, 540, 600)), (W, H))      # tall pole/tree trunk
    assert not plausible(det((100, 500, 600, 540)), (W, H))      # flat strip
    assert not plausible(det((500, 500, 520, 510)), (W, H))      # speck


def test_merge_duplicates_car_plus_truck():
    a, b = det((100, 100, 300, 250), 0.8), det((100, 140, 300, 300), 0.6, VehicleClass.truck)
    assert merge_duplicates([a, b]) == [a]
    # two parked neighbours overlapping a little stay two
    n1, n2 = det((100, 100, 300, 250)), det((270, 100, 470, 250))
    assert len(merge_duplicates([n1, n2])) == 2


def test_tracker_weak_box_cannot_spawn_but_continues():
    tr = CameraTracker(1)
    weak = det((500, 700, 700, 850), 0.37)
    for i in range(6):
        a, _ = tr.update(Frame(1, i * 0.25, np.zeros((4, 4, 3), np.uint8), i), [weak])
    assert a == []                                    # never spawns at 0.37
    for i in range(6, 9):
        a, _ = tr.update(Frame(1, i * 0.25, np.zeros((4, 4, 3), np.uint8), i), [det((500, 700, 700, 850), 0.8)])
    assert len(a) == 1
    tid = a[0].track_id
    for i in range(9, 14):                            # dips to 0.37: still the same track
        a, _ = tr.update(Frame(1, i * 0.25, np.zeros((4, 4, 3), np.uint8), i), [weak])
    assert [t.track_id for t in a] == [tid]


def test_tracker_truck_needs_higher_conf_to_spawn():
    tr = CameraTracker(1)
    for i in range(6):
        a, _ = tr.update(Frame(1, i * 0.25, np.zeros((4, 4, 3), np.uint8), i), [det((500, 700, 800, 850), 0.45, VehicleClass.truck)])
    assert a == []


class FractionDetector:
    """Returns one car at fixed fractions of whatever image it gets, like a real detector would."""

    def __init__(self):
        self.sizes = []

    def detect(self, img, size=None, offset=(0, 0), clip=None):
        h, w = img.shape[:2]
        self.sizes.append((size, w))
        return [det((offset[0] + 0.25 * w, offset[1] + 0.5 * h, offset[0] + 0.5 * w, offset[1] + 0.75 * h))]


def test_hires_camera_detects_at_832_and_maps_boxes_back():
    img = np.full((H, W, 3), 90, np.uint8)
    fd = FractionDetector()
    pipe = CameraPipeline(1, detector=fd, options=PipelineOptions(plates=False, attributes=False, scene_guard=False))
    for i in range(4):
        upd = pipe.process(Frame(camera_id=1, ts=i * 0.25, image=img, seq=i), [])
    assert fd.sizes[-1] == (832, 832)                      # shrunk to the detection size before the boost
    x1, y1, x2, y2 = upd.tracks[0].bbox
    assert abs(x1 - 0.25 * W) < 3 and abs(y1 - 0.5 * H) < 3 and abs(x2 - 0.5 * W) < 3 and abs(y2 - 0.75 * H) < 3


def test_small_camera_keeps_640():
    img = np.full((720, 1280, 3), 90, np.uint8)
    fd = FractionDetector()
    pipe = CameraPipeline(1, detector=fd, options=PipelineOptions(plates=False, attributes=False, scene_guard=False))
    pipe.process(Frame(camera_id=1, ts=0.0, image=img, seq=0), [])
    assert fd.sizes[-1] == (640, 1280)

