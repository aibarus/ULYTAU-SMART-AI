import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from api.dto import track_dto
from engine.plates import (PlateReader, PlateSampler, PlateVoter, better_read, is_kz_plate, kz_normalize,
                           normalize_plate, upscale_plate)
from engine.types import PlateRead, Track, VehicleClass


class Model:
    def predict(self, image):
        return [SimpleNamespace(ocr=SimpleNamespace(text=text, confidence=conf)) for text, conf in [
            ('123 abc 02', [0.96] * 8), ('garbage', 0.2), ('XY', 0.99),
        ]]


def test_local_reader_filters_noise_and_normalizes_without_inventing_characters():
    reader = PlateReader.__new__(PlateReader)
    reader.lock = threading.Lock()
    reader.model = Model()
    result = reader.read(np.zeros((60, 120, 3), dtype=np.uint8))
    assert result.text == '123ABC02'
    assert result.valid_kz
    assert abs(result.conf - 0.96) < 0.001
    assert normalize_plate('ab-123 cd') == 'AB123CD'
    assert reader.read(np.zeros((0, 0, 3), dtype=np.uint8)) is None


def test_live_dto_includes_plate_and_explicit_missing_values():
    track = Track(1, 2, (0, 0, 100, 80), VehicleClass.car, 0.9, 1, 2, 0, None)
    assert track_dto(track, None)['plate'] is None
    track.plate = PlateRead('123ABC02', 0.95742, True)
    dto = track_dto(track, None)
    assert dto['plate'] == '123ABC02'
    assert dto['plate_conf'] == 0.957


@pytest.mark.parametrize('raw, want', [
    ('123ABC02', ('123ABC02', True)),        # 2012+ private
    ('123 AB 02', ('123AB02', True)),        # 2012+ legal entity
    ('A123BCD', ('A123BCD', True)),          # 1993 format
    ('I23ABC02', ('123ABC02', True)),        # I -> 1 in a digit slot
    ('123AB0O2', ('123ABO02', True)),        # 0->O in the letter part, O->0 in the region
    ('1230BC02', ('123OBC02', True)),        # 0 -> O in a letter slot
    ('123ABC99', ('123ABC99', False)),       # region 99 does not exist
    ('O12ABC0I', ('012ABC01', True)),        # O/I fixed only where digits belong (2 fixes)
    ('OI2ABCOI', ('OI2ABCOI', False)),       # more than 2 fixes: not trusted
    ('AB123CD', ('AB123CD', False)),         # foreign format: untouched
])
def test_kz_normalisation(raw, want):
    assert kz_normalize(raw) == want


def test_kz_fix_keeps_letters_in_letter_slots():
    # an O in the letter part must stay O (not become 0), an 0 in the digit part stays 0
    assert kz_normalize('100OOO05') == ('100OOO05', True)
    assert is_kz_plate('123ABC02') and is_kz_plate('123AB20') and not is_kz_plate('I23ABC02')


def test_upscale_small_plates_only():
    small = np.zeros((10, 40, 3), np.uint8)
    up = upscale_plate(small, min_h=40)
    assert up.shape[:2] == (40, 160)
    assert upscale_plate(np.zeros((5, 20, 3), np.uint8), min_h=40, max_scale=4).shape[0] == 20   # capped
    big = np.zeros((50, 150, 3), np.uint8)
    assert upscale_plate(big) is big


def test_better_read_prefers_valid_kz():
    assert better_read(PlateRead('123ABC02', 0.8, True), PlateRead('XYZ123', 0.99, False))
    assert not better_read(PlateRead('XYZ123', 0.99, False), PlateRead('123ABC02', 0.8, True))
    assert better_read(PlateRead('123ABC02', 0.9, True), None)


def test_voter_resists_a_single_bad_read_and_locks():
    v = PlateVoter()
    for _ in range(2):
        v.add(PlateRead('123ABC02', 0.9, True))
    v.add(PlateRead('123ABC03', 0.95, True))
    assert v.best().text == '123ABC02'
    assert not v.locked()
    v.add(PlateRead('123ABC02', 0.9, True))
    v.add(PlateRead('123ABC02', 0.9, True))
    assert v.locked()


class FakeReader:
    ready = True

    def __init__(self, reads=None):
        self.calls = []
        self.reads = reads or {}

    def read(self, crop):
        self.calls.append(crop.shape)
        return self.reads.get(crop.shape[1])


def T(tid, x, w=200, h=120, still=True, cls=VehicleClass.car):
    return Track(1, tid, (x, 100, x + w, 100 + h), cls, 0.9, 0, 0, 0, 0.0 if still else None)


def test_sampler_reads_one_car_every_k_frames_and_rotates():
    reader = FakeReader()
    s = PlateSampler(reader, every_k=3)
    img = np.zeros((480, 1280, 3), np.uint8)
    cars = [T(1, 0), T(2, 300), T(3, 600)]
    picked = [s.process(img, cars) for _ in range(9)]
    reads = [p.track_id for p in picked if p is not None]
    assert len(reader.calls) == 3 and sorted(reads) == [1, 2, 3]       # one per 3 frames, each car once
    assert picked[0] is None and picked[1] is None


def test_sampler_skips_small_boxes_non_vehicles_and_not_ready():
    reader = FakeReader()
    s = PlateSampler(reader, every_k=1)
    img = np.zeros((480, 1280, 3), np.uint8)
    assert s.process(img, [T(1, 0, w=30, h=20), T(2, 300, cls=VehicleClass.motorcycle)]) is None
    reader.ready = False
    assert s.process(img, [T(3, 600)]) is None
    assert reader.calls == []


def test_sampler_stops_after_confident_votes_and_sets_track_plate():
    good = PlateRead('123ABC02', 0.95, True, np.zeros((40, 120, 3), np.uint8))
    img = np.zeros((480, 1280, 3), np.uint8)
    car = T(1, 100)
    reader = FakeReader()
    reader.read = lambda crop: (reader.calls.append(crop.shape), PlateRead(good.text, good.conf, True, good.crop))[1]
    s = PlateSampler(reader, every_k=1)
    for _ in range(10):
        s.process(img, [car])
    assert car.plate.text == '123ABC02' and car.plate.valid_kz
    assert len(reader.calls) == 2           # locked after 2 agreeing confident reads
    s.forget([1])
    assert 1 not in s.voters


def test_sampler_backs_off_a_failing_car():
    reader = FakeReader()     # never finds a plate
    s = PlateSampler(reader, every_k=1, max_failures=2)
    img = np.zeros((480, 1280, 3), np.uint8)
    car = T(1, 100)
    for _ in range(20):
        s.process(img, [car])
    assert 4 <= len(reader.calls) <= 7       # 2 fast tries, then every 4th frame


def test_sampler_prefers_never_tried_cars():
    reader = FakeReader()
    s = PlateSampler(reader, every_k=1)
    img = np.zeros((480, 1280, 3), np.uint8)
    s.process(img, [T(1, 0)])
    s.process(img, [T(1, 0)])
    assert s.process(img, [T(1, 0), T(9, 600, still=False)]).track_id == 9


@pytest.mark.skipif(not (Path(__file__).resolve().parents[2] / 'models' / 'alpr').is_dir(),
                    reason='plate models not downloaded')
def test_real_models_load_on_cpu_without_downloading():
    from engine.paths import MODELS_DIR
    r = PlateReader(models_dir=MODELS_DIR, auto_download=False)
    if not r.ready:
        pytest.skip(r.error)
    assert r.read(np.zeros((120, 200, 3), np.uint8)) is None


def test_missing_models_disable_reader_without_download(tmp_path, monkeypatch):
    r = PlateReader(models_dir=tmp_path, auto_download=False)
    assert not r.ready and r.read(np.zeros((60, 120, 3), np.uint8)) is None
    assert r._download is None
