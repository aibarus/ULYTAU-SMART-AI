"""Build a ready-to-run bundle for THIS operating system: portable Python 3.12 with every library
already installed, the models, the built console and the code. Unpack it anywhere and double-click
start.bat (Windows) or run ./start.sh (Linux/macOS): nothing is downloaded or installed at start.

    python tools/build_bundle.py                 # -> bundles/cctv-<platform>.zip / .tar.gz
    python tools/build_bundle.py --no-archive    # leave just the folder bundles/cctv-<platform>/

Run it once on Windows to get the Windows bundle and once on Linux for the Linux one (libraries
contain native code, so each OS needs its own build). Needs internet while building, not after.
"""
from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PBS = "https://github.com/astral-sh/python-build-standalone/releases/download/20241016/cpython-3.12.7+20241016-{}-install_only.tar.gz"
TRIPLES = {
    ("Windows", "AMD64"): "x86_64-pc-windows-msvc",
    ("Linux", "x86_64"): "x86_64-unknown-linux-gnu",
    ("Linux", "aarch64"): "aarch64-unknown-linux-gnu",
    ("Darwin", "arm64"): "aarch64-apple-darwin",
    ("Darwin", "x86_64"): "x86_64-apple-darwin",
}
NAMES = {"x86_64-pc-windows-msvc": "windows-x64", "x86_64-unknown-linux-gnu": "linux-x64",
         "aarch64-unknown-linux-gnu": "linux-arm64", "aarch64-apple-darwin": "macos-arm64",
         "x86_64-apple-darwin": "macos-x64"}
# what the app needs at run time; everything else in the repo (tests, console sources, docs) stays out
INCLUDE = ["api", "engine", "modules", "models", "console/dist", "app.py", "run.py", "pyproject.toml",
           "start.bat", "start.sh", "tools/fetch_models.py"]
SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", "tests", "node_modules")


def _python_in(runtime: Path) -> Path:
    return runtime / "python" / ("python.exe" if sys.platform == "win32" else "bin/python3")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "bundles")
    ap.add_argument("--no-archive", action="store_true")
    args = ap.parse_args(argv)

    triple = TRIPLES.get((platform.system(), platform.machine()))
    if triple is None:
        print(f"Unsupported system: {platform.system()} {platform.machine()}")
        return 1
    name = f"cctv-{NAMES[triple]}"
    dest = args.out / name
    if dest.exists():
        shutil.rmtree(dest)
    runtime = dest / ".runtime"
    runtime.mkdir(parents=True)

    print(f"[1/4] portable Python for {triple}")
    tgz = args.out / f"python-{triple}.tar.gz"
    if not tgz.exists():
        urllib.request.urlretrieve(PBS.format(triple), tgz)
    with tarfile.open(tgz) as tf:
        tf.extractall(runtime, filter="data")
    py = _python_in(runtime)

    print("[2/4] installing libraries into it")
    deps = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    tmp = args.out / "pip-tmp"          # not /tmp: some systems limit /tmp to a few GB
    tmp.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "TMPDIR": str(tmp), "TEMP": str(tmp), "TMP": str(tmp)}
    subprocess.check_call([str(py), "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir",
                           "--no-warn-script-location", "--prefer-binary", *tomllib.loads(deps)["project"]["dependencies"]], env=env)
    shutil.rmtree(tmp, ignore_errors=True)
    (runtime / ".installed").write_text(deps, encoding="utf-8")   # run.py: already installed, skip

    print("[3/4] code, models, console")
    for rel in INCLUDE:
        src = ROOT / rel
        if not src.exists():
            print(f"  missing {rel}: build the console (npm run build) / fetch models first")
            return 1
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dest / rel, ignore=SKIP)
        else:
            shutil.copy2(src, dest / rel)
    # plate models must be inside, so the bundle never downloads anything at start
    if subprocess.call([str(py), str(dest / "tools/fetch_models.py"), "--check"], cwd=dest) != 0:
        subprocess.check_call([str(py), str(dest / "tools/fetch_models.py")], cwd=dest)
    for p in runtime.rglob("__pycache__"):
        shutil.rmtree(p, ignore_errors=True)

    print("[4/4] smoke test")
    subprocess.check_call([str(py), "-c", "import fastapi, uvicorn, cv2, openvino, onnxruntime, fast_alpr, av, "
                           "trackers, sqlmodel; import api.main, engine.workers; print('imports ok')"], cwd=dest)

    if args.no_archive:
        print(f"done: {dest}")
        return 0
    if sys.platform == "win32":
        out = shutil.make_archive(str(args.out / name), "zip", args.out, name)
    else:   # tar keeps the executable bit and symlinks of the portable Python
        out = shutil.make_archive(str(args.out / name), "gztar", args.out, name)
    print(f"done: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
