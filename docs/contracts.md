# Contracts (owned by the orchestrator)

Python types: `engine/types.py`. Module plugin interface: `modules/base.py`. Everything is served on `http://localhost:8000`, with JSON throughout. Times are unix seconds (UTC); the UI shows them in Asia/Almaty. Money is in integer tenge.

## Auth
- `POST /api/setup` `{username, password, language, modules:["yellow_line","parking"]}` (works only while no users exist). `GET /api/setup/status` → `{needs_setup}`
- `POST /api/login` `{username,password}` → `{token, user:{id,username,role,language}}`. Send `Authorization: Bearer <token>` on every later call. WS uses `?token=`.
- `GET/POST/PUT/DELETE /api/users[/{id}]` (admin only). `PUT /api/users/me` `{language?, password?}`
- `GET/POST/DELETE /api/api-keys[/{id}]`

## Cameras
Camera object:
```json
{"id":1,"name":"Абай көш. / Сатпаев","location":"","group":"Street A","source_type":"rtsp|mjpeg|snapshot|usb|file",
 "url":"rtsp://...","username":"","password":"***","preset":"hikvision|dahua|uniview|ezviz|null","channel":1,
 "modules":["yellow_line","parking"],"enabled":true,"fps_cap":8,"infer_size":640,
 "health":{"state":"online|connecting|offline|disabled|error","fps":7.8,"latency_ms":120,"last_frame_ts":0,"error":null}}
```
- `GET /api/cameras`, `POST /api/cameras`, `PUT /api/cameras/{id}`, `DELETE /api/cameras/{id}`
- `POST /api/cameras/test` with a camera body (no id) → `{ok, width, height, snapshot_b64?, error?}`
- `GET /api/cameras/presets` → `[{key, label, url_template, fields:["ip","port","username","password","channel"]}]`
- `POST /api/cameras/discover` → `[{ip, xaddr, manufacturer?, model?}]` (ONVIF WS-Discovery, about 3 s)
- `GET /api/cameras/{id}/snapshot` → image/jpeg (the latest raw frame)
- `GET /api/cameras/{id}/stream?overlay=1` → multipart MJPEG with zones, boxes and timers drawn on
- `GET /api/camera-groups` → `[{name, camera_ids}]`

## Geometry (zones)
Zone object = `engine.types.Zone` as JSON: `{"id","camera_id","kind","label","polygon":[[x,y],...],"params":{}}`
- `GET /api/cameras/{id}/zones`, `PUT /api/cameras/{id}/zones` (replaces the full list; returns it with ids)
- `POST /api/cameras/{id}/zones/auto` (operator) → `{zones:[{kind:"space"|"boundary",label,polygon(px),confidence,source:"car"|"gap"|"hull",row}], reason:null|"no_frame"|"no_signal"|"too_dark"|"camera_moving"|"no_vehicles"|"no_stationary"|"detector_unavailable", stats, width, height}`; nothing is saved (409 while a run for that camera is in progress)
- `POST /api/cameras/{id}/zones/copy` `{to_camera_id, transform?: [[3x3]]}`

## Live
- `GET /api/live` → `{cameras:[{id, health, tracks:[TrackDTO]}], modules:{yellow_line:{...}, parking:{...}}}`
- TrackDTO: `{camera_id, track_id, bbox, cls, body, colour, speed, stationary_s, zone_ids}`
- WS `/ws?token=` sends JSON messages `{"type": ..., "data": ...}`:
  - `tracks` `{camera_id, ts, tracks:[TrackDTO]}` (≤ 4 Hz per camera)
  - `event` = Event JSON (`engine.types.Event`, with `attrs` flattened)
  - `camera_health` `{camera_id, health}`
  - `yl_timers` `{camera_id, items:[{zone_id, track_id, elapsed_s, limit_s, state:"counting|paused|violation"}]}`
  - `pk_sessions` `{items:[SessionDTO]}` (1 Hz while any session is open)
  - `test_progress` `{job_id, progress, state}`

## History (photos)
Snapshot object: `{"id","camera_id","ts","reason":"zone_enter|zone_exit|violation_start|violation|space_occupied|space_freed|gate_in|gate_out|manual","track_id","cls","body","colour","zone_id","module","frame_url","car_url"}`
- `GET /api/history?camera_id&from&to&colour&body&zone_id&module&reason&limit&offset` → `{items, total}`
- `GET /api/history/timeline?camera_id&from&to&bucket=60` → `[{ts, count}]` (density used for scrubbing)
- `GET /api/snapshots/{id}/{frame|car}.jpg`
- `POST /api/history/prune` `{older_than_days}`

## Plates
Licence plates are read by the engine (fast-alpr; models fetched into `models/alpr` by `tools/fetch_models.py`) and stored on parking sessions and Yellow Line violations (`plate`, `plate_conf`); there is no separate `/api/plates`. Categories (`taxi, route, municipal, emergency` exempt in Yellow Line; `subscriber, resident, disabled, staff` tariff multipliers) are set by an operator per session / violation: `PUT .../category {"category": "taxi"|null}`, list: `GET .../categories` → `{items:[...]}`.

## Yellow Line module (`/api/yellow_line`)
Violation: `{"id","camera_id","zone_id","zone_kind","zone_label","track_id","cls","body","colour","started_ts","flagged_ts","ended_ts","duration_s","status":"pending|confirmed|rejected","reject_reason","repeat":false,"fine_mrp":5,"fine_kzt":21625,"plate":null|"123ABC02","plate_conf":0.0,"snapshot_ids":[...],"category":null|"taxi"}` (`repeat`: the same confidently read plate has a non-rejected violation within 365 days → 10 MRP; list filter `?plate=`)
- `GET /violations?status&camera_id&from&to` → `{items,total}`
- `POST /violations/{id}/confirm`, `POST /violations/{id}/reject {reason}`, `PUT /violations/{id}/category {category}`, `GET /categories` (confirming never needs a plate)
- `GET /violations/{id}/evidence.pdf`, `GET /violations/export.csv?...`
- `GET /stats?from&to` → `{by_zone_kind, by_hour, confirmed, rejected, pending}`

## Parking module (`/api/parking`)
SessionDTO: `{"id","cls","body","colour","space_zone_id","space_label","camera_id","entry_ts","exit_ts","duration_s","state":"grace|billable|closed","category","amount_kzt","entry_snapshot_id","exit_snapshot_id","space_snapshot_id","track_id","closed_by"}`
- `GET /sessions?state&from&to&camera_id&space_zone_id`, `GET /sessions/{id}`, `PUT /sessions/{id}/category {category}`, `GET /categories`, `POST /sessions/{id}/close` (manual close)
- `GET /sessions/{id}/receipt.pdf`, `GET /sessions/export.csv`
- `GET /occupancy` → `{total, occupied, free, by_camera:[{camera_id, spaces:[{zone_id,label,tag,state:"free|occupied",session_id}]}]}`
- `GET/PUT /tariff` → `{"grace_min":15,"charge_from":"arrival|after_grace","unit":"hour|started_hour","day_rate":200,"night_rate":100,"night_from":"22:00","night_to":"07:00","daily_cap":2000,"category_rules":{"subscriber":0,"resident":0.5,"disabled":0,"staff":0},"tz":"Asia/Almaty"}` (category value = price multiplier)
- `GET /revenue?from&to&bucket=day` → `[{ts, amount_kzt, sessions}]`

## Testing mode (`/api/testing`)
- `POST /jobs` multipart `video` + `modules` + `speedup` (1–60) + optional `zones` JSON (if omitted, the client draws on `/jobs/{id}/first_frame.jpg` and then calls `PUT /jobs/{id}/zones`) → `{job_id}`
- `POST /jobs/{id}/start`; `GET /jobs/{id}` → `{state:"uploaded|ready|processing|done|error", progress, fps, events_count, error}`
- `GET /jobs/{id}/first_frame.jpg`, `GET /jobs/{id}/annotated.mp4`, `GET /jobs/{id}/events.json` (each event has `video_t` in seconds), `GET /jobs/{id}/events.csv`
- A test job runs the same engine + modules with an isolated DB namespace (`job_id`) and a scaled clock (`ts = video_t * speedup`).

## Alerts
- `GET/POST/PUT/DELETE /api/alert-channels` `{type:"telegram|webhook|mqtt", name, config:{bot_token, chat_id}|{url}|{host,port,topic}}`, `POST /api/alert-channels/{id}/test`
- `GET/POST/PUT/DELETE /api/alert-rules` `{event_type, camera_ids?, module?, channel_ids, params:{threshold_pct?}}`
- `GET /api/alerts?limit` (history), `POST /api/alerts/{id}/retry`

## Settings / system
- `GET/PUT /api/settings` → `{language_default, modules_enabled, mrp_kzt:4325, retention_days:14, yl:{grace_1_4:60, limit_1_10:300, grace_1_17:30, congestion_pct:60}, engine:{workers:2, cpu_budget_pct:80}}`
- `GET /api/system/health` → `{cpu_pct, mem_mb, workers:[{id, busy_pct, infer_ms}], cameras:[{id, fps, latency_ms, state}], uptime_s, engine:"real"|"unavailable", engine_error:null|str}` (no fake/simulated engine: if models are missing the engine is `unavailable` and every camera reports `state:"error"` with the reason)
- `GET /api/system/logs?lines=200`

## i18n
Locale keys live in `console/src/i18n/{kk,ru,en}.json`. Enum values (cls, body, colour, zone kind, state) are translated in the console under `enum.<type>.<value>`; PDFs/CSVs translate server-side using `api/i18n/{kk,ru,en}.json` with the same enum keys, chosen by the `?lang=` param.

## Additions agreed with the console (binding)
- **`?token=` query auth** must also be accepted on every media and download route (`/snapshot`, `/stream`, `/api/snapshots/*`, `*.pdf`, `*.csv`, `/api/testing/jobs/*/annotated.mp4`), because `<img>` and `<a>` tags cannot send headers.
- The console draws overlays itself and requests `stream?overlay=0`. Still support `overlay=1` for direct viewing.
- In `PUT /api/cameras/{id}/zones`, zones with `id: 0` are new: assign them ids.
- Alert history record: `{id, ts, event_type, channel_id, status:"sent|failed|pending", message, error}`.
- API key record: `{id, name, scope, created_ts, last_used_ts, key?}`. `key` is returned only in the response to create.
