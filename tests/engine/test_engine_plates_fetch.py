"""tools/fetch_models.py with a mocked downloader: nothing is downloaded."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('fetch_models_t', ROOT / 'tools' / 'fetch_models.py')
fm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fm)

FILES = {fm.DETECTOR_MODEL: [fm.DETECTOR_FILE], fm.OCR_MODEL: [fm.OCR_FILE, fm.OCR_CONFIG]}


def fake(calls, size=fm.MIN_ONNX_BYTES + 1):
    def dl(name, directory):
        calls.append(name)
        for f in FILES[name]:
            (Path(directory) / f).write_bytes(b'x' * (size if f.endswith('.onnx') else 10))
    return {'detector': dl, 'ocr': dl}


def test_fetch_is_idempotent(tmp_path):
    calls = []
    assert fm.problems(tmp_path)
    assert fm.ensure_alpr_models(tmp_path, downloaders=fake(calls))
    assert sorted(calls) == sorted(FILES) and fm.problems(tmp_path) == []
    for p in fm.model_paths(tmp_path).values():
        assert p.is_file()
    assert fm.ensure_alpr_models(tmp_path, downloaders=fake(calls))
    assert len(calls) == 2                                  # nothing downloaded the second time
    assert [p.name for p in (tmp_path / 'alpr').iterdir() if p.name.startswith('.')] == []   # no staging left


def test_failed_or_truncated_download_leaves_nothing(tmp_path):
    def boom(name, directory):
        (Path(directory) / 'partial.onnx').write_bytes(b'x')
        raise OSError('offline')
    assert not fm.ensure_alpr_models(tmp_path, downloaders={'detector': boom, 'ocr': boom})
    assert not fm.ensure_alpr_models(tmp_path, downloaders=fake([], size=10))      # stub-size file rejected
    assert fm.problems(tmp_path)
    assert not any(p.is_file() for p in fm.model_paths(tmp_path).values())


def test_check_cli_exit_codes(tmp_path):
    assert fm.main(['--check', '--models-dir', str(tmp_path)]) == 1
    fm.ensure_alpr_models(tmp_path, downloaders=fake([]))
    assert fm.main(['--check', '--models-dir', str(tmp_path)]) == 0
