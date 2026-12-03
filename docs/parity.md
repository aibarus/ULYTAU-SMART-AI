> **Note (2026-11-28):** licence-plate recognition was removed from the product (no ALPR, plate DB, plate linking or plate drawing). Plate items below are historical.

# Feature parity checklist

The left column lists capabilities observed in the reference product (feature names only; no code is reused).
The right column shows where we cover each one, or marks it as a deliberate cut. Day 1 is done when every row is ticked or marked as cut.

| # | Reference capability | Ours | Status |
|---|---|---|---|
| 1 | First-run setup: create the admin account | `/setup` wizard: admin account, language, which modules to enable | [ ] |
| 2 | Login, change password, users with roles | admin / operator / viewer, JWT | [ ] |
| 3 | API keys for integrations | API keys (read-only, or ingest) | [ ] |
| 4 | Camera CRUD (RTSP / snapshot / video file / YouTube) | RTSP, RTSP over TCP, MJPEG, snapshot, USB, file + ONVIF discovery + brand presets (YouTube is cut) | [ ] |
| 5 | Test the camera connection before saving | `POST /api/cameras/test`, which returns a snapshot or an error | [ ] |
| 6 | Camera groups | groups by street or lot, used to filter the video wall | [ ] |
| 7 | Live MJPEG stream per camera with overlays | `/api/cameras/{id}/stream`, with zones, boxes, plates and timers drawn on | [ ] |
| 8 | Snapshot per camera | `/api/cameras/{id}/snapshot` | [ ] |
| 9 | Space polygon editor on a snapshot | geometry editor: yellow zones (1.4 / 1.10 / 1.17), spaces, gate lines, undo/redo, copy to another camera | [ ] |
| 10 | Live occupancy dashboard | video wall + module ledgers | [ ] |
| 11 | Occupancy with hysteresis (no flicker) | space hysteresis + yellow-zone stationarity hysteresis | [ ] |
| 12 | History: timeline scrubbing, scan at a given time, per-space events with crops | photo timeline: entry, exit and violation photos with car and plate crops; scrubbing by time | [ ] |
| 13 | Hourly occupancy metrics / stats | stats: occupancy per hour, revenue per day, violations per zone | [ ] |
| 14 | Alerts: rules + channels (webhook, MQTT, email), test fire, retry, history | rules + channels (Telegram, webhook, MQTT), test, retry, history (email is cut) | [ ] |
| 15 | Settings key/value store | settings: tariff, MRP value, grace periods, retention, language default | [ ] |
| 16 | Storage retention / prune | snapshot retention in days, plus a prune button | [ ] |
| 17 | Diagnostics: streams, threads, logs | system health page: per-camera fps/latency, worker-pool load, recent logs | [ ] |
| 18 | Inference stats per camera | shown on the health page | [ ] |
| 19 | Operator feedback on misdetections | review queue: confirm or reject, edit the plate, mark as false detection | [ ] |
| 20 | Test occupancy on an uploaded video | full testing mode: upload, process, synced playback, annotated MP4 + CSV, speed-up factor | [ ] |
| 21 | Desktop / service packaging | `app.py` with a pywebview window + a localhost web GUI | [ ] |
| — | Licensing / billing portal, GPU paywall, SSL upload, heap debug | **cut**: not relevant | cut |

## Beyond the reference
- [ ] ALPR for KZ plates + `NA` fallback + manual correction
- [ ] Vehicle description (class · body type · colour) in kk/ru/en
- [ ] Plate database import (CSV/XLSX), with categories
- [ ] Yellow Line module: 1.4 / 1.10 / 1.17 rules, congestion pause, fine reference, review queue, PDF evidence
- [ ] Parking module: sessions, 15-minute grace, tariff engine, receipts, revenue
- [ ] Cross-camera plate linking
- [ ] Fair multi-camera scheduler + shared inference pool
- [ ] ҚАЗ / РУС / ENG language picker
