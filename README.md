# ULYTAU-SMART-AI

Smart-city CCTV platform with two modules: **Smart Parking** (space occupancy, sessions, tariff,
revenue) and **Yellow Line Guard** (stopping/parking on yellow markings 1.4, 1.10, 1.17). A FastAPI
backend serves a Vue console. Cars are detected with YOLO11n (OpenVINO, CPU only, ONNX Runtime as
fallback), tracked with ByteTrack (Roboflow `trackers`), and licence plates are read with
fast-alpr. Body type comes from a zero-shot CLIP model, colour from the pixels. Everything runs
offline on an ordinary PC, Windows or Linux, with no GPU and no cloud.

## Quick start

### Ready-made bundle (nothing to install)

1. Download `cctv-windows-x64.zip` or `cctv-linux-x64.tar.gz` from the GitHub **Releases** page
   (or from the artifacts of a **bundles** run in the **Actions** tab).
2. Unpack it anywhere.
3. Windows: double-click `start.bat`. Linux: `./start.sh`.

The bundle includes a portable Python 3.12, all the libraries, the models and the built console.
Nothing is downloaded at start.

### From source

```bash
./start.sh          # Linux / macOS
start.bat           # Windows (double-click)
```

The first start downloads a portable Python 3.12 into `.runtime/` and installs the libraries from
`pyproject.toml` into it. This needs internet once and takes a few minutes. Later starts skip the
install unless `pyproject.toml` changed. Nothing is installed system-wide. You can also run
`python run.py` with your own Python 3.12; it then creates a `.venv`.

The built console (`console/dist`) and the detector/CLIP models are in the repo. The plate models
are downloaded on first use into `models/alpr` (or ahead of time with `python tools/fetch_models.py`).
Without internet, plate reading stays off and everything else works.

### Opening the console

The app serves on **http://127.0.0.1:8000/** and opens it in the browser, or in a native window if
`pywebview` is installed. Arguments are passed through to `app.py`:

```bash
./start.sh --port 8080           # another port
./start.sh --host 0.0.0.0        # serve the LAN
./start.sh --headless            # serve only, open no window
./start.sh --data /path/to/data  # data directory (default ./data, or $DATA_DIR)
```

On the first start the console opens **Set up the console**: create the administrator account
(password of at least 8 characters), choose the default language and the modules (Yellow Line,
Parking). On the computer that runs the server you are signed in automatically as the first admin
(setting `auth.local_auto_login`). Other computers on the LAN sign in with a password.

## Features

**Cameras** (Camera Management, then Add a camera). Source types: RTSP, HTTP MJPEG, snapshot URL,
USB camera, and video file (a path on the server, or Browse to upload a clip). For RTSP, pick the
brand and enter IP, port and channel, or use **Find cameras on the network** (ONVIF discovery).
**Test connection** grabs one frame. Then set the name, group, fps (5 to 8 is enough) and modules,
and press **Add camera and draw zones**.

**Live view and wall.** Live Cameras shows every feed with detection overlays (spaces, parked and
billable cars, yellow zones), with a grid size and group filter and fullscreen per camera. The
camera page shows one feed in detail.

**Zone editor** (camera, then Geometry). Draw polygons and lines on the live picture and press
Save. Zone kinds:
- *Parking space*: one stall. A car whose box overlaps it enough and stands still occupies it.
- *Analysis area* (boundary): limits where cars are analysed.
- *Gate line*: two points, with direction in/out/both and the side facing into the lot. Entry and
  exit crossings correct session times.
- *No stopping (1.4)*, *No parking (1.10)*, *Stop / taxi stand (1.17)*: yellow-line zones.

**Auto parking spaces.** In the zone editor press **Auto**. A few frames are analysed and one space
is proposed per parked car, plus empty slots of 1 to 2 car widths between cars in a clear row, along
with an analysis boundary. Check them on the picture, then press **Keep** (edit them, then Save) or
**Discard**. If spaces already exist you are asked whether to replace them or add next to them.
If nothing can be proposed (no signal, too dark, camera moving, no parked cars) the reason is shown.

**Divide into spaces.** Draw one 4-corner parking space around a whole row, from the first stall
to the last. Select it and press **Divide into spaces**. The row is split using the markings and
the cars, or the car size. Fix the count with **-** / **+** (Fewer / More spaces), then Save.

**Parking** (Lot map, Sessions, Tariff, Revenue). A session opens when a car stops in a space and
closes when the space is free. Each session has the plate, vehicle description, entry/exit photos
and amount in tenge. Sessions can get a category (subscriber, resident, disabled, staff), and a
PDF receipt can be downloaded per session (sessions also export to CSV). Tariff settings: grace period (default 15 min free), day
and night rates per hour, night hours, billing per minute or per started hour, daily cap, category
multipliers. Revenue shows the totals.

**Yellow-line violations** (Review queue). A timer runs per car while it stands in a yellow zone.
Default limits: 1.4: 60 s, 1.10: 300 s, 1.17: 30 s. Congestion pauses the timers, and emergency and
municipal vehicles are exempt (also taxis and route buses on 1.17). At the limit a violation with
photos is created. The operator confirms or rejects it and can download the evidence PDF (the list exports to CSV). The fine
is shown for reference only: 5 MRP, or 10 MRP for a repeat within a year. The MRP value is set in
Settings.

**Licence plates.** Plates are read by fast-alpr (YOLOv9-t plate detector plus CCT OCR, both
ONNX) when a car is close enough. They are attached to sessions and violations, and the overview
has a plate search with CSV export.

**Telegram bot** (Telegram bot page, admin). Create a bot with @BotFather, paste its token, set a
subscription password (at least 4 characters) and save. Choose what to send: parking fees, fines,
camera offline. Users open the bot, send `/start`, then the password. `/stop` unsubscribes them.
**Send test message** checks delivery. The page shows the bot status and subscribers.

**Alerts.** Additional alert channels (Telegram, webhook, MQTT) and rules, each with a test button.

**Video testing.** Runs a recorded video through the same rules as the live cameras and returns a
marked-up video.

**Event history.** Photo history of events filtered by camera, time, zone, module, colour or body
type, with a timeline.

**Users and roles** (admin). Administrator: everything. Operator: reviews violations, sets
categories, edits zones. Viewer: read-only. API keys are managed on the same page.

**Settings.** Account and password, default language, modules, engine (workers, CPU budget),
congestion, MRP value, storage retention and pruning old data.

**System health.** CPU, memory, uptime, inference workers and timings, recent log.

## Building bundles

Each OS needs its own bundle because the libraries contain native code:

```bash
python tools/build_bundle.py               # -> bundles/cctv-<platform>.zip (Windows) / .tar.gz (Linux)
python tools/build_bundle.py --no-archive  # folder only: bundles/cctv-<platform>/
```

It downloads a portable Python 3.12, installs the libraries, copies the code, models and
`console/dist`, fetches the plate models and runs an import smoke test. It needs internet while
building, not afterwards.

The **bundles** GitHub Actions workflow builds Windows and Linux bundles. Start it from the Actions
tab (**Run workflow**) to get them as artifacts. Publishing a release also attaches them to the
release.

To rebuild the console: `cd console && npm install && npm run build`.

## Tests

```bash
python -m pip install pytest pytest-asyncio httpx   # dev extras, once
python -m pytest tests -q
```

## Third-party models and licences

| Component | Used for | Licence |
|---|---|---|
| YOLO11n (Ultralytics), exported to ONNX / OpenVINO | vehicle detection | AGPL-3.0 |
| fast-alpr 0.4 | plate recognition pipeline | MIT |
| open-image-models 0.6 (`yolo-v9-t-384-license-plate-end2end`) | plate detection | MIT (package) |
| fast-plate-ocr 1.1 (`cct-xs-v2-global-model`) | plate OCR | MIT (package) |
| CLIP ViT-B/32 (OpenAI), image encoder as int8 ONNX | zero-shot body type | MIT |
| trackers (Roboflow) | ByteTrack tracking | Apache-2.0 |
| OpenVINO, ONNX Runtime | CPU inference | Apache-2.0 / MIT |

The plate model weights are downloaded from the libraries' own GitHub releases. Check the upstream
repositories for the terms of the weights. YOLO11n is AGPL-3.0, so distributing this software with
it carries the AGPL obligations unless you have an Ultralytics enterprise licence.
