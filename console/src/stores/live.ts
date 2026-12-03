import { defineStore } from 'pinia'
import { computed, ref, shallowReactive, shallowRef, watch } from 'vue'
import { api, type LiveSocket } from '../api'
import type { SocketStatus } from '../api/contract'
import type { Camera, CameraGroup, EventDTO, Health, SessionDTO, TrackDTO, Violation, YlTimer, Zone } from '../api/types'
import { errorText } from '../lib/useAsync'

// Stable empties: a fresh `[]` per render would count as a changed prop and re-render every tile.
const NO_TRACKS: TrackDTO[] = []
const NO_TIMERS: YlTimer[] = []
const NO_SESSIONS: SessionDTO[] = []
const NO_ZONES: Zone[] = []
/** Closed sessions kept for the "recently closed" tape and receipts; older ones are dropped. */
const KEEP_CLOSED = 50

function sameItems<T>(a: readonly T[], b: readonly T[]): boolean {
  return a.length === b.length && a.every((x, i) => x === b[i])
}

/** Everything that streams: cameras and their health, tracks, yellow-zone timers, open sessions, events. */
export const useLive = defineStore('live', () => {
  const cameras = ref<Camera[]>([])
  const groups = ref<CameraGroup[]>([])
  const loading = ref(false)
  const error = ref<string | null>(null)
  const loaded = ref(false)
  const zones = ref<Record<number, Zone[]>>({})
  // Per-camera keys are reactive on their own: a tracks message for one camera re-renders only its tile.
  const tracks = shallowReactive<Record<number, TrackDTO[]>>({})
  const timers = shallowReactive<Record<number, YlTimer[]>>({})
  const sessions = shallowRef<Record<number, SessionDTO>>({})
  const events = shallowRef<EventDTO[]>([])
  /** Yellow Line violations waiting for an operator's decision (the review queue). */
  const pending = ref<Violation[]>([])
  const pendingTotal = ref(0)
  const pendingError = ref<string | null>(null)
  const pendingLoading = ref(false)
  /** Bumped on every new violation: lists showing violations reload on it. */
  const violationTick = ref(0)
  const socketStatus = ref<SocketStatus>('closed')
  let socket: LiveSocket | null = null
  const offs: (() => void)[] = []

  const byId = computed(() => new Map(cameras.value.map((c) => [c.id, c])))
  const openSessions = computed(() =>
    Object.values(sessions.value).filter((s) => !s.exit_ts).sort((a, b) => b.entry_ts - a.entry_ts))
  const recentClosed = computed(() =>
    Object.values(sessions.value).filter((s) => s.exit_ts).sort((a, b) => (b.exit_ts ?? 0) - (a.exit_ts ?? 0)).slice(0, 8))
  const allTimers = computed(() =>
    (Object.entries(timers) as [string, YlTimer[]][]).flatMap(([cid, list]) => list.map((t) => ({ ...t, camera_id: Number(cid) }))))
  /** Open sessions per camera; a camera whose sessions did not change keeps the very same array. */
  let prevByCamera = new Map<number, SessionDTO[]>()
  const openByCamera = computed(() => {
    const next = new Map<number, SessionDTO[]>()
    for (const x of openSessions.value) {
      const list = next.get(x.camera_id)
      if (list) list.push(x)
      else next.set(x.camera_id, [x])
    }
    for (const [cid, list] of next) {
      const old = prevByCamera.get(cid)
      if (old && sameItems(old, list)) next.set(cid, old)
    }
    prevByCamera = next
    return next
  })
  const camTracks = (id: number): TrackDTO[] => tracks[id] ?? NO_TRACKS
  const camTimers = (id: number): YlTimer[] => timers[id] ?? NO_TIMERS
  const camSessions = (id: number): SessionDTO[] => openByCamera.value.get(id) ?? NO_SESSIONS
  const camZones = (id: number): Zone[] => zones.value[id] ?? NO_ZONES

  function zoneById(id: number | null | undefined): Zone | undefined {
    if (id == null) return undefined
    for (const list of Object.values(zones.value)) {
      const z = list.find((x) => x.id === id)
      if (z) return z
    }
    return undefined
  }

  async function loadCameras(): Promise<void> {
    loading.value = true
    error.value = null
    try {
      const [cams, grps] = await Promise.all([api.listCameras(), api.groups()])
      cameras.value = cams
      groups.value = grps
      loaded.value = true
      await Promise.all(cams.map((c) => loadZones(c.id)))
    } catch (e) {
      error.value = errorText(e)
    } finally {
      loading.value = false
    }
  }

  /** Health / frame size of the known cameras only: no zone requests, no list replacement. A camera that is
   *  new or gone falls back to a full reload. */
  async function refreshCameras(): Promise<void> {
    try {
      const cams = await api.listCameras()
      const known = byId.value
      if (cams.length !== cameras.value.length || cams.some((c) => !known.has(c.id))) {
        await loadCameras()
        return
      }
      for (const c of cams) {
        const cur = known.get(c.id)!
        cur.health = c.health
        if (c.frame_size !== undefined) cur.frame_size = c.frame_size
      }
    } catch {
      /* the next health message corrects it */
    }
  }
  let pendingTimer: number | undefined
  function loadPendingSoon(): void {
    window.clearTimeout(pendingTimer)
    pendingTimer = window.setTimeout(() => void loadPending(), 800)
  }
  // camera_online / camera_offline come in bursts for a flapping camera: coalesce them into one refresh
  let refreshTimer: number | undefined
  function refreshCamerasSoon(): void {
    window.clearTimeout(refreshTimer)
    refreshTimer = window.setTimeout(() => void refreshCameras(), 2000)
  }

  async function loadZones(cameraId: number): Promise<void> {
    try {
      const list = await api.getZones(cameraId)
      zones.value = { ...zones.value, [cameraId]: list }
    } catch {
      /* the tile simply shows no zones; the editor reports the error itself */
    }
  }

  async function loadPending(): Promise<void> {
    pendingLoading.value = true
    pendingError.value = null
    try {
      const page = await api.violations({ status: 'pending', limit: 500 })
      pending.value = page.items
      pendingTotal.value = page.total
    } catch (e) {
      pendingError.value = errorText(e)
    } finally {
      pendingLoading.value = false
    }
  }

  /** An empty list (the camera's last timer ended, or the camera was disabled) drops the key entirely. */
  function setTimers(cameraId: number, items: YlTimer[] | undefined): void {
    if (items?.length) timers[cameraId] = items
    else delete timers[cameraId]
  }

  /** The server's live state is the truth for timers: whatever ended while we were away must disappear. */
  function reconcileTimers(state: unknown): void {
    const st = state as { timers?: unknown; items?: unknown } | undefined
    const raw = Array.isArray(st) ? st : Array.isArray(st?.timers) ? st.timers : Array.isArray(st?.items) ? st.items : []
    const next = new Map<number, YlTimer[]>()
    for (const it of raw as (YlTimer & { camera_id?: number })[]) {
      if (typeof it?.camera_id !== 'number') continue
      const list = next.get(it.camera_id)
      if (list) list.push(it)
      else next.set(it.camera_id, [it])
    }
    for (const k of Object.keys(timers)) if (!next.has(Number(k))) delete timers[Number(k)]
    for (const [cid, list] of next) setTimers(cid, list)
  }

  function setHealth(cameraId: number, health: Health): void {
    const cam = byId.value.get(cameraId)
    if (cam) cam.health = health
  }

  async function start(): Promise<void> {
    if (socket) return
    socket = api.socket()
    socketStatus.value = socket.status.value
    const s = socket
    let wasOpen = s.status.value === 'open'
    offs.push(watch(s.status, (st) => {
      socketStatus.value = st
      if (st !== 'open') return
      // a reconnect: whatever happened during the outage (sessions closed, cameras changed) was not streamed
      if (wasOpen) void resync()
      wasOpen = true
    }))
    offs.push(() => window.clearTimeout(refreshTimer))
    offs.push(() => window.clearTimeout(pendingTimer))
    offs.push(s.on('tracks', (m) => (tracks[m.camera_id] = m.tracks)))
    offs.push(s.on('yl_timers', (m) => setTimers(m.camera_id, m.items)))
    offs.push(s.on('camera_health', (m) => setHealth(m.camera_id, m.health)))
    offs.push(s.on('pk_sessions', (m) => {
      const next = { ...sessions.value }
      for (const it of m.items) next[it.id] = it
      sessions.value = prune(next)
    }))
    offs.push(s.on('event', (e) => {
      events.value = [e, ...events.value].slice(0, 80)
      if (e.type === 'violation_candidate') {
        violationTick.value++
        void loadPending()
      } else if (e.type === 'zone_exit' && e.module === 'yellow_line') {
        // the car left: the undecided violation stays in the queue, now with its "left at" time
        loadPendingSoon()
      }
      if (e.type === 'camera_offline' || e.type === 'camera_online') refreshCamerasSoon()
    }))
    await Promise.all([loadCameras(), loadPending(), loadLive()])
  }

  /** Keep every open session and the most recent closed ones; the map would otherwise grow all day. */
  function prune(map: Record<number, SessionDTO>): Record<number, SessionDTO> {
    const closed = Object.values(map).filter((x) => x.exit_ts)
    if (closed.length <= KEEP_CLOSED) return map
    closed.sort((a, b) => (b.exit_ts ?? 0) - (a.exit_ts ?? 0))
    const out = { ...map }
    for (const x of closed.slice(KEEP_CLOSED)) delete out[x.id]
    return out
  }

  async function loadLive(): Promise<void> {
    try {
      const l = await api.live()
      const seen = new Set<number>()
      for (const c of l.cameras) {
        seen.add(c.id)
        tracks[c.id] = c.tracks
        const cam = byId.value.get(c.id)
        if (cam) {
          cam.health = c.health
          if (c.frame_size !== undefined) cam.frame_size = c.frame_size
        }
      }
      for (const k of Object.keys(tracks)) if (!seen.has(Number(k))) delete tracks[Number(k)]
      // yellow_line missing from the active modules means no timer can be running anywhere
      reconcileTimers(l.modules.yellow_line)
      const pk = l.modules.parking as { sessions?: SessionDTO[] } | undefined
      if (pk?.sessions) {
        // the server's list is the truth for open sessions: a local "open" one missing from it closed meanwhile
        const next: Record<number, SessionDTO> = {}
        for (const x of Object.values(sessions.value)) if (x.exit_ts) next[x.id] = x
        for (const x of pk.sessions) next[x.id] = x
        sessions.value = prune(next)
      }
    } catch {
      /* the socket fills these in within a second */
    }
  }

  async function resync(): Promise<void> {
    await Promise.all([loadLive(), loadPending(), refreshCameras()])
  }

  function stop(): void {
    offs.splice(0).forEach((f) => f())
    socket?.close()
    socket = null
    socketStatus.value = 'closed'
    for (const id of Object.keys(tracks)) delete tracks[Number(id)]
    for (const id of Object.keys(timers)) delete timers[Number(id)]
  }

  return {
    cameras, groups, loading, error, loaded, zones, tracks, timers, sessions, events, pending, pendingTotal, pendingError,
    pendingLoading, violationTick, socketStatus, byId, openSessions, recentClosed, allTimers,
    camTracks, camTimers, camSessions, camZones,
    zoneById, loadCameras, loadZones, loadPending, start, stop,
  }
})
