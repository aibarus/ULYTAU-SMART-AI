"""Desktop launcher: serves the platform on localhost and opens it in a window.

    python app.py [--headless] [--port 8000] [--host 127.0.0.1] [--data DIR]

With pywebview installed (pip install '.[desktop]') the console opens in a native window;
otherwise the default browser is used. --headless only serves. If the vision engine cannot start
(e.g. models missing) the console still opens and shows every camera with the reason.
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _wait_port(host: str, port: int, timeout: float = 240.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="CCTV platform: Yellow Line + Parking")
    ap.add_argument("--headless", action="store_true", help="serve only, open no window")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to serve the LAN")
    ap.add_argument("--data", default=os.environ.get("DATA_DIR", str(ROOT / "data")), help="data directory")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sys.path.insert(0, str(ROOT))

    import uvicorn

    from api.main import create_app

    app = create_app(args.data)
    config = uvicorn.Config(app, host=args.host, port=args.port, log_level="info", ws="auto")
    server = uvicorn.Server(config)
    browse_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    url = f"http://{browse_host}:{args.port}/"

    if args.headless:
        server.run()
        return 0

    th = threading.Thread(target=server.run, name="uvicorn", daemon=True)
    th.start()
    if not _wait_port(browse_host, args.port):
        logging.error("server did not start on %s", url)
        return 1
    try:
        import webview  # pywebview, optional
    except ImportError:
        webview = None
    if webview is not None:
        webview.create_window("CCTV · Yellow Line / Parking", url, width=1440, height=900, min_size=(390, 600))
        webview.start()
    else:
        logging.info("pywebview not installed; opening %s in the browser (Ctrl+C to stop)", url)
        webbrowser.open(url)
        try:
            while th.is_alive():
                th.join(0.5)
        except KeyboardInterrupt:
            pass
    server.should_exit = True
    th.join(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
