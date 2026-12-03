"""One-click start on any computer (Windows, Linux, macOS): double-click start.bat / run ./start.sh,
or `python run.py` with your own Python 3.12.

start.bat / start.sh download a portable Python 3.12 into .runtime/ (private to this folder) and run
this file with it. The libraries are then installed straight into that portable Python, with no
.venv. If you run this file with your own Python instead, a .venv is made so your system Python stays
clean. The first start needs internet once (a few minutes); later starts skip installing unless
pyproject.toml changed. All arguments are passed to app.py, e.g. `run.py --headless --port 8080`.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / ".runtime"
VENV = ROOT / ".venv"
WIN = os.name == "nt"


def _portable() -> bool:
    """True when this interpreter is the portable Python that start.sh / start.bat put in .runtime/."""
    try:
        return Path(sys.prefix).resolve().is_relative_to(RUNTIME.resolve())
    except OSError:
        return False


def _venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if WIN else "bin/python")


def _works(py: Path) -> bool:
    try:
        return subprocess.call([str(py), "-c", "import sys"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL) == 0
    except OSError:
        return False


def _make_venv() -> Path:
    py = _venv_python()
    if py.exists() and _works(py):
        return py
    if VENV.exists():
        print("The old .venv is broken; making a new one ...")
        shutil.rmtree(VENV, ignore_errors=True)
    else:
        print("First start: making .venv ...")
    # symlinks on Linux/macOS: a copied interpreter can't find libpython next to it
    venv.create(VENV, with_pip=True, symlinks=not WIN, clear=True)
    if not _works(py):
        raise SystemExit(f"Could not make a working .venv at {VENV}. Delete that folder and try again.")
    return py


def _install(py: Path, stamp: Path) -> None:
    deps = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    if stamp.exists() and stamp.read_text(encoding="utf-8") == deps:
        return
    print("Installing libraries (first start or pyproject.toml changed; a few minutes) ...")
    pip = [str(py), "-m", "pip", "--disable-pip-version-check"]
    # pip unpacks wheels into the temp folder; some systems give /tmp only a few GB, so use our own
    tmp = stamp.parent / "pip-tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "TMPDIR": str(tmp), "TEMP": str(tmp), "TMP": str(tmp)}
    try:
        if subprocess.call([*pip, "--version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) != 0:
            subprocess.check_call([str(py), "-m", "ensurepip", "--upgrade"], env=env)
        reqs = tomllib.loads(deps)["project"]["dependencies"]
        if subprocess.call([*pip, "install", "--upgrade", "--prefer-binary", *reqs], env=env) != 0:
            raise SystemExit("Installing the libraries failed (see above). Check the internet connection and run again.")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    stamp.write_text(deps, encoding="utf-8")


def main() -> int:
    if sys.version_info[:2] != (3, 12):
        print(f"Python 3.12 is needed (this is {sys.version.split()[0]}). Use start.bat / start.sh, which "
              "download it, or install 3.12 from python.org (Windows: py -3.12 run.py).")
        return 1
    if _portable():
        py, stamp = Path(sys.executable), RUNTIME / ".installed"
    else:
        py = _make_venv()
        stamp = VENV / ".installed"
    _install(py, stamp)
    try:
        return subprocess.call([str(py), str(ROOT / "app.py"), *sys.argv[1:]], cwd=ROOT)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
