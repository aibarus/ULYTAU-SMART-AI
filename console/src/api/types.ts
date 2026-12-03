// DTOs mirroring docs/contracts.md. Times are unix seconds (UTC), money is integer tenge.

export type ModuleName = 'yellow_line' | 'parking'
export type Role = 'admin' | 'operator' | 'viewer'
export type Lang = 'kk' | 'ru' | 'en'

export interface User {
  id: number
  username: string
  role: Role
  language: Lang
}

export type SourceType = 'rtsp' | 'mjpeg' | 'snapshot' | 'usb' | 'file'
export type PresetKey = 'hikvision' | 'dahua' | 'uniview' | 'ezviz'
export type HealthState = 'online' | 'connecting' | 'offline' | 'disabled' | 'error'

export interface Health {
  state: HealthState
  fps: number
  latency_ms: number
  last_frame_ts: number
  error: string | null
}

export interface Camera {
  id: number
  name: string
  location: string
  group: string
  source_type: SourceType
  url: string
  username: string
  password: string
  preset: PresetKey | null
  channel: number
  modules: ModuleName[]
  enabled: boolean
  fps_cap: number
  infer_size: number
  health: Health
  /** Full-resolution [width, height] of the camera's frames, null until one was seen. Zones use this space. */
  frame_size?: [number, number] | null
}

export type CameraInput = Omit<Camera, 'id' | 'health' | 'frame_size'>

export interface UploadedVideo {
  path: string
  filename: string
  size: number
  width: number
  height: number
  duration_s: number
}

export interface CameraTestResult {
  ok: boolean
  width?: number
  height?: number
  snapshot_b64?: string
  error?: string
}

export interface Preset {
  key: PresetKey
  label: string
  url_template: string
  fields: string[]
}

export interface DiscoveredDevice {
  ip: string
  xaddr: string
  manufacturer?: string
  model?: string
}

export interface CameraGroup {
  name: string
  camera_ids: number[]
}

export type ZoneKind = 'yellow_1_4' | 'yellow_1_10' | 'yellow_1_17' | 'space' | 'gate' | 'boundary'
export type Pt = [number, number]

export interface AutoZoneProposal {
  kind: 'space' | 'boundary'
  label: string
  polygon: Pt[]
  confidence: number
  source: 'car' | 'gap' | 'lines' | 'hull'
  row: string
}
export interface AutoZonesResult {
  zones: AutoZoneProposal[]
  /** why nothing was proposed: no_frame | no_signal | too_dark | camera_moving | no_vehicles | no_stationary | detector_unavailable */
  reason: string | null
  stats: Record<string, unknown>
  width: number
  height: number
}

export interface DivideRowResult {
  /** one quad (4 corners, frame pixels) per stall, in order along the row */
  spaces: Pt[][]
  count: number
  /** what set the count: lines | cars | cars+lines | default | given */
  pitch_source: string
}

export interface Zone {
  id: number
  camera_id: number
  kind: ZoneKind
  label: string
  polygon: Pt[]
  params: Record<string, unknown>
}

export type VehicleClass = 'car' | 'truck' | 'bus' | 'motorcycle'
export type BodyType = 'sedan' | 'hatchback' | 'suv' | 'crossover' | 'minivan' | 'pickup' | 'van' | 'unknown'
export type Colour =
  | 'white' | 'black' | 'grey' | 'silver' | 'red' | 'blue' | 'green'
  | 'yellow' | 'brown' | 'beige' | 'orange' | 'unknown'

export interface TrackDTO {
  plate?: string | null
  plate_conf?: number | null
  camera_id: number
  track_id: number
  bbox: [number, number, number, number]
  cls: VehicleClass
  body: BodyType
  colour: Colour
  speed: number
  stationary_s: number
  zone_ids: number[]
}

export interface LiveCamera {
  id: number
  health: Health
  tracks: TrackDTO[]
  frame_size?: [number, number] | null
}

export interface LiveState {
  cameras: LiveCamera[]
  modules: Record<string, unknown>
}

/** Yellow Line timer of one car in one yellow zone (WS `yl_timers`). */
export type TimerState = 'counting' | 'paused' | 'violation'
export interface YlTimer {
  zone_id: number
  track_id: number
  elapsed_s: number
  limit_s: number
  state: TimerState
}

export type SnapshotReason =
  | 'zone_enter' | 'zone_exit' | 'violation_start' | 'violation'
  | 'space_occupied' | 'space_freed' | 'gate_in' | 'gate_out' | 'manual'

export interface Snapshot {
  id: number
  camera_id: number
  ts: number
  reason: SnapshotReason
  track_id: number | null
  cls: VehicleClass
  body: BodyType
  colour: Colour
  zone_id: number | null
  module: ModuleName | 'core'
  frame_url: string
  car_url: string
}

export interface HistoryQuery {
  camera_id?: number
  from?: number
  to?: number
  colour?: string
  body?: string
  zone_id?: number
  module?: string
  reason?: string
  limit?: number
  offset?: number
}

export interface Page<T> {
  items: T[]
  total: number
}

export interface TimelineBucket {
  ts: number
  count: number
}

/** Manual tag an operator puts on a parking session; it changes the tariff (category_rules). */
export type Category =
  | 'taxi' | 'route' | 'municipal' | 'emergency'
  | 'subscriber' | 'resident' | 'disabled' | 'staff'

export type ViolationStatus = 'pending' | 'confirmed' | 'rejected'
export type YellowKind = 'yellow_1_4' | 'yellow_1_10' | 'yellow_1_17'

/** A Yellow Line fine candidate (`/api/yellow_line/violations`). */
export interface Violation {
  id: number
  camera_id: number
  zone_id: number
  zone_kind: YellowKind
  zone_label: string
  track_id: number
  cls: VehicleClass
  body: BodyType
  colour: Colour
  /** Licence plate read for the car, when one was read; null/absent otherwise. */
  plate?: string | null
  plate_conf?: number | null
  started_ts: number
  flagged_ts: number
  ended_ts: number | null
  duration_s: number
  status: ViolationStatus
  reject_reason: string | null
  /** The same car (by plate) already had a violation before. */
  repeat?: boolean
  /** Manual exemption tag (taxi, route…); null when none. */
  category?: Category | null
  fine_mrp: number
  fine_kzt: number
  snapshot_ids: number[]
}

export interface ViolationQuery {
  status?: ViolationStatus
  camera_id?: number
  from?: number
  to?: number
  limit?: number
  offset?: number
}

export interface YlStats {
  by_zone_kind: Record<string, number>
  by_hour: number[]
  confirmed: number
  rejected: number
  pending: number
}

export interface YlSettings {
  grace_1_4: number
  limit_1_10: number
  grace_1_17: number
  congestion_pct: number
}

export type SessionState = 'grace' | 'billable' | 'closed'
export interface SessionDTO {
  plate?: string | null
  id: number
  cls: VehicleClass
  body: BodyType
  colour: Colour
  space_zone_id: number | null
  space_label: string
  camera_id: number
  entry_ts: number
  exit_ts: number | null
  duration_s: number
  state: SessionState
  category: Category | null
  amount_kzt: number
  entry_snapshot_id: number | null
  exit_snapshot_id: number | null
  /** The photo taken at the space with the occupying car: its `car` crop is the car standing there. */
  space_snapshot_id?: number | null
  track_id?: number | null
  closed_by?: string | null
}

export interface SessionQuery {
  state?: SessionState
  from?: number
  to?: number
  camera_id?: number
  space_zone_id?: number
  limit?: number
}

export type SpaceTag = 'regular' | 'disabled' | 'reserved' | 'ev'
export interface Occupancy {
  total: number
  occupied: number
  free: number
  by_camera: {
    camera_id: number
    spaces: { zone_id: number; label: string; tag: SpaceTag; state: 'free' | 'occupied'; session_id: number | null }[]
  }[]
}

export interface Tariff {
  grace_min: number
  charge_from: 'arrival' | 'after_grace'
  unit: 'hour' | 'started_hour'
  day_rate: number
  night_rate: number
  night_from: string
  night_to: string
  daily_cap: number
  category_rules: Record<string, number>
  tz: string
}

export interface RevenuePoint {
  ts: number
  amount_kzt: number
  sessions: number
}

export type JobState = 'uploaded' | 'ready' | 'processing' | 'done' | 'error'
export interface TestJob {
  state: JobState
  progress: number
  fps: number
  events_count: number
  error: string | null
}

export interface TestEvent {
  type: string
  video_t: number
  ts: number
  camera_id: number
  module: string
  zone_id: number | null
  track_id: number | null
  cls?: VehicleClass
  body?: BodyType
  colour?: Colour
  data: Record<string, unknown>
}

export type ChannelType = 'telegram' | 'webhook' | 'mqtt'
export interface AlertChannel {
  id: number
  type: ChannelType
  name: string
  config: Record<string, string | number>
}

export type AlertEventType =
  | 'violation_candidate' | 'lot_almost_full' | 'camera_offline'
export interface AlertRule {
  id: number
  event_type: AlertEventType
  camera_ids: number[] | null
  module: ModuleName | null
  channel_ids: number[]
  params: { threshold_pct?: number }
}

export interface AlertRecord {
  id: number
  ts: number
  event_type: AlertEventType
  channel_id: number
  status: 'sent' | 'failed' | 'pending' | 'retrying'
  message: string
  error: string | null
}

export interface ApiKey {
  id: number
  name: string
  scope: 'read' | 'ingest'
  created_ts: number
  last_used_ts: number | null
  key?: string
}

export interface Settings {
  language_default: Lang
  modules_enabled: ModuleName[]
  mrp_kzt: number
  retention_days: number
  /** Yellow Line timers; optional so an older server without the module still loads. */
  yl?: YlSettings
  engine: { workers: number; cpu_budget_pct: number }
}

export interface SystemHealth {
  engine?: string
  cpu_pct: number
  mem_mb: number
  workers: { id: number; busy_pct: number; infer_ms: number }[]
  cameras: { id: number; fps: number; latency_ms: number; state: HealthState }[]
  uptime_s: number
}

export interface EventDTO {
  type: string
  camera_id: number
  ts: number
  module: string
  zone_id: number | null
  track_id: number | null
  cls?: VehicleClass
  body?: BodyType
  colour?: Colour
  data: Record<string, unknown>
  snapshot_ids: number[]
}

/** WebSocket message shapes, keyed by `type`. */
export interface WsMessages {
  tracks: { camera_id: number; ts: number; tracks: TrackDTO[] }
  event: EventDTO
  camera_health: { camera_id: number; health: Health }
  yl_timers: { camera_id: number; items: YlTimer[] }
  pk_sessions: { items: SessionDTO[] }
  test_progress: { job_id: string; progress: number; state: JobState }
}
export type WsType = keyof WsMessages

/** Where the frame for a camera comes from: an MJPEG/JPEG URL, or a canvas painter in the mock. */
/** Hints for the stream: a small wall tile does not need a full-resolution, full-rate MJPEG. */
export interface FrameOptions {
  maxWidth?: number
  fps?: number
  /** Changes the URL so a broken stream is re-requested. */
  retry?: number
}
export type FrameSource =
  | { kind: 'img'; url: string }
  | { kind: 'canvas'; width: number; height: number; paint: (ctx: CanvasRenderingContext2D, now: number) => void }
