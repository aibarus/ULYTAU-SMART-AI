import type { Ref } from 'vue'
import type {
  AutoZonesResult, DivideRowResult, Pt,
  AlertChannel, AlertRecord, AlertRule, ApiKey, Camera, CameraGroup, CameraInput, CameraTestResult,
  DiscoveredDevice, FrameOptions, FrameSource, HistoryQuery, Lang, LiveState, ModuleName,
  Category, Occupancy, Page, Preset, RevenuePoint, Role, SessionDTO, SessionQuery, Settings, Snapshot,
  SystemHealth, Tariff, TestEvent, TestJob, TimelineBucket, UploadedVideo, User, Violation, ViolationQuery, WsMessages,
  WsType, YlStats, Zone,
} from './types'

export type SocketStatus = 'connecting' | 'open' | 'closed'

export interface LiveSocket {
  on<K extends WsType>(type: K, fn: (data: WsMessages[K]) => void): () => void
  status: Ref<SocketStatus>
  close(): void
}

export interface UserInput {
  username: string
  password?: string
  role: Role
  language: Lang
}

/** Everything the console needs from the server. `http.ts` and `mock.ts` both implement it. */
export interface Api {
  readonly mocked: boolean

  setupStatus(): Promise<{ needs_setup: boolean }>
  setup(body: { username: string; password: string; language: Lang; modules: ModuleName[] }): Promise<void>
  login(username: string, password: string): Promise<{ token: string; user: User }>
  /** Sign in without a password on the computer that runs the server (optional: mock has none). */
  localLogin?(): Promise<{ token: string; user: User }>
  updateMe(body: { language?: Lang; password?: string }): Promise<void>

  listUsers(): Promise<User[]>
  createUser(body: UserInput): Promise<User>
  updateUser(id: number, body: Partial<UserInput>): Promise<User>
  deleteUser(id: number): Promise<void>
  listApiKeys(): Promise<ApiKey[]>
  createApiKey(body: { name: string; scope: ApiKey['scope'] }): Promise<ApiKey>
  deleteApiKey(id: number): Promise<void>

  listCameras(): Promise<Camera[]>
  createCamera(body: CameraInput): Promise<Camera>
  updateCamera(id: number, body: Partial<CameraInput>): Promise<Camera>
  deleteCamera(id: number): Promise<void>
  testCamera(body: CameraInput): Promise<CameraTestResult>
  uploadCameraVideo(file: File): Promise<UploadedVideo>
  presets(): Promise<Preset[]>
  discover(): Promise<DiscoveredDevice[]>
  groups(): Promise<CameraGroup[]>
  /** `nonce` forces a fresh frame (e.g. a Refresh button); without it the URL changes every 5 s. */
  snapshotUrl(cameraId: number, nonce?: number): string
  frameSource(cameraId: number, opts?: FrameOptions): FrameSource

  getZones(cameraId: number): Promise<Zone[]>
  putZones(cameraId: number, zones: Zone[]): Promise<Zone[]>
  copyZones(cameraId: number, toCameraId: number): Promise<void>
  /** Proposes parking spaces + a boundary from a few live frames; nothing is saved. */
  autoZones(cameraId: number): Promise<AutoZonesResult>
  /** Splits a drawn row of stalls (4 corners) into equal stalls in perspective; nothing is saved. */
  divideRow(cameraId: number, polygon: Pt[], count?: number): Promise<DivideRowResult>

  live(): Promise<LiveState>
  socket(): LiveSocket

  history(q: HistoryQuery): Promise<Page<Snapshot>>
  timeline(q: { camera_id?: number; from: number; to: number; bucket: number }): Promise<TimelineBucket[]>
  photoUrl(snapshotId: number, kind: 'frame' | 'car'): string
  prune(olderThanDays: number): Promise<{ deleted: number }>

  violations(q: ViolationQuery): Promise<Page<Violation>>
  confirmViolation(id: number): Promise<Violation>
  rejectViolation(id: number, reason: string): Promise<Violation>
  /** Manual exemption (taxi, route…) set by the operator; null clears it. */
  setViolationCategory(id: number, category: Category | null): Promise<Violation>
  evidenceUrl(id: number, lang: Lang): string
  violationsExportUrl(q: ViolationQuery, lang: Lang): string
  ylStats(q: { from: number; to: number }): Promise<YlStats>

  sessions(q: SessionQuery): Promise<SessionDTO[]>
  session(id: number): Promise<SessionDTO>
  /** Manual category (taxi, resident…) set by the operator; null clears it. */
  setSessionCategory(id: number, category: Category | null): Promise<SessionDTO>
  closeSession(id: number): Promise<SessionDTO>
  receiptUrl(id: number, lang: Lang): string
  sessionsExportUrl(q: SessionQuery, lang: Lang): string
  occupancy(): Promise<Occupancy>
  tariff(): Promise<Tariff>
  putTariff(t: Tariff): Promise<Tariff>
  revenue(q: { from: number; to: number; bucket: 'day' | 'hour' }): Promise<RevenuePoint[]>

  createJob(video: File, modules: ModuleName[], speedup: number): Promise<{ job_id: string }>
  firstFrameUrl(jobId: string): string
  putJobZones(jobId: string, zones: Zone[]): Promise<void>
  startJob(jobId: string): Promise<void>
  job(jobId: string): Promise<TestJob>
  jobEvents(jobId: string): Promise<TestEvent[]>
  annotatedUrl(jobId: string): string
  jobEventsCsvUrl(jobId: string): string

  alertChannels(): Promise<AlertChannel[]>
  saveAlertChannel(c: Omit<AlertChannel, 'id'> & { id?: number }): Promise<AlertChannel>
  deleteAlertChannel(id: number): Promise<void>
  testAlertChannel(id: number): Promise<{ ok: boolean; error?: string }>
  alertRules(): Promise<AlertRule[]>
  saveAlertRule(r: Omit<AlertRule, 'id'> & { id?: number }): Promise<AlertRule>
  deleteAlertRule(id: number): Promise<void>
  alertHistory(limit: number): Promise<AlertRecord[]>
  retryAlert(id: number): Promise<AlertRecord>

  settings(): Promise<Settings>
  putSettings(s: Settings): Promise<Settings>
  systemHealth(): Promise<SystemHealth>
  systemLogs(lines: number): Promise<string[]>
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}
