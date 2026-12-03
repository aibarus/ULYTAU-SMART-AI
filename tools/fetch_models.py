"""Download the licence-plate models (plate detector + plate OCR) into MODELS_DIR/alpr.

    python tools/fetch_models.py            # download what is missing (idempotent)
    python tools/fetch_models.py --check    # only report, exit 1 when something is missing
    python tools/fetch_models.py --force    # download again

The files come from the public GitHub releases of the libraries themselves, through their own
downloaders: open-image-models (detector) and fast-plate-ocr (OCR). Layout:

    alpr/yolo-v9-t-384-license-plate-end2end/yolo-v9-t-384-license-plates-end2end.onnx  (~8 MB)
    alpr/cct-xs-v2-global-model/cct_xs_v2_global.onnx                                     (~2 MB)
    alpr/cct-xs-v2-global-model/cct_xs_v2_global_plate_config.yaml

The engine calls `ensure_alpr_models()` in a background thread on first use, so a fresh install
gets plates without a manual step; offline, plates simply stay off with a logged warning.
Each model is downloaded into a temporary folder next to its final place and moved in only when
complete, so an interrupted download never leaves a broken model behind.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.paths import MODELS_DIR  # noqa: E402

log = logging.getLogger("fetch_models")

DETECTOR_MODEL = "yolo-v9-t-384-license-plate-end2end"
DETECTOR_FILE = "yolo-v9-t-384-license-plates-end2end.onnx"
OCR_MODEL = "cct-xs-v2-global-model"
OCR_FILE = "cct_xs_v2_global.onnx"
OCR_CONFIG = "cct_xs_v2_global_plate_config.yaml"
MIN_ONNX_BYTES = 200_000     # the real files are megabytes; anything smaller is an error page or a stub

# (model name, downloader kind, files the model directory must end up holding)
_SPECS: list[tuple[str, str, tuple[str, ...]]] = [
    (DETECTOR_MODEL, "detector", (DETECTOR_FILE,)),
    (OCR_MODEL, "ocr", (OCR_FILE, OCR_CONFIG)),
]

Downloader = Callable[[str, Path], object]   # (model name, directory) -> anything; must write the files


def alpr_dir(models_dir: Path | None = None) -> Path:
    return Path(models_dir or MODELS_DIR) / "alpr"


def model_paths(models_dir: Path | None = None) -> dict[str, Path]:
    """detector / ocr / config -> where engine/plates.py loads them from."""
    root = alpr_dir(models_dir)
    return {
        "detector": root / DETECTOR_MODEL / DETECTOR_FILE,
        "ocr": root / OCR_MODEL / OCR_FILE,
        "config": root / OCR_MODEL / OCR_CONFIG,
    }


def _file_problem(path: Path) -> str | None:
    if not path.is_file():
        return f"missing: {path}"
    size = path.stat().st_size
    if path.suffix == ".onnx" and size < MIN_ONNX_BYTES:
        return f"too small ({size} bytes, broken download?): {path}"
    if path.suffix == ".yaml" and size == 0:
        return f"empty: {path}"
    return None


def problems(models_dir: Path | None = None) -> list[str]:
    """Empty when every plate model file is present and plausibly complete."""
    return [p for p in (_file_problem(f) for f in model_paths(models_dir).values()) if p]


def _download_detector(name: str, directory: Path) -> object:
    from open_image_models.detection.core.hub import download_model

    return download_model(name, save_directory=directory, force_download=True)


def _download_ocr(name: str, directory: Path) -> object:
    from fast_plate_ocr.inference.hub import download_model

    return download_model(name, save_directory=directory, force_download=True)


_DOWNLOADERS: dict[str, Downloader] = {"detector": _download_detector, "ocr": _download_ocr}


def ensure_alpr_models(models_dir: Path | None = None, force: bool = False,
                       downloaders: dict[str, Downloader] | None = None) -> bool:
    """Download any missing plate model. True when all files are in place afterwards.

    Never raises: a network or disk error is logged and reported as False."""
    root = alpr_dir(models_dir)
    dl = {**_DOWNLOADERS, **(downloaders or {})}
    ok = True
    for name, kind, files in _SPECS:
        final = root / name
        if not force and all(_file_problem(final / f) is None for f in files):
            continue
        log.info("Downloading plate model %s into %s ...", name, final)
        try:
            root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=f".{name}-", dir=root) as tmp:
                staging = Path(tmp)
                dl[kind](name, staging)
                bad = [p for p in (_file_problem(staging / f) for f in files) if p]
                if bad:
                    raise RuntimeError("; ".join(bad))
                final.mkdir(parents=True, exist_ok=True)
                for f in files:
                    os.replace(staging / f, final / f)   # same folder tree: an atomic rename
        except BaseException as exc:   # noqa: BLE001 - Ctrl+C included: report, keep nothing half-done
            ok = False
            log.warning("Could not download plate model %s (%s: %s). Plate reading stays off; "
                        "connect to the internet and restart, or run: python tools/fetch_models.py",
                        name, type(exc).__name__, exc)
            if isinstance(exc, KeyboardInterrupt):
                raise
    if ok and (left := problems(models_dir)):
        log.warning("Plate models still incomplete: %s", "; ".join(left))
        ok = False
    return ok


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--models-dir", type=Path, default=None, help=f"default: {MODELS_DIR}")
    ap.add_argument("--force", action="store_true", help="download even if the files exist")
    ap.add_argument("--check", action="store_true", help="only check, download nothing")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.check:
        left = problems(args.models_dir)
        for p in left:
            print(p)
        print("plate models: OK" if not left else "plate models: incomplete")
        return 1 if left else 0
    ok = ensure_alpr_models(args.models_dir, force=args.force)
    for key, path in model_paths(args.models_dir).items():
        size = f"{path.stat().st_size / 1e6:.2f} MB" if path.is_file() else "missing"
        print(f"  {key:8s} {size:>10s}  {path}")
    print("plate models: OK" if ok else "plate models: FAILED (see the messages above)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
