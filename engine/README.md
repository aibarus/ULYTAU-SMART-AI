# engine/: multi-camera vision engine

Frozen contracts: `engine/types.py` (do not edit here). Everything below codes against them.

```
camera ──► Source (rtsp/mjpeg/snapshot/usb/file) ──► CameraManager ingest thread (latest frame only)
                                                         │
                         Scheduler (fair RR, fps cap, motion gate, CPU budget)
                                                         │
                 WorkerPool ──► CameraPipeline: ROI crop ─► Detector (YOLO11n) ─► ByteTrack
                                                 ─► attributes (colour, CLIP body) ─► TrackUpdate ─► on_update callback
   (SceneGuard freezes tracks while a PTZ view has moved; sampled local plate OCR follows tracking)
```

Models live in `MODELS_DIR` (default `/home/aibar/hackathon/models`, shared and git-ignored).
Create them once with `tools/export_models.py` (it needs ultralytics/torch/open_clip; the runtime does not).

## Platform entry points (used by `api/engine_adapter.py` RealEngine)

| Call | Notes |
|---|---|
| `CameraManager(on_update=cb(TrackUpdate), on_health=cb(cam_id, health))` | owns ingest threads, scheduler and worker pool |
| `.start()` / `.stop()` | `start()` loads the detector and starts inference; ingest starts on `upsert` |
| `.upsert(spec)` | `CameraSpec` (attrs + `resolved_url()`) or a contract camera dict; restarts ingest only if the source changed; `fps_cap` / `infer_size` apply live |
| `.remove(cam_id)`, `.set_zones(cam_id, zones)` | zones drive the detection ROI and the motion-gate window |
| `.health(cam_id)` | `{"state": online/connecting/offline/disabled, "fps", "latency_ms", "last_frame_ts", "error"}`; `latency_ms` = capture → processed |
| `.latest_frame(cam_id)` → `ndarray` | `.latest(cam_id)` → `Frame`, `.latest_jpeg(cam_id, quality, max_width)` (cached per frame), `.wait_frame(cam_id, after_seq, timeout)` for MJPEG streaming |
| `.stats()` | `{"workers":[{id,busy_pct,infer_ms}], "cpu_pct", "mem_mb", "budget_factor", "cameras":{id:{processed,fps,motion,...}}, "detector":{backend,last_ms}}` |
| `.last_update(cam_id)` | latest `TrackUpdate` (for `stream?overlay=1`) |
| `engine.drawing.draw_overlay(image, zones, tracks, now, extra=None)` | `extra = {(camera_id, track_id): {"text", "state"}}` |
| `engine.snapshots.save(update, track, zone, zones, out_dir, stem)` | → `{"frame", "car"?}` absolute paths |
| `engine.snapshots.prune(older_than_days, base_dir)` | deletes `YYYY/MM/DD` folders older than the cutoff |
| `engine.sources.onvif.discover(timeout=3)` | WS-Discovery, stdlib only → `[{ip, xaddr, manufacturer?, model?, name?}]` |
| `engine.sources.test_source(config)` | → `(ok, w, h, jpeg_bytes | error)` |
| `engine.sources.presets.list_presets()` / `build_url(key, ip, port, username, password, channel)` | Hikvision, Dahua, Uniview, Ezviz (`GET /api/cameras/presets` shape) |
| `engine.testing.runner.run(video_path, out_dir, zones, speedup, t0, on_update, on_progress, overlay_extra, should_stop, max_fps)` | → `{"frames","processed","fps","annotated","first_frame","duration_s","cancelled","error"}` |

Env: `MODELS_DIR`, `DATA_DIR`, `SNAPSHOT_DIR`, `DETECTOR_BACKEND=openvino|onnxruntime`,
`DETECTOR_PRECISION=int8|fp16` (default: INT8 if exported), `ENGINE_WORKERS` (default 1 per 4 cores).

## Modules

- **sources/**: `Source.open() / read() -> Frame | None / close() / health()`. `RtspSource` (PyAV, TCP by
  default, `options.transport="udp"`; OpenCV fallback), `MjpegSource` (frames cut at JPEG SOI/EOI, basic or
  digest auth), `SnapshotSource` (poll every `1/fps_cap` s), `UsbSource` (index or `/dev/videoN`),
  `FileSource` (paced at file fps, `options.loop`, decode-skips frames above the fps cap). `Backoff`:
  exponential 1, 2, 4 … 30 s with jitter. `make_source(config)` builds one from a contract camera dict
  (a bare IP in `url` + `preset` is expanded with the brand template).
- **camera_manager.py**: one daemon thread per camera; reconnect with backoff; stall watchdog (15 s
  without frames ⇒ reconnect); health callbacks fire on state changes (online/connecting/offline/disabled).
- **scheduler.py**: `Scheduler.acquire()/release()`. Earliest-deadline-first over cameras with a new frame
  (= round robin when saturated), per-camera fps cap, `MotionGate` (96 px grey thumbnail diff of the ROI)
  drops idle cameras to `idle_fps` (1) unless a track is moving, and a CPU budget stretches every interval
  when the engine process exceeds `cpu_budget_pct` of the machine. A camera is never processed by two
  workers at once and a frame is never processed twice.
- **workers.py**: `WorkerPool` (threads; OpenVINO/ORT release the GIL) and `Engine` (the glue
  CameraManager uses internally; usable directly too, see `tools/benchmark.py`).
- **pipeline.py**: `CameraPipeline.process(frame, zones) -> TrackUpdate`. ROI = padded union of zone
  boxes (skipped when it covers >75 % of the frame); detections are mapped back to full-frame coords.
- **detector.py**: YOLO11n, COCO car/motorcycle/bus/truck → `VehicleClass`. OpenVINO (dynamic input, one
  compiled model per `infer_size`, INT8 if present), fallback onnxruntime. No ultralytics/torch at runtime.
- **tracker.py**: Roboflow `trackers.ByteTrackTracker` per camera (supervision 0.32 moved ByteTrack there)
  + `MotionState`: speed = displacement over a 1 s window, EMA-smoothed, normalised to a 100 px box
  (`Track.speed_px_s` is "px/s for a 100 px tall box", so one threshold works near and far);
  stationary after 1.5 s below 8, released after 0.8 s above 25 or a drift > 0.6 box heights;
  `stationary_since` = the moment it fell still. Briefly occluded tracks keep being reported at their last
  box (with `last_ts` at the last real sighting), then appear once in `ended`. Lifetimes are in media
  seconds, not frames: `lost_s` (4 s) for a moving car, `parked_lost_s` (30 s) for a stationary one, both
  stretched to 2.5 × the measured processing interval when a camera is processed slowly. A gap over
  `reset_gap_s` (60 s; camera offline/disabled) or a clock going backwards ends every track, so a new car
  never inherits an old id or parking time. A fresh ByteTrack id that lands on one of our lost tracks
  (IoU ≥ 0.3) is adopted into it; a parked track that was not seen last frame only takes a box back at
  IoU ≥ `REACQ_IOU` (0.7) with its parked box (or a mostly-inside, ≥ 45 %-area partial view), so a
  neighbour pulling in beside a hidden parked car cannot inherit its id. If ByteTrack hands a parked car's
  track a box that is not on it (IoU < 0.3 to its last box, or < 0.7 while hidden), that box gets its own
  provisional id (≥ 900000 above the camera's id base, not reported until it has stayed away for 3 frames
  and 1 s) and the parked track stays put as a hidden track. If the box lands back on the parked box in the
  meantime it was a one-frame dip of the same car: it is merged back and leaves no trace. If nothing
  overlaps the parked box for 2 frames after the split, the car has driven off and the parked track ends
  at once. Ended tracks are also dropped inside ByteTrack. Detections ≥ 0.35
  start tracks. In testing mode motion uses video time, so a sped-up clock does not make cars look parked.
  Frame `seq` is monotonic per camera (assigned by CameraManager), so a reconnect never stalls the scheduler.
- **scene.py**: `SceneGuard` compares a blurred 64×36 thumbnail with a slowly following reference;
  correlation < 0.55 on 3 checks ⇒ view moved (pipeline reports frozen hidden tracks, health `view_moved`);
  > 0.75 ⇒ back. Redrawing zones makes the current view the new reference.
- **attributes.py**: `colour_of(crop)` (central body region, background masked by k-means on the crop
  border, HSV rules with white/silver/grey/black by value and saturation); `BodyClassifier` (open_clip
  ViT-B-32 image encoder, INT8 ONNX, against 7 precomputed text embeddings); `AttributeManager` keeps
  each track's best crop and runs CLIP once per track (background thread live, inline in testing mode).
  Missing model ⇒ `BodyType.unknown`, no crash.
- **geometry.py**: point-in-polygon, box/polygon overlap (and polygon coverage), side of line, segment
  crossing with direction (`gate_crossing(prev, cur, gate, in_side) -> "in"|"out"|None`), bbox union,
  homography from 4 points, `realign_polygons`.
- **draw.py**: renderer: 1.4 solid yellow, 1.10 dashed, 1.17 zigzag, spaces by state, gates with an arrow
  to the "in" side, boxes with a short description. `drawing.py` is the platform-shaped wrapper.
- **snapshots.py**: `save_snapshot(...)` into `data/snapshots/YYYY/MM/DD/` (Asia/Almaty date) and `save(...)`.
- **testing/runner.py**: `TestRunner` / `run(...)`: the same pipeline on a video, `ts = t0 + video_t * speedup`,
  processes `max_fps` frames per video second, writes `annotated.mp4` (H.264 via PyAV's libx264, mp4v
  fallback) at the source frame rate and `first_frame.jpg`; at the end every live track is reported as ended.

## Tools

- `tools/export_models.py` — YOLO11n → ONNX + OpenVINO FP16 (+ `--int8`, needs nncf),
  CLIP image encoder → INT8 ONNX in low-memory steps (fits in 3 GB RAM).
- `tools/fetch_models.py` — downloads the plate detector + OCR models into `$MODELS_DIR/alpr` (idempotent, `--check`).
- `tools/benchmark.py` — N virtual cameras from a sample clip; fps per camera, CPU, RSS.
- `tools/e2e_adapter.py` — runs `api.engine_adapter.RealEngine` with a file camera and prints what flows.
- `tools/get_samples.sh` (+ `transcode.py`, `make_synthetic_clip.py`) — sample clips, see `tools/samples/SOURCES.md`.
- `tools/fake_rtsp.sh` — clips as RTSP cameras via mediamtx (downloaded + checksum-verified), or MJPEG
  over HTTP with ffmpeg `-listen 1` as a fallback (one viewer per camera).

## Performance on the dev box (Celeron N4120, 4 cores, no AVX2, 3 GB RAM)

YOLO11n INT8 OpenVINO: ~150 ms at 416, ~335 ms at 640 per frame (FP16: 240 / 580 ms).
`tools/benchmark.py --infer-size 416 --workers 1` (detector + tracker, no plates/CLIP, motion gate off):

| cameras | fps per camera | total fps | CPU (of 4 cores) | RSS |
|---|---|---|---|---|
| 1 | 6.6 | 6.6 | 71 % | 295 MB |
| 2 | 3.3 | 6.6 | 73 % | 315 MB |
| 4 | 1.6 | 6.5 | 74 % | 344 MB |
| 8 | 0.8 | 6.2 | 77 % | 373 MB |

Two workers on this box are slower (2 streams halve the threads per request). With plates + CLIP on,
2 live RTSP cameras ran at ~0.7-1 fps each, the motion gate keeping the static one near 1 fps. That box does ~6-7 detector frames/s in total, shared by all cameras; plates (~0.3-0.6 s
per read) and CLIP (~0.5 s per track, once) come on top. A modern 4-core laptop CPU is ~5-8x faster.


### Number plate recognition

Models: the fast-alpr plate detector (`yolo-v9-t-384`, ~7.8 MB) and OCR (`cct-xs-v2-global`, ~3.3 MB) in
`$MODELS_DIR/alpr`. They are not in git: `python tools/fetch_models.py` downloads them (from the
libraries' public GitHub releases; `--check` only verifies), and the engine does the same by itself
in a background thread on first start. Offline, plates simply stay off with a logged warning and
switch on once the files are there; camera processing never waits for a download
(`PLATE_MODELS_DOWNLOAD=0` disables the automatic download, `ENABLE_PLATES=0` disables plates).

Every `plate_every_k` (3) processed frames one car is read (`engine/plates.py: PlateSampler`):
never-tried cars first, then cars without a valid plate, then unconfirmed ones; a car with enough
agreeing reads is not read again, a failing one is retried less often. The car box is cut from
the native-resolution frame, the plate found in it is upscaled (INTER_CUBIC) to >= 40 px high and
read by OCR; both ONNX sessions use one CPU thread. KZ formats (`123ABC02`, `123AB02`, region
01-20; old `A123BCD`) are recognised, and O/0, I/1, B/8, S/5, Z/2 confusions are fixed
only where the format needs the other kind of character. Reads below 70% OCR confidence are
dropped; per track a weighted vote picks the plate (`Track.plate`), shown next to the car in the
console ("Серый седан · 123ABC02"), kept on parking sessions and attached to events.
