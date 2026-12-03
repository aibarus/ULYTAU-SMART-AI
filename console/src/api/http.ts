import type { Api } from './contract'
import { ApiError } from './contract'
import { getToken, unauthorized } from './auth'
import { RealSocket } from './ws'
import type { Zone } from './types'

// Real client for docs/contracts.md. Requests go to the same origin: FastAPI serves the built
// console on :8000, and `vite dev` proxies /api and /ws there.
// This module renders nothing: every view shows the loading, empty and error states of these
// calls through useAsync + StateBlock, and an ApiError carries the status for that error state.

type Query = Record<string, string | number | boolean | undefined | null>

function qs(q?: Query): string {
  if (!q) return ''
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null && v !== '') p.set(k, String(v))
  const s = p.toString()
  return s ? `?${s}` : ''
}

/** Media and download links cannot send a header, so the token rides along as `?token=`. */
function authUrl(path: string, q?: Query): string {
  return path + qs({ ...q, token: getToken() ?? undefined })
}

async function request<T>(method: string, path: string, body?: unknown, form?: FormData): Promise<T> {
  const headers: Record<string, string> = {}
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  let res: Response
  try {
    res = await fetch(path, { method, headers, body: form ?? (body !== undefined ? JSON.stringify(body) : undefined) })
  } catch {
    throw new ApiError(0, 'network')
  }
  if (res.status === 401 && !path.startsWith('/api/login')) unauthorized()
  if (!res.ok) {
    let message = res.statusText
    try {
      const j = await res.json()
      message = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail ?? j)
    } catch {
      /* body was not JSON; keep the status text */
    }
    throw new ApiError(res.status, message)
  }
  if (res.status === 204) return undefined as T
  const type = res.headers.get('content-type') || ''
  return (type.includes('json') ? await res.json() : await res.text()) as T
}

const get = <T>(p: string, q?: Query) => request<T>('GET', p + qs(q))
const post = <T>(p: string, b?: unknown) => request<T>('POST', p, b ?? {})
const put = <T>(p: string, b: unknown) => request<T>('PUT', p, b)
const del = (p: string) => request<void>('DELETE', p)
function save<T extends { id?: number }>(base: string, body: T) {
  return body.id ? put<T & { id: number }>(`${base}/${body.id}`, body) : post<T & { id: number }>(base, body)
}

export const httpApi: Api = {
  mocked: false,

  setupStatus: () => get('/api/setup/status'),
  setup: (b) => post('/api/setup', b),
  login: (username, password) => post('/api/login', { username, password }),
  localLogin: () => post('/api/login/local'),
  updateMe: (b) => put('/api/users/me', b),

  listUsers: () => get('/api/users'),
  createUser: (b) => post('/api/users', b),
  updateUser: (id, b) => put(`/api/users/${id}`, b),
  deleteUser: (id) => del(`/api/users/${id}`),
  listApiKeys: () => get('/api/api-keys'),
  createApiKey: (b) => post('/api/api-keys', b),
  deleteApiKey: (id) => del(`/api/api-keys/${id}`),

  listCameras: () => get('/api/cameras'),
  createCamera: (b) => post('/api/cameras', b),
  updateCamera: (id, b) => put(`/api/cameras/${id}`, b),
  deleteCamera: (id) => del(`/api/cameras/${id}`),
  testCamera: (b) => post('/api/cameras/test', b),
  uploadCameraVideo: (file) => {
    const f = new FormData()
    f.append('video', file)
    return request('POST', '/api/cameras/upload-video', undefined, f)
  },
  presets: () => get('/api/cameras/presets'),
  discover: () => post('/api/cameras/discover'),
  groups: () => get('/api/camera-groups'),
  snapshotUrl: (id, nonce) => authUrl(`/api/cameras/${id}/snapshot`, { t: nonce ?? Math.floor(Date.now() / 5000) }),
  // Raw stream: the console draws zones, tags and timers itself so they follow the selected language.
  frameSource: (id, o) => ({
    kind: 'img',
    url: authUrl(`/api/cameras/${id}/stream`, { overlay: 0, max_width: o?.maxWidth, fps: o?.fps, r: o?.retry || undefined }),
  }),

  getZones: (id) => get(`/api/cameras/${id}/zones`),
  putZones: (id, zones) => put(`/api/cameras/${id}/zones`, zones),
  copyZones: (id, to) => post(`/api/cameras/${id}/zones/copy`, { to_camera_id: to }),
  autoZones: (id) => post(`/api/cameras/${id}/zones/auto`, {}),
  divideRow: (id, polygon, count) => post(`/api/cameras/${id}/zones/divide`, { polygon, count: count ?? null }),

  live: () => get('/api/live'),
  socket: () => new RealSocket(),

  history: (q) => get('/api/history', q as Query),
  timeline: (q) => get('/api/history/timeline', q),
  photoUrl: (id, kind) => authUrl(`/api/snapshots/${id}/${kind}.jpg`),
  prune: (days) => post('/api/history/prune', { older_than_days: days }),

  violations: (q) => get('/api/yellow_line/violations', q as Query),
  confirmViolation: (id) => post(`/api/yellow_line/violations/${id}/confirm`),
  rejectViolation: (id, reason) => post(`/api/yellow_line/violations/${id}/reject`, { reason }),
  setViolationCategory: (id, category) => put(`/api/yellow_line/violations/${id}/category`, { category }),
  evidenceUrl: (id, lang) => authUrl(`/api/yellow_line/violations/${id}/evidence.pdf`, { lang }),
  violationsExportUrl: (q, lang) => authUrl('/api/yellow_line/violations/export.csv', { ...(q as Query), lang }),
  ylStats: (q) => get('/api/yellow_line/stats', q),

  sessions: (q) => get('/api/parking/sessions', q as Query),
  session: (id) => get(`/api/parking/sessions/${id}`),
  setSessionCategory: (id, category) => put(`/api/parking/sessions/${id}/category`, { category }),
  closeSession: (id) => post(`/api/parking/sessions/${id}/close`),
  receiptUrl: (id, lang) => authUrl(`/api/parking/sessions/${id}/receipt.pdf`, { lang }),
  sessionsExportUrl: (q, lang) => authUrl('/api/parking/sessions/export.csv', { ...(q as Query), lang }),
  occupancy: () => get('/api/parking/occupancy'),
  tariff: () => get('/api/parking/tariff'),
  putTariff: (t) => put('/api/parking/tariff', t),
  revenue: (q) => get('/api/parking/revenue', q),

  createJob: (video, modules, speedup) => {
    const f = new FormData()
    f.append('video', video)
    f.append('modules', modules.join(','))
    f.append('speedup', String(speedup))
    return request('POST', '/api/testing/jobs', undefined, f)
  },
  firstFrameUrl: (id) => authUrl(`/api/testing/jobs/${id}/first_frame.jpg`),
  putJobZones: (id, zones: Zone[]) => put(`/api/testing/jobs/${id}/zones`, zones),
  startJob: (id) => post(`/api/testing/jobs/${id}/start`),
  job: (id) => get(`/api/testing/jobs/${id}`),
  jobEvents: (id) => get(`/api/testing/jobs/${id}/events.json`),
  annotatedUrl: (id) => authUrl(`/api/testing/jobs/${id}/annotated.mp4`),
  jobEventsCsvUrl: (id) => authUrl(`/api/testing/jobs/${id}/events.csv`),

  alertChannels: () => get('/api/alert-channels'),
  saveAlertChannel: (c) => save('/api/alert-channels', c),
  deleteAlertChannel: (id) => del(`/api/alert-channels/${id}`),
  testAlertChannel: (id) => post(`/api/alert-channels/${id}/test`),
  alertRules: () => get('/api/alert-rules'),
  saveAlertRule: (r) => save('/api/alert-rules', r),
  deleteAlertRule: (id) => del(`/api/alert-rules/${id}`),
  alertHistory: (limit) => get('/api/alerts', { limit }),
  retryAlert: (id) => post(`/api/alerts/${id}/retry`),

  settings: () => get('/api/settings'),
  putSettings: (s) => put('/api/settings', s),
  systemHealth: () => get('/api/system/health'),
  systemLogs: async (lines) => {
    const r = await get<string[] | string | { lines: string[] }>('/api/system/logs', { lines })
    if (Array.isArray(r)) return r
    if (typeof r === 'string') return r.split('\n')
    return r.lines
  },
}
