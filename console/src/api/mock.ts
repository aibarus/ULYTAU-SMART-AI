// In-browser implementation of docs/contracts.md, used when VITE_MOCK=1.
// A small simulation moves cars, counts yellow-zone timers, raises violations, opens and closes
// parking sessions, and pushes the same WS messages the platform will send.
//
// Extra switches for checking UI states: ?mock=empty | error | slow | setup
import { ref } from 'vue'
import type { Api, LiveSocket } from './contract'
import { ApiError } from './contract'
import { Emitter } from './emitter'
import {
  FRAME_H, FRAME_W, carStill, frameStill, paintScene, sceneFirstFrame,
  type SceneCar, type SceneKind,
} from './frames'
import {
  bus, carPool, presets, seedCameras, seedCategories, seedChannels, seedRules, seedSettings, seedTariff, seedUsers, seedZones,
  type SeedCar,
} from './mockData'
import type {
  AutoZoneProposal,
  AlertRecord, ApiKey, Camera, CameraInput, EventDTO, Category, Lang, ModuleName, SessionDTO, Snapshot,
  SnapshotReason, TestEvent, TestJob, TrackDTO, User, WsMessages, WsType, Zone,
  TimerState, Violation, YellowKind, YlTimer,
} from './types'
import { estimateAmount } from '../lib/tariff'
import { formatClock, formatDateTime, formatKzt } from '../lib/format'
import kk from '../i18n/kk.json'
import ru from '../i18n/ru.json'
import en from '../i18n/en.json'

const MODE = new URLSearchParams(location.search).get('mock') ?? ''
const now = () => Date.now() / 1000

// Deterministic PRNG so the seeded history is the same on every load.
let seed = 20261126
function rnd(): number {
  seed = (seed + 0x6d2b79f5) | 0
  let t = seed
  t = Math.imul(t ^ (t >>> 15), t | 1)
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296
}
const pick = <T>(a: readonly T[]): T => a[Math.floor(rnd() * a.length)]

function delay<T>(fn: () => T, failable = true): Promise<T> {
  const ms = MODE === 'slow' ? 2500 : 120 + Math.random() * 220
  return new Promise((resolve, reject) => {
    setTimeout(() => {
      if (MODE === 'error' && failable) return reject(new ApiError(503, 'Service unavailable (mock error mode)'))
      try {
        resolve(structuredClone(fn()))
      } catch (e) {
        reject(e)
      }
    }, ms)
  })
}

// ---------------------------------------------------------------- world state

interface SimCar {
  track_id: number
  car: SeedCar
  bbox: [number, number, number, number]
  mode: 'parked' | 'driving'
  vx: number
  zoneId: number | null
  stationary_s: number
  frozen: boolean
  exempt: boolean
  leaveAfter: number
  violationId: number | null
  sessionId: number | null
}

interface SnapMeta {
  id: number
  camera_id: number
  ts: number
  reason: SnapshotReason
  track_id: number | null
  car: SeedCar
  zone_id: number | null
  module: ModuleName | 'core'
  bbox: [number, number, number, number]
  passer: boolean
}

const empty = MODE === 'empty'
const seeds = empty ? [] : seedCameras()
const cameras: Camera[] = seeds.map((s) => s.camera)
const scenes = new Map<number, SceneKind>(seeds.map((s) => [s.camera.id, s.scene]))
let zones: Zone[] = empty ? [] : seedZones()
const cars = new Map<number, SimCar[]>()
const violations: Violation[] = []
let violationSeq = 0
const sessions: SessionDTO[] = []
const snaps: SnapMeta[] = []
const categories: Map<string, Category> = empty ? new Map() : seedCategories()
let users: User[] = seedUsers()
let apiKeys: ApiKey[] = [{ id: 1, name: 'Табло интеграциясы', scope: 'read', created_ts: now() - 86400 * 20, last_used_ts: now() - 340 }]
let tariff = seedTariff()
let settings = seedSettings()
let channels = empty ? [] : seedChannels()
let rules = empty ? [] : seedRules()
const alerts: AlertRecord[] = []
let needsSetup = MODE === 'setup'
const trackSeq = new Map<number, number>()
let sessionSeq = 0
let snapSeq = 0
let zoneSeq = 1000
const bootTs = now() - 3 * 3600 - 1280

const zoneById = (id: number | null) => zones.find((z) => z.id === id)
const camZones = (cid: number) => zones.filter((z) => z.camera_id === cid)
const isYellowZone = (z: Zone) => z.kind.startsWith('yellow')

function limitFor(z: Zone): number {
  if (typeof z.params.grace_s === 'number') return z.params.grace_s
  const yl = settings.yl ?? { grace_1_4: 60, limit_1_10: 300, grace_1_17: 30 }
  if (z.kind === 'yellow_1_4') return yl.grace_1_4
  if (z.kind === 'yellow_1_10') return yl.limit_1_10
  return yl.grace_1_17
}

function nextTrack(cid: number): number {
  const n = (trackSeq.get(cid) ?? 40 + cid * 7) + 1
  trackSeq.set(cid, n)
  return n
}

function category(key: string): Category | null {
  return categories.get(key) ?? null
}

function centroid(poly: [number, number][]): [number, number] {
  const n = poly.length
  return [poly.reduce((a, p) => a + p[0], 0) / n, poly.reduce((a, p) => a + p[1], 0) / n]
}

/** A bbox standing in the zone, bottom on the near edge, sized for the perspective. */
function bboxIn(z: Zone, scene: SceneKind, cls: SeedCar['cls'], frac = 0.5): [number, number, number, number] {
  const p = z.polygon
  if (scene === 'lot') {
    const [cx, cy] = centroid(p)
    const w = Math.abs(p[1][0] - p[0][0]) * 0.74
    const h = w * 0.82
    return [cx - w / 2, cy - h / 2 + 10, cx + w / 2, cy + h / 2 + 10]
  }
  const x = p[3][0] + (p[2][0] - p[3][0]) * frac
  const yb = p[3][1] + (p[2][1] - p[3][1]) * frac - 6
  const w = (cls === 'bus' ? 2.3 : 1) * (96 + (yb - 300) * 0.34)
  const h = cls === 'bus' ? w * 0.52 : w * 0.7
  return [x - w / 2, yb - h, x + w / 2, yb]
}

function laneCar(cid: number, dir: 1 | -1, x?: number): SimCar {
  const car = freeCar(cid)
  const yb = dir > 0 ? 590 : 450
  const w = 96 + (yb - 300) * 0.34
  const h = w * 0.7
  const x0 = x ?? (dir > 0 ? -220 : FRAME_W + 220)
  return {
    track_id: nextTrack(cid), car, bbox: [x0, yb - h, x0 + w, yb], mode: 'driving', vx: dir * (110 + rnd() * 90),
    zoneId: null, stationary_s: 0, frozen: false, exempt: false, leaveAfter: 0, violationId: null, sessionId: null,
  }
}

function inUse(): Set<string> {
  const s = new Set<string>()
  for (const list of cars.values()) for (const c of list) s.add(c.car.key)
  return s
}

function freeCar(_cid: number): SeedCar {
  const used = inUse()
  const free = carPool.filter((c) => !used.has(c.key))
  if (!free.length || rnd() < 0.06) {
    return { key: 'anon', cls: 'car', body: pick(['sedan', 'hatchback', 'suv'] as const), colour: pick(['grey', 'white', 'silver'] as const) }
  }
  return pick(free)
}

function parked(cid: number, z: Zone, car: SeedCar, stationary: number, opts: Partial<SimCar> = {}): SimCar {
  return {
    track_id: nextTrack(cid), car, bbox: bboxIn(z, scenes.get(cid)!, car.cls, opts.leaveAfter ? 0.45 : 0.5),
    mode: 'parked', vx: 0, zoneId: z.id, stationary_s: stationary, frozen: false,
    exempt: car.cls === 'bus' || ['taxi', 'route', 'municipal', 'emergency'].includes(category(car.key) ?? ''),
    leaveAfter: 0, violationId: null, sessionId: null, ...opts,
  }
}

function addSnap(camera_id: number, ts: number, reason: SnapshotReason, c: { track_id: number | null; car: SeedCar; bbox: SnapMeta['bbox'] }, zone_id: number | null, module: SnapMeta['module']): number {
  const id = ++snapSeq
  snaps.push({ id, camera_id, ts, reason, track_id: c.track_id, car: c.car, zone_id, module, bbox: c.bbox, passer: rnd() < 0.5 })
  return id
}

function makeViolation(cid: number, z: Zone, c: Pick<SimCar, 'track_id' | 'car' | 'bbox'>, started: number, flagged: number, status: Violation['status'] = 'pending', ended: number | null = null, reason: string | null = null): Violation {
  const s1 = addSnap(cid, started, 'violation_start', c, z.id, 'yellow_line')
  const s2 = addSnap(cid, flagged, 'violation', c, z.id, 'yellow_line')
  const mrp = 5
  const plate = c.car.key !== 'anon' ? c.car.key : null
  const v: Violation = {
    id: ++violationSeq, camera_id: cid, zone_id: z.id, zone_kind: z.kind as YellowKind, zone_label: z.label,
    track_id: c.track_id, plate, plate_conf: plate ? 0.9 : null,
    repeat: !!plate && violations.some((x) => x.plate === plate && x.status !== 'rejected'),
    cls: c.car.cls, body: c.car.body, colour: c.car.colour, started_ts: started, flagged_ts: flagged, ended_ts: ended,
    duration_s: (ended ?? flagged) - started, status, reject_reason: reason, category: category(c.car.key), fine_mrp: mrp,
    fine_kzt: mrp * settings.mrp_kzt, snapshot_ids: [s1, s2],
  }
  violations.push(v)
  return v
}

function openSession(cid: number, z: Zone, c: SimCar, entry: number): SessionDTO {
  const snap = addSnap(cid, entry, 'space_occupied', c, z.id, 'parking')
  const s: SessionDTO = {
    id: ++sessionSeq,
    cls: c.car.cls, body: c.car.body, colour: c.car.colour, space_zone_id: z.id, space_label: z.label, camera_id: cid,
    entry_ts: entry, exit_ts: null, duration_s: 0, state: 'grace', category: category(c.car.key), amount_kzt: 0,
    entry_snapshot_id: snap, exit_snapshot_id: null,
    space_snapshot_id: snap, track_id: c.track_id, closed_by: null,
  }
  refreshSession(s, entry)
  sessions.push(s)
  c.sessionId = s.id
  return s
}

function refreshSession(s: SessionDTO, t: number): void {
  const end = s.exit_ts ?? t
  s.duration_s = Math.max(0, end - s.entry_ts)
  s.amount_kzt = estimateAmount(tariff, s.entry_ts, end, s.category)
  if (s.exit_ts) s.state = 'closed'
  else s.state = s.duration_s > tariff.grace_min * 60 ? 'billable' : 'grace'
}

function closeSession(s: SessionDTO, t: number, c?: { track_id: number; car: SeedCar; bbox: SnapMeta['bbox'] }, by = 'space'): void {
  s.exit_ts = t
  s.closed_by = by
  if (c) s.exit_snapshot_id = addSnap(s.camera_id, t, 'space_freed', c, s.space_zone_id, 'parking')
  refreshSession(s, t)
}

// ---------------------------------------------------------------- seeding

function seedWorld(): void {
  if (empty) return
  const t = now()
  const zs = (cid: number, kind?: Zone['kind']) => camZones(cid).filter((z) => !kind || z.kind === kind)
  const pool = (p: string) => carPool.find((c) => c.key === p)!
  const fake = (z: Zone, car: SeedCar) => ({ track_id: 1000 + Math.floor(rnd() * 8000), car, bbox: bboxIn(z, scenes.get(z.camera_id)!, car.cls, 0.3 + rnd() * 0.4) })

  // Yellow Line: an old confirmed case, three days of decided violations, then today's queue.
  const z110 = zs(1, 'yellow_1_10')[0]
  const z14 = zs(1, 'yellow_1_4')[0]
  const z117 = zs(2, 'yellow_1_17')[0]
  const z2_14 = zs(2, 'yellow_1_4')[0]
  const z3_110 = zs(3, 'yellow_1_10')[0]
  const z6 = zs(6, 'yellow_1_4')[0]
  const yz = [z14, z110, z117, z2_14, z3_110, z6]
  makeViolation(1, z110, fake(z110, pool('777KZA01')), t - 120 * 86400, t - 120 * 86400 + 312, 'confirmed', t - 120 * 86400 + 700)
  const reasons = ['passengers', 'loading', 'forced_stop', 'false_detection']
  const queueCars = new Set(['630BEX20', '114MMX20', '777KZA01', '045HMA20'])
  for (let i = 0; i < 16; i++) {
    const z = pick(yz)
    const car = pick(carPool.filter((c) => c.cls === 'car' && !queueCars.has(c.key)))
    const flagged = t - 3 * 86400 + i * (3 * 86400 / 18) + rnd() * 1800
    const started = flagged - limitFor(z) - rnd() * 20
    const rejected = rnd() < 0.25
    makeViolation(z.camera_id, z, fake(z, car), started, flagged, rejected ? 'rejected' : 'confirmed', flagged + 60 + rnd() * 900, rejected ? pick(reasons) : null)
  }
  const queue: [Zone, SeedCar, number][] = [
    [z3_110, pool('630BEX20'), 3400],
    [z6, pool('114MMX20'), 2700],
    [z117, { key: 'anon', cls: 'car', body: 'hatchback', colour: 'grey' }, 1500],
    [z110, pool('777KZA01'), 900],
    [z14, pool('045HMA20'), 480],
  ]
  for (const [z, car, ago] of queue) {
    const flagged = t - ago
    makeViolation(z.camera_id, z, fake(z, car), flagged - limitFor(z) - 7, flagged, 'pending', flagged + 140 + rnd() * 200)
  }

  // Closed parking sessions over today and yesterday.
  const spaces = zones.filter((z) => z.kind === 'space')
  for (let i = 0; i < 46; i++) {
    const z = pick(spaces)
    const car = pick(carPool)
    const entry = t - 30 * 3600 + i * (28 * 3600 / 46) + rnd() * 900
    const dur = rnd() < 0.3 ? 120 + rnd() * 700 : 1200 + rnd() * 3 * 3600
    if (entry + dur > t - 300) continue
    const c = { track_id: 2000 + i, car, bbox: bboxIn(z, scenes.get(z.camera_id)!, car.cls) } as SimCar
    const s = openSession(z.camera_id, z, c, entry)
    closeSession(s, entry + dur, c)
  }

  // Live scene: who is standing where right now.
  const put = (cid: number, list: SimCar[]) => cars.set(cid, list)

  put(1, [
    parked(1, z14, pool('123ABC02'), 47),
    parked(1, z110, pool('777KZA01'), 284, { leaveAfter: 0 }),
    laneCar(1, 1, 300), laneCar(1, -1, 900),
  ])
  const busCar = parked(2, z117, bus, 38, { exempt: true })
  busCar.bbox = bboxIn(z117, 'busstop', 'bus', 0.32)
  const naCar = parked(2, z117, { key: 'anon', cls: 'car', body: 'sedan', colour: 'silver' }, 21)
  naCar.bbox = bboxIn(z117, 'busstop', 'car', 0.78)
  const paused = parked(2, z2_14, pool('387CXP20'), 41, { frozen: true })
  put(2, [busCar, naCar, paused, laneCar(2, -1, 600)])
  const c3 = [parked(3, z3_110, pool('512HKM20'), 133), laneCar(3, 1, 120)]
  const sp3 = zs(3, 'space')
  const occ3: [number, string, number][] = [[0, '419ATK20', 46 * 60], [2, '909XZA20', 6 * 60 + 12], [3, 'anon', 22 * 60]]
  for (const [i, key, ago] of occ3) {
    const car = key === 'anon' ? { key: 'anon', cls: 'car' as const, body: 'crossover' as const, colour: 'white' as const } : pool(key)
    const c = parked(3, sp3[i], car, ago)
    openSession(3, sp3[i], c, t - ago)
    c3.push(c)
  }
  put(3, c3)

  const sp4 = zs(4, 'space')
  const c4: SimCar[] = []
  const occ4: [number, string, number][] = [
    [0, '256DPE20', 5 * 3600], [1, '318ABT20', 2 * 3600 + 600], [2, '471BZT20', 74 * 60], [4, '218KTP20', 13 * 60 + 40],
    [5, '901AOK20', 3 * 3600], [7, '552TTA20', 40 * 60], [8, '137OPA20', 6 * 3600], [9, '688EHH20', 95 * 60],
    [11, '760KEA03', 25 * 60], [12, '095KMA20', 4 * 60], [14, '208POM20', 15 * 60 + 20],
  ]
  for (const [i, key, ago] of occ4) {
    const c = parked(4, sp4[i], pool(key), ago)
    openSession(4, sp4[i], c, t - ago)
    c4.push(c)
  }
  put(4, c4)

  // Lot 5 lost its camera; its open sessions keep running from the last frame.
  const sp5 = zs(5, 'space')
  const occ5: [number, string, number][] = [[1, '842XCA20', 3 * 3600 + 900], [3, '333TAX20', 52 * 60]]
  const c5: SimCar[] = []
  for (const [i, key, ago] of occ5) {
    const c = parked(5, sp5[i], pool(key), ago)
    openSession(5, sp5[i], c, t - ago)
    c5.push(c)
  }
  put(5, c5)
  put(6, [])

  // Zone entries and gate crossings fill the rest of the photo history.
  for (let i = 0; i < 70; i++) {
    const z = pick(zones.filter((zz) => zz.kind !== 'boundary' && zz.kind !== 'gate'))
    const car = pick(carPool)
    const ts = t - rnd() * 2 * 86400
    const reason: SnapshotReason = z.kind === 'space' ? pick(['space_occupied', 'space_freed'] as const) : pick(['zone_enter', 'zone_exit'] as const)
    addSnap(z.camera_id, ts, reason, fake(z, car), z.id, z.kind === 'space' ? 'parking' : 'yellow_line')
  }
  const gate = zs(4, 'gate')[0]
  for (let i = 0; i < 12; i++) {
    const car = pick(carPool)
    addSnap(4, t - rnd() * 86400, pick(['gate_in', 'gate_out'] as const), { track_id: 3000 + i, car, bbox: [1100, 330, 1260, 460] }, gate.id, 'parking')
  }
  snaps.sort((a, b) => a.ts - b.ts)

  // Alert history
  const types: AlertRecord['event_type'][] = ['violation_candidate', 'violation_candidate', 'camera_offline', 'lot_almost_full']
  for (let i = 0; i < 18; i++) {
    const et = pick(types)
    const failed = i === 3 || i === 11
    alerts.push({
      id: i + 1, ts: t - i * 2400 - rnd() * 600, event_type: et, channel_id: et === 'lot_almost_full' ? 3 : 1,
      status: failed ? 'failed' : 'sent', message: alertText(et), error: failed ? 'Telegram API: 429 Too Many Requests' : null,
    })
  }
}

function alertText(et: AlertRecord['event_type']): string {
  switch (et) {
    case 'violation_candidate': return `1.10 · ${Math.round((300 + rnd() * 90) / 60)} min`
    case 'camera_offline': return 'Желтоқсан көш. / Сейфуллин: No route to host'
    case 'lot_almost_full': return 'Әкімдік алдындағы тұрақ: 15/16'
  }
}

seedWorld()

// ---------------------------------------------------------------- simulation

const sockets = new Set<MockSocket>()
function broadcast<K extends WsType>(type: K, data: WsMessages[K]): void {
  for (const s of sockets) s.emit(type, data)
}

const pendingArrivals: { cid: number; zoneId: number; at: number }[] = []
let tickNo = 0
let last = now()
const attempts = new Map<number, number>([[5, 3]])

function emitEvent(type: string, cid: number, module: string, c: SimCar | null, zone: Zone | null, data: Record<string, unknown> = {}, snapshot_ids: number[] = []): void {
  const ev: EventDTO = {
    type, camera_id: cid, ts: now(), module, zone_id: zone?.id ?? null, track_id: c?.track_id ?? null,
    cls: c?.car.cls, body: c?.car.body, colour: c?.car.colour, data, snapshot_ids,
  }
  broadcast('event', ev)
}

function live(cid: number): boolean {
  const cam = cameras.find((c) => c.id === cid)
  return !!cam && cam.enabled && cam.health.state === 'online'
}

function trackDTO(cid: number, c: SimCar): TrackDTO {
  return {
    camera_id: cid, track_id: c.track_id, bbox: c.bbox, cls: c.car.cls, body: c.car.body, colour: c.car.colour,
    plate: c.car.key, plate_conf: 0.94,
    speed: Math.abs(c.vx), stationary_s: c.stationary_s, zone_ids: c.zoneId ? [c.zoneId] : [],
  }
}

function timers(cid: number): YlTimer[] {
  const out: YlTimer[] = []
  for (const c of cars.get(cid) ?? []) {
    const z = zoneById(c.zoneId)
    if (!z || !isYellowZone(z) || c.exempt || c.mode !== 'parked') continue
    const limit = limitFor(z)
    const state: TimerState = c.violationId ? 'violation' : c.frozen ? 'paused' : 'counting'
    out.push({ zone_id: z.id, track_id: c.track_id, elapsed_s: c.stationary_s, limit_s: limit, state })
  }
  return out
}

function tick(): void {
  const t = now()
  const dt = Math.min(1, t - last)
  last = t
  tickNo++
  for (const cam of cameras) {
    const cid = cam.id
    const list = cars.get(cid)
    if (!list || !live(cid)) continue
    const scene = scenes.get(cid)!
    for (let i = list.length - 1; i >= 0; i--) {
      const c = list[i]
      if (c.mode === 'driving') {
        c.bbox[0] += c.vx * dt
        c.bbox[2] += c.vx * dt
        if (c.bbox[0] > FRAME_W + 260 || c.bbox[2] < -260) {
          if (scene === 'lot') list.splice(i, 1)
          else list[i] = laneCar(cid, c.vx > 0 ? 1 : -1)
        }
        continue
      }
      if (!c.frozen) c.stationary_s += dt
      const z = zoneById(c.zoneId)
      if (!z) continue
      if (isYellowZone(z) && !c.exempt) {
        const limit = limitFor(z)
        if (!c.violationId && c.stationary_s >= limit) {
          const v = makeViolation(cid, z, c, t - c.stationary_s, t)
          c.violationId = v.id
          c.leaveAfter = limit + 70 + rnd() * 80
          emitEvent('violation_candidate', cid, 'yellow_line', c, z, {
            violation_id: v.id, zone_kind: z.kind, zone_label: z.label, limit_s: limit, elapsed_s: c.stationary_s,
            repeat: v.repeat, fine_mrp: v.fine_mrp, fine_kzt: v.fine_kzt, plate: v.plate, plate_conf: v.plate_conf,
          }, v.snapshot_ids)
          alerts.unshift({ id: alerts.length + 1, ts: t, event_type: 'violation_candidate', channel_id: 1, status: 'sent', message: `${z.label} · ${c.car.key}`, error: null })
        }
        if (c.violationId && c.stationary_s >= c.leaveAfter) {
          const v = violations.find((x) => x.id === c.violationId)
          if (v) {
            v.ended_ts = t
            v.duration_s = t - v.started_ts
          }
          addSnap(cid, t, 'zone_exit', c, z.id, 'yellow_line')
          emitEvent('zone_exit', cid, 'yellow_line', c, z)
          depart(c, scene)
          pendingArrivals.push({ cid, zoneId: z.id, at: t + 6 + rnd() * 14 })
        }
      }
      if (c.frozen && rnd() < dt / 25) c.frozen = false
    }

    // Parking turnover: someone leaves, someone arrives.
    const spaces = camZones(cid).filter((z) => z.kind === 'space')
    if (spaces.length && rnd() < dt / 35) {
      const leaving = list.filter((c) => c.sessionId && c.stationary_s > 240)
      if (leaving.length) {
        const c = pick(leaving)
        const s = sessions.find((x) => x.id === c.sessionId)
        if (s) {
          closeSession(s, t, c)
          emitEvent('session_close', cid, 'parking', c, zoneById(c.zoneId) ?? null, { session_id: s.id, amount_kzt: s.amount_kzt }, [s.exit_snapshot_id!])
        }
        depart(c, scene)
        if (scene === 'lot') list.splice(list.indexOf(c), 1)
      }
    }
    if (spaces.length && rnd() < dt / 28) {
      const taken = new Set(list.filter((c) => c.mode === 'parked').map((c) => c.zoneId))
      const free = spaces.filter((z) => !taken.has(z.id))
      if (free.length) arrive(cid, pick(free))
    }
  }
  for (let i = pendingArrivals.length - 1; i >= 0; i--) {
    const a = pendingArrivals[i]
    if (a.at > t) continue
    pendingArrivals.splice(i, 1)
    const z = zoneById(a.zoneId)
    if (z && live(a.cid)) arrive(a.cid, z)
  }

  for (const cam of cameras) {
    if (!live(cam.id)) continue
    const list = cars.get(cam.id) ?? []
    broadcast('tracks', { camera_id: cam.id, ts: t, tracks: list.map((c) => trackDTO(cam.id, c)) })
    if (cam.modules.includes('yellow_line')) broadcast('yl_timers', { camera_id: cam.id, items: timers(cam.id) })
  }
  if (tickNo % 4 === 0) {
    const open = sessions.filter((s) => !s.exit_ts || t - s.exit_ts < 900)
    for (const s of open) refreshSession(s, t)
    broadcast('pk_sessions', { items: open })
    for (const cam of cameras) {
      if (cam.health.state === 'online') {
        cam.health.fps = Math.max(1, Math.round((cam.fps_cap - 0.4 + Math.random() * 0.4) * 10) / 10)
        cam.health.latency_ms = Math.round(cam.health.latency_ms * 0.8 + (90 + Math.random() * 90) * 0.2)
        cam.health.last_frame_ts = t
      }
      broadcast('camera_health', { camera_id: cam.id, health: cam.health })
    }
  }
  if (tickNo % 40 === 0) {
    for (const [cid, n] of attempts) {
      const cam = cameras.find((c) => c.id === cid)
      if (cam && cam.health.state === 'connecting') {
        attempts.set(cid, n + 1)
        cam.health.error = `RTSP timeout, attempt ${n + 1}`
      }
    }
  }
}

function depart(c: SimCar, scene: SceneKind): void {
  c.mode = 'driving'
  c.zoneId = null
  c.violationId = null
  c.sessionId = null
  c.stationary_s = 0
  c.frozen = false
  c.vx = scene === 'lot' ? 160 : 140
}

function arrive(cid: number, z: Zone): void {
  const list = cars.get(cid)
  if (!list) return
  const car = freeCar(cid)
  const c = parked(cid, z, car, 0)
  list.push(c)
  addSnap(cid, now(), z.kind === 'space' ? 'space_occupied' : 'zone_enter', c, z.id, z.kind === 'space' ? 'parking' : 'yellow_line')
  if (z.kind === 'space') {
    const s = openSession(cid, z, c, now())
    emitEvent('session_open', cid, 'parking', c, z, { session_id: s.id }, [s.entry_snapshot_id!])
  } else {
    emitEvent('zone_enter', cid, 'yellow_line', c, z)
  }
}

let ticker: number | undefined
function ensureTicker(): void {
  if (ticker === undefined) ticker = window.setInterval(tick, 250)
}

class MockSocket extends Emitter implements LiveSocket {
  status = ref<'connecting' | 'open' | 'closed'>('connecting')
  constructor() {
    super()
    sockets.add(this)
    ensureTicker()
    setTimeout(() => (this.status.value = 'open'), 300)
  }
  close(): void {
    sockets.delete(this)
    this.status.value = 'closed'
  }
}

// ---------------------------------------------------------------- images and documents

function sceneCars(m: SnapMeta): SceneCar[] {
  const out: SceneCar[] = [{ bbox: m.bbox, cls: m.car.cls, colour: m.car.colour }]
  if (m.passer && scenes.get(m.camera_id) !== 'lot') {
    const x = 200 + ((m.id * 137) % 800)
    out.push({ bbox: [x, 360, x + 150, 450], cls: 'car', colour: (['white', 'black', 'silver', 'red'] as const)[m.id % 4] })
  }
  return out
}

function photo(id: number, kind: 'frame' | 'car'): string {
  const m = snaps.find((s) => s.id === id)
  if (!m) return sceneFirstFrame()
  if (kind === 'car') return carStill(String(id), m.car.cls, m.car.colour)
  return frameStill(String(id), m.camera_id, scenes.get(m.camera_id) ?? 'street', camZones(m.camera_id), sceneCars(m), m.ts, zoneById(m.zone_id))
}

function snapshotDTO(m: SnapMeta): Snapshot {
  return {
    id: m.id, camera_id: m.camera_id, ts: m.ts, reason: m.reason, track_id: m.track_id,
    cls: m.car.cls, body: m.car.body, colour: m.car.colour, zone_id: m.zone_id, module: m.module,
    frame_url: `mock:${m.id}/frame`, car_url: `mock:${m.id}/car`,
  }
}

type Dict = { [k: string]: string | Dict }
const dicts: Record<Lang, Dict> = { kk: kk as Dict, ru: ru as Dict, en: en as Dict }
function tr(lang: Lang, key: string): string {
  let node: string | Dict | undefined = dicts[lang]
  for (const part of key.split('.')) node = typeof node === 'object' ? node[part] : undefined
  return typeof node === 'string' ? node : key
}

function escapeHtml(s: string): string {
  return s.replace(/[&<>"]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[ch]!)
}

function documentUrl(title: string, rows: [string, string][], images: string[]): string {
  const body = `<!doctype html><meta charset="utf-8"><title>${escapeHtml(title)}</title>
<style>body{font:14px system-ui,sans-serif;margin:32px;color:#1d1b18}h1{font-size:18px}table{border-collapse:collapse;margin:16px 0}
td{padding:4px 16px 4px 0;vertical-align:top}td:first-child{color:#6b665e}img{width:48%;margin:0 1% 8px 0;border:1px solid #ccc}
.note{color:#6b665e;font-size:12px;margin-top:24px}</style>
<h1>${escapeHtml(title)}</h1><table>${rows.map(([k, v]) => `<tr><td>${escapeHtml(k)}</td><td>${escapeHtml(v)}</td></tr>`).join('')}</table>
${images.map((src) => `<img src="${src}">`).join('')}
<p class="note">Mock document. The real server returns a PDF at this link.</p>`
  return URL.createObjectURL(new Blob([body], { type: 'text/html' }))
}

function csvUrl(header: string[], rows: (string | number)[][]): string {
  const esc = (v: string | number) => (/[",;\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v))
  const text = [header, ...rows].map((r) => r.map(esc).join(',')).join('\n')
  return URL.createObjectURL(new Blob(['﻿' + text], { type: 'text/csv' }))
}

function describe(lang: Lang, x: { cls: string; body: string; colour: string }): string {
  return [tr(lang, `enum.cls.${x.cls}`), x.body !== 'unknown' ? tr(lang, `enum.body.${x.body}`) : '', tr(lang, `enum.colour.${x.colour}`)].filter(Boolean).join(' · ')
}

// ---------------------------------------------------------------- testing jobs

interface MockJob {
  id: string
  videoUrl: string
  firstFrame: string
  duration: number
  modules: ModuleName[]
  speedup: number
  zones: Zone[]
  state: TestJob['state']
  progress: number
  events: TestEvent[]
}
const jobs = new Map<string, MockJob>()

function probeVideo(url: string): Promise<{ frame: string; duration: number }> {
  return new Promise((resolve) => {
    const v = document.createElement('video')
    v.muted = true
    v.preload = 'auto'
    v.src = url
    const fallback = () => resolve({ frame: sceneFirstFrame(), duration: 90 })
    const timer = setTimeout(fallback, 5000)
    v.onloadeddata = () => {
      v.currentTime = Math.min(0.1, v.duration || 0)
    }
    v.onseeked = () => {
      clearTimeout(timer)
      try {
        const c = document.createElement('canvas')
        c.width = v.videoWidth || FRAME_W
        c.height = v.videoHeight || FRAME_H
        c.getContext('2d')!.drawImage(v, 0, 0, c.width, c.height)
        resolve({ frame: c.toDataURL('image/jpeg', 0.85), duration: Number.isFinite(v.duration) ? v.duration : 90 })
      } catch {
        fallback()
      }
    }
    v.onerror = () => {
      clearTimeout(timer)
      fallback()
    }
  })
}

function jobEventsFor(j: MockJob): TestEvent[] {
  const out: TestEvent[] = []
  const sp = j.zones.filter((z) => z.kind === 'space')
  const D = j.duration
  let track = 1
  const ev = (video_t: number, type: string, module: string, z: Zone | null, car: SeedCar, data: Record<string, unknown> = {}) => {
    if (video_t > D) return
    out.push({
      type, video_t, ts: video_t * j.speedup, camera_id: 0, module, zone_id: z?.id ?? null, track_id: track,
      cls: car.cls, body: car.body, colour: car.colour, data,
    })
  }
  if (j.modules.includes('yellow_line')) {
    j.zones.filter(isYellowZone).forEach((z, i) => {
      const car = carPool[(i * 3) % carPool.length]
      const enter = 3 + i * 5
      const limit = limitFor(z)
      ev(enter, 'zone_enter', 'yellow_line', z, car)
      ev(enter + 2, 'stationary', 'yellow_line', z, car)
      ev(enter + 2 + limit / j.speedup, 'violation_candidate', 'yellow_line', z, car, {
        zone_kind: z.kind, zone_label: z.label, limit_s: limit, elapsed_s: limit, fine_mrp: 5, fine_kzt: 5 * settings.mrp_kzt, plate: car.key,
      })
      ev(enter + 2 + limit / j.speedup + 8, 'zone_exit', 'yellow_line', z, car)
      track++
    })
  }
  if (j.modules.includes('parking')) {
    sp.forEach((z, i) => {
      const car = carPool[(i * 5 + 2) % carPool.length]
      const occ = 4 + i * 6
      ev(occ, 'space_occupied', 'parking', z, car)
      ev(occ + 1, 'session_open', 'parking', z, car)
      const stay = (i % 2 ? 1500 : 700) / j.speedup
      const amount = estimateAmount(tariff, 0, stay * j.speedup)
      ev(occ + stay, 'session_close', 'parking', z, car, { amount_kzt: amount, duration_s: stay * j.speedup })
      ev(occ + stay + 1, 'space_freed', 'parking', z, car)
      track++
    })
  }
  return out.sort((a, b) => a.video_t - b.video_t)
}

// ---------------------------------------------------------------- the API

export const mockApi: Api = {
  mocked: true,
  // The in-browser demo contains simulated data and opens without credentials.
  localLogin: () => delay(() => {
    const user = users.find(u => u.role === 'admin') ?? users[0]
    if (!user) throw new ApiError(401, 'no demo user')
    return { token: `mock-${user.id}-${Date.now()}`, user }
  }, false),

  setupStatus: () => delay(() => ({ needs_setup: needsSetup }), false),
  setup: (b) => delay(() => {
    needsSetup = false
    users = [{ id: 1, username: b.username, role: 'admin', language: b.language }]
    settings.modules_enabled = b.modules
    settings.language_default = b.language
  }, false),
  login: (username, password) => delay(() => {
    if (!password || password === 'wrong') throw new ApiError(401, 'invalid credentials')
    const user = users.find((u) => u.username === username) ?? { id: 99, username, role: 'admin' as const, language: settings.language_default }
    return { token: `mock-${user.id}-${Date.now()}`, user }
  }, false),
  updateMe: () => delay(() => undefined, false),

  listUsers: () => delay(() => users),
  createUser: (b) => delay(() => {
    if (users.some((u) => u.username === b.username)) throw new ApiError(409, 'username taken')
    const u: User = { id: Math.max(0, ...users.map((x) => x.id)) + 1, username: b.username, role: b.role, language: b.language }
    users.push(u)
    return u
  }),
  updateUser: (id, b) => delay(() => {
    const u = users.find((x) => x.id === id)!
    Object.assign(u, { role: b.role ?? u.role, language: b.language ?? u.language })
    return u
  }),
  deleteUser: (id) => delay(() => void (users = users.filter((u) => u.id !== id))),
  listApiKeys: () => delay(() => apiKeys),
  createApiKey: (b) => delay(() => {
    const k: ApiKey = { id: Math.max(0, ...apiKeys.map((x) => x.id)) + 1, ...b, created_ts: now(), last_used_ts: null }
    apiKeys.push(k)
    return { ...k, key: `ck_${Array.from(crypto.getRandomValues(new Uint8Array(16)), (x) => x.toString(16).padStart(2, '0')).join('')}` }
  }),
  deleteApiKey: (id) => delay(() => void (apiKeys = apiKeys.filter((k) => k.id !== id))),

  listCameras: () => delay(() => cameras),
  createCamera: (b) => delay(() => {
    const cam: Camera = { ...b, id: Math.max(0, ...cameras.map((c) => c.id)) + 1, health: { state: 'online', fps: b.fps_cap, latency_ms: 140, last_frame_ts: now(), error: null } }
    cameras.push(cam)
    scenes.set(cam.id, cam.modules.includes('yellow_line') ? 'street' : 'lot')
    cars.set(cam.id, scenes.get(cam.id) === 'lot' ? [] : [laneCar(cam.id, 1, 200)])
    return cam
  }),
  updateCamera: (id, b) => delay(() => {
    const cam = cameras.find((c) => c.id === id)
    if (!cam) throw new ApiError(404, 'camera not found')
    Object.assign(cam, b)
    if (b.enabled === false) cam.health = { ...cam.health, state: 'disabled', fps: 0 }
    if (b.enabled === true && cam.health.state === 'disabled') cam.health = { ...cam.health, state: 'online', error: null }
    return cam
  }),
  deleteCamera: (id) => delay(() => {
    const i = cameras.findIndex((c) => c.id === id)
    if (i >= 0) cameras.splice(i, 1)
    zones = zones.filter((z) => z.camera_id !== id)
    cars.delete(id)
  }),
  testCamera: (b: CameraInput) => delay(() => {
    if (!b.url || /0\.0\.0\.0|fail|10\.99\./.test(b.url)) return { ok: false, error: 'Connection timed out after 5 s (no RTSP DESCRIBE reply)' }
    if (b.password === 'wrong') return { ok: false, error: '401 Unauthorized: check the username and password' }
    const c = document.createElement('canvas')
    c.width = 960
    c.height = 540
    paintScene(c.getContext('2d')!, 90, 'street', [], [{ bbox: [300, 520, 520, 650], cls: 'car', colour: 'white' }], now())
    return { ok: true, width: 1920, height: 1080, snapshot_b64: c.toDataURL('image/jpeg', 0.8).split(',')[1] }
  }, false),
  uploadCameraVideo: (file: File) => delay(() => ({
    path: `/data/videos/mock_${file.name}`, filename: file.name, size: file.size, width: 1280, height: 720, duration_s: 60,
  }), false),
  presets: () => delay(() => presets, false),
  discover: () => new Promise((resolve) => setTimeout(() => resolve([
    { ip: '192.168.1.64', xaddr: 'http://192.168.1.64/onvif/device_service', manufacturer: 'Hikvision', model: 'DS-2CD2043G2-I' },
    { ip: '192.168.1.108', xaddr: 'http://192.168.1.108/onvif/device_service', manufacturer: 'Dahua', model: 'IPC-HFW2431S-S' },
    { ip: '192.168.1.120', xaddr: 'http://192.168.1.120:8000/onvif/device_service', manufacturer: 'Uniview', model: 'IPC2124LB-SF28KM' },
  ]), MODE === 'empty' ? 3000 : 2600)),
  groups: () => delay(() => {
    const m = new Map<string, number[]>()
    for (const c of cameras) m.set(c.group, [...(m.get(c.group) ?? []), c.id])
    return [...m].map(([name, camera_ids]) => ({ name, camera_ids }))
  }),
  snapshotUrl: (id) => {
    const list = cars.get(id) ?? []
    return frameStill(`snap-${id}`, id, scenes.get(id) ?? 'street', camZones(id), list.filter((c) => c.mode === 'parked').map((c) => ({ bbox: c.bbox, cls: c.car.cls, colour: c.car.colour })), now(), undefined, FRAME_W, FRAME_H, false)
  },
  frameSource: (id) => ({
    kind: 'canvas', width: FRAME_W, height: FRAME_H,
    paint: (ctx, t) => {
      const list = cars.get(id) ?? []
      paintScene(ctx, id, scenes.get(id) ?? 'street', camZones(id), list.map((c) => ({ bbox: c.bbox, cls: c.car.cls, colour: c.car.colour })), t)
    },
  }),

  getZones: (id) => delay(() => camZones(id)),
  putZones: (id, list) => delay(() => {
    const kept = list.map((z) => ({ ...z, camera_id: id, id: z.id > 0 && z.id < 1e9 ? z.id : ++zoneSeq }))
    zones = [...zones.filter((z) => z.camera_id !== id), ...kept]
    return kept
  }),
  autoZones: () => delay(() => {
    // a row of six spaces across the middle of the 1280x720 mock frame, plus its boundary
    const spaces: AutoZoneProposal[] = Array.from({ length: 6 }, (_, i) => {
      const x = 180 + i * 150
      return { kind: 'space', label: `A-0${i + 1}`, polygon: [[x, 380], [x + 140, 380], [x + 150, 470], [x + 10, 470]], confidence: i % 3 ? 0.9 : 0.6, source: i % 3 ? 'car' : 'gap', row: 'A' }
    })
    const boundary: AutoZoneProposal = { kind: 'boundary', label: 'Auto', polygon: [[160, 360], [1120, 360], [1140, 490], [170, 490]], confidence: 1, source: 'hull', row: '' }
    return { zones: [...spaces, boundary], reason: null, stats: {}, width: 1280, height: 720 }
  }),
  divideRow: (_id, polygon, count) => delay(() => {
    const q = polygon.slice(0, 4)
    const len = (a: number[], b: number[]) => Math.hypot(a[0] - b[0], a[1] - b[1])
    const [a, b, c, d] = len(q[0], q[1]) + len(q[2], q[3]) >= len(q[1], q[2]) + len(q[3], q[0]) ? q : [q[1], q[2], q[3], q[0]]
    const n = count ?? Math.max(1, Math.round((len(a, b) + len(d, c)) / 2 / (0.5 * (len(a, d) + len(b, c)) / 2)))
    const lerp = (p: number[], r: number[], t: number): [number, number] => [p[0] + (r[0] - p[0]) * t, p[1] + (r[1] - p[1]) * t]
    const spaces = Array.from({ length: n }, (_, i) => [lerp(a, b, i / n), lerp(a, b, (i + 1) / n), lerp(d, c, (i + 1) / n), lerp(d, c, i / n)])
    return { spaces, count: n, pitch_source: count ? 'given' : 'default' }
  }),
  copyZones: (id, to) => delay(() => {
    const copies = camZones(id).map((z) => ({ ...structuredClone(z), id: ++zoneSeq, camera_id: to }))
    zones = [...zones.filter((z) => z.camera_id !== to), ...copies]
  }),

  live: () => delay(() => ({
    cameras: cameras.map((c) => ({ id: c.id, health: c.health, tracks: live(c.id) ? (cars.get(c.id) ?? []).map((x) => trackDTO(c.id, x)) : [] })),
    modules: {
      yellow_line: { timers: cameras.flatMap((c) => timers(c.id).map((x) => ({ ...x, camera_id: c.id }))) },
      parking: { sessions: sessions.filter((s) => !s.exit_ts) },
    },
  })),
  socket: () => new MockSocket(),

  history: (q) => delay(() => {
    let items = snaps.filter((s) =>
      (!q.camera_id || s.camera_id === q.camera_id) && (!q.from || s.ts >= q.from) && (!q.to || s.ts <= q.to) &&
      (!q.colour || s.car.colour === q.colour) &&
      (!q.body || s.car.body === q.body) && (!q.zone_id || s.zone_id === q.zone_id) && (!q.module || s.module === q.module) &&
      (!q.reason || s.reason === q.reason))
    items = [...items].sort((a, b) => b.ts - a.ts)
    const off = q.offset ?? 0
    return { items: items.slice(off, off + (q.limit ?? 50)).map(snapshotDTO), total: items.length }
  }),
  timeline: (q) => delay(() => {
    const out: { ts: number; count: number }[] = []
    for (let t = q.from; t < q.to; t += q.bucket) {
      out.push({ ts: t, count: snaps.filter((s) => s.ts >= t && s.ts < t + q.bucket && (!q.camera_id || s.camera_id === q.camera_id)).length })
    }
    return out
  }),
  photoUrl: (id, kind) => photo(id, kind),
  prune: (days) => delay(() => {
    const cut = now() - days * 86400
    const before = snaps.length
    for (let i = snaps.length - 1; i >= 0; i--) if (snaps[i].ts < cut) snaps.splice(i, 1)
    return { deleted: before - snaps.length }
  }),

  violations: (q) => delay(() => {
    const items = violations.filter((v) =>
      (!q.status || v.status === q.status) && (!q.camera_id || v.camera_id === q.camera_id) &&
      (!q.from || v.flagged_ts >= q.from) && (!q.to || v.flagged_ts <= q.to))
      .sort((a, b) => b.flagged_ts - a.flagged_ts)
    return { items: items.slice(q.offset ?? 0, (q.offset ?? 0) + (q.limit ?? 200)), total: items.length }
  }),
  confirmViolation: (id) => delay(() => {
    const v = violations.find((x) => x.id === id)
    if (!v) throw new ApiError(404, 'violation not found')
    v.status = 'confirmed'
    v.reject_reason = null
    return v
  }),
  rejectViolation: (id, reason) => delay(() => {
    const v = violations.find((x) => x.id === id)
    if (!v) throw new ApiError(404, 'violation not found')
    v.status = 'rejected'
    v.reject_reason = reason
    return v
  }),
  setViolationCategory: (id, cat) => delay(() => {
    const v = violations.find((x) => x.id === id)
    if (!v) throw new ApiError(404, 'violation not found')
    v.category = cat || null
    return v
  }),
  evidenceUrl: (id, lang) => {
    const v = violations.find((x) => x.id === id)
    if (!v) return documentUrl('—', [], [])
    const cam = cameras.find((c) => c.id === v.camera_id)
    return documentUrl(`${tr(lang, 'yl.evidence')} #${v.id}`, [
      [tr(lang, 'common.vehicle'), describe(lang, v) + (v.plate ? ` · ${v.plate}` : '')],
      [tr(lang, 'common.camera'), `${cam?.name ?? v.camera_id} · ${cam?.location ?? ''}`],
      [tr(lang, 'yl.zone'), `${tr(lang, `enum.zone.${v.zone_kind}`)} · ${v.zone_label}`],
      [tr(lang, 'yl.started'), formatDateTime(v.started_ts, true)],
      [tr(lang, 'yl.flagged'), formatDateTime(v.flagged_ts, true)],
      [tr(lang, 'yl.duration'), formatClock(v.duration_s)],
      [tr(lang, 'yl.fine_ref'), `${v.fine_mrp} ${tr(lang, 'yl.mrp')} = ${formatKzt(v.fine_kzt)}`],
      [tr(lang, 'common.status'), tr(lang, `enum.vstatus.${v.status}`)],
    ], v.snapshot_ids.map((s) => photo(s, 'frame')).concat([photo(v.snapshot_ids[1], 'car')]))
  },
  violationsExportUrl: (q, lang) => csvUrl(
    ['id', tr(lang, 'common.vehicle'), tr(lang, 'yl.zone'), tr(lang, 'yl.started'), tr(lang, 'yl.duration'), tr(lang, 'yl.fine_ref'), tr(lang, 'common.status')],
    violations.filter((v) => (!q.status || v.status === q.status) && (!q.camera_id || v.camera_id === q.camera_id) &&
      (!q.from || v.flagged_ts >= q.from) && (!q.to || v.flagged_ts <= q.to))
      .map((v) => [v.id, describe(lang, v) + (v.plate ? ` · ${v.plate}` : ''), `${v.zone_kind.replace('yellow_', '').replace('_', '.')} ${v.zone_label}`, formatDateTime(v.started_ts, true), formatClock(v.duration_s), v.fine_kzt, v.status]),
  ),
  ylStats: (q) => delay(() => {
    const vs = violations.filter((v) => v.flagged_ts >= q.from && v.flagged_ts <= q.to)
    const by_zone_kind: Record<string, number> = {}
    const by_hour = new Array(24).fill(0)
    for (const v of vs) {
      by_zone_kind[v.zone_kind] = (by_zone_kind[v.zone_kind] ?? 0) + 1
      by_hour[Number(new Intl.DateTimeFormat('en-GB', { hour: '2-digit', hourCycle: 'h23', timeZone: 'Asia/Almaty' }).format(v.flagged_ts * 1000))]++
    }
    return { by_zone_kind, by_hour, confirmed: vs.filter((v) => v.status === 'confirmed').length, rejected: vs.filter((v) => v.status === 'rejected').length, pending: vs.filter((v) => v.status === 'pending').length }
  }),


  sessions: (q) => delay(() => {
    const t = now()
    sessions.forEach((s) => refreshSession(s, t))
    return sessions.filter((s) =>
      (!q.state || s.state === q.state) && (!q.from || s.entry_ts >= q.from) && (!q.to || s.entry_ts <= q.to) &&
      (!q.camera_id || s.camera_id === q.camera_id) &&
      (!q.space_zone_id || s.space_zone_id === q.space_zone_id))
      .sort((a, b) => b.entry_ts - a.entry_ts).slice(0, q.limit ?? 1000)
  }),
  session: (id) => delay(() => {
    const s = sessions.find((x) => x.id === id)
    if (!s) throw new ApiError(404, 'session not found')
    refreshSession(s, now())
    return s
  }),
  setSessionCategory: (id, cat) => delay(() => {
    const s = sessions.find((x) => x.id === id)
    if (!s) throw new ApiError(404, 'session not found')
    s.category = cat || null
    refreshSession(s, now())
    return s
  }),
  closeSession: (id) => delay(() => {
    const s = sessions.find((x) => x.id === id)!
    const list = cars.get(s.camera_id) ?? []
    const c = list.find((x) => x.sessionId === id)
    closeSession(s, now(), c, 'manual')
    if (c) {
      depart(c, scenes.get(s.camera_id)!)
      if (scenes.get(s.camera_id) === 'lot') list.splice(list.indexOf(c), 1)
    }
    return s
  }),
  receiptUrl: (id, lang) => {
    const s = sessions.find((x) => x.id === id)
    if (!s) return documentUrl('—', [], [])
    const cam = cameras.find((c) => c.id === s.camera_id)
    return documentUrl(`${tr(lang, 'pk.receipt')} #${s.id}`, [
      [tr(lang, 'common.vehicle'), describe(lang, s)],
      [tr(lang, 'pk.space'), `${s.space_label} · ${cam?.name ?? ''}`],
      [tr(lang, 'pk.entry'), formatDateTime(s.entry_ts)],
      [tr(lang, 'pk.exit'), s.exit_ts ? formatDateTime(s.exit_ts) : '—'],
      [tr(lang, 'pk.duration'), formatClock(s.duration_s)],
      [tr(lang, 'pk.amount'), formatKzt(s.amount_kzt)],
    ], [s.entry_snapshot_id, s.exit_snapshot_id].filter((x): x is number => !!x).map((x) => photo(x, 'frame')))
  },
  sessionsExportUrl: (_q, lang) => csvUrl(
    ['id', tr(lang, 'common.vehicle'), tr(lang, 'pk.space'), tr(lang, 'pk.entry'), tr(lang, 'pk.exit'), tr(lang, 'pk.duration'), tr(lang, 'pk.amount')],
    sessions.map((s) => [s.id, describe(lang, s), s.space_label, formatDateTime(s.entry_ts), s.exit_ts ? formatDateTime(s.exit_ts) : '', formatClock(s.duration_s), s.amount_kzt]),
  ),
  occupancy: () => delay(() => {
    const by_camera = cameras.filter((c) => c.modules.includes('parking')).map((c) => {
      const open = sessions.filter((s) => s.camera_id === c.id && !s.exit_ts)
      return {
        camera_id: c.id,
        spaces: camZones(c.id).filter((z) => z.kind === 'space').map((z) => {
          const s = open.find((x) => x.space_zone_id === z.id)
          return { zone_id: z.id, label: z.label, tag: (z.params.tag as 'regular') ?? 'regular', state: s ? ('occupied' as const) : ('free' as const), session_id: s?.id ?? null }
        }),
      }
    })
    const all = by_camera.flatMap((c) => c.spaces)
    const occupied = all.filter((s) => s.state === 'occupied').length
    return { total: all.length, occupied, free: all.length - occupied, by_camera }
  }),
  tariff: () => delay(() => tariff),
  putTariff: (t) => delay(() => (tariff = t)),
  revenue: (q) => delay(() => {
    const out = []
    const step = q.bucket === 'day' ? 86400 : 3600
    for (let t = q.from; t < q.to; t += step) {
      const closed = sessions.filter((s) => s.exit_ts && s.exit_ts >= t && s.exit_ts < t + step)
      if (closed.length || t > now() - 2 * 86400) {
        out.push({ ts: t, amount_kzt: closed.reduce((a, s) => a + s.amount_kzt, 0), sessions: closed.length })
      } else {
        // Before the seeded window: a plausible weekday/weekend pattern.
        const dow = new Date(t * 1000).getUTCDay()
        const base = dow === 0 || dow === 6 ? 26000 : 52000
        const n = Math.round((base / 520) * (0.8 + ((t / 86400) % 7) * 0.06))
        out.push({ ts: t, amount_kzt: Math.round((base * (0.82 + ((t / 86400) % 5) * 0.08)) / 100) * 100, sessions: n })
      }
    }
    return out
  }),

  createJob: async (video, modules, speedup) => {
    const url = URL.createObjectURL(video)
    const { frame, duration } = await probeVideo(url)
    const id = `job-${Date.now().toString(36)}`
    jobs.set(id, { id, videoUrl: url, firstFrame: frame, duration, modules, speedup, zones: [], state: 'uploaded', progress: 0, events: [] })
    return { job_id: id }
  },
  firstFrameUrl: (id) => jobs.get(id)?.firstFrame ?? sceneFirstFrame(),
  putJobZones: (id, list) => delay(() => {
    const j = jobs.get(id)!
    j.zones = list.map((z, i) => ({ ...z, id: z.id > 0 ? z.id : 9000 + i }))
    j.state = 'ready'
  }, false),
  startJob: (id) => delay(() => {
    const j = jobs.get(id)!
    j.state = 'processing'
    j.progress = 0
    ensureTicker()
    const total = Math.max(6, Math.min(14, j.duration / 6))
    const started = now()
    const iv = window.setInterval(() => {
      j.progress = Math.min(1, (now() - started) / total)
      if (j.progress >= 1) {
        j.state = 'done'
        j.events = jobEventsFor(j)
        window.clearInterval(iv)
      }
      broadcast('test_progress', { job_id: id, progress: j.progress, state: j.state })
    }, 400)
  }, false),
  job: (id) => delay(() => {
    const j = jobs.get(id)
    if (!j) throw new ApiError(404, 'job not found')
    return { state: j.state, progress: j.progress, fps: j.state === 'processing' ? 21.4 : 0, events_count: j.events.length || Math.round(j.progress * 14), error: null }
  }, false),
  jobEvents: (id) => delay(() => jobs.get(id)?.events ?? [], false),
  annotatedUrl: (id) => jobs.get(id)?.videoUrl ?? '',
  jobEventsCsvUrl: (id) => csvUrl(['video_t', 'type', 'module', 'zone_id', 'colour', 'body'], (jobs.get(id)?.events ?? []).map((e) => [e.video_t.toFixed(2), e.type, e.module, e.zone_id ?? '', e.colour ?? '', e.body ?? ''])),

  alertChannels: () => delay(() => channels),
  saveAlertChannel: (c) => delay(() => {
    if (c.id) {
      const x = channels.find((y) => y.id === c.id)!
      Object.assign(x, c)
      return x
    }
    const x = { ...c, id: Math.max(0, ...channels.map((y) => y.id)) + 1 }
    channels.push(x)
    return x
  }),
  deleteAlertChannel: (id) => delay(() => {
    channels = channels.filter((c) => c.id !== id)
    rules = rules.map((r) => ({ ...r, channel_ids: r.channel_ids.filter((x) => x !== id) }))
  }),
  testAlertChannel: (id) => new Promise((resolve) => setTimeout(() => {
    const c = channels.find((x) => x.id === id)
    if (c?.type === 'mqtt') resolve({ ok: false, error: `Connection refused: ${c.config.host}:${c.config.port}` })
    else resolve({ ok: true })
  }, 900)),
  alertRules: () => delay(() => rules),
  saveAlertRule: (r) => delay(() => {
    if (r.id) {
      const x = rules.find((y) => y.id === r.id)!
      Object.assign(x, r)
      return x
    }
    const x = { ...r, id: Math.max(0, ...rules.map((y) => y.id)) + 1 }
    rules.push(x)
    return x
  }),
  deleteAlertRule: (id) => delay(() => void (rules = rules.filter((r) => r.id !== id))),
  alertHistory: (limit) => delay(() => alerts.slice(0, limit)),
  retryAlert: (id) => delay(() => {
    const a = alerts.find((x) => x.id === id)!
    a.status = 'sent'
    a.error = null
    return a
  }),

  settings: () => delay(() => settings),
  putSettings: (s) => delay(() => (settings = s)),
  systemHealth: () => delay(() => ({
    cpu_pct: 44 + Math.round(Math.random() * 12), mem_mb: 1380 + Math.round(Math.random() * 60),
    workers: [{ id: 0, busy_pct: 58 + Math.round(Math.random() * 10), infer_ms: 41 }, { id: 1, busy_pct: 51 + Math.round(Math.random() * 10), infer_ms: 44 }],
    cameras: cameras.map((c) => ({ id: c.id, fps: c.health.fps, latency_ms: c.health.latency_ms, state: c.health.state })),
    uptime_s: now() - bootTs,
  })),
  systemLogs: (lines) => delay(() => {
    const out: string[] = []
    const t = now()
    const msgs = [
      'INFO  scheduler  cam=1 fps=7.9 motion=0.41 budget=78%',
      'INFO  workers    batch=4 infer_ms=42 queue=1',
      'WARN  ingest     cam=5 rtsp timeout, retry in 8 s',
      'INFO  yellow     cam=1 zone=1.10 track=52 elapsed=300s -> violation',
      'INFO  parking    cam=4 session 41 open space A-05',
      'ERROR ingest     cam=6 No route to host (10.30.2.26:554)',
      'INFO  alerts     telegram sent: violation_candidate',
      'INFO  parking    cam=3 session 12 closed space B-02',
    ]
    for (let i = 0; i < Math.min(lines, 80); i++) out.push(`${formatDateTime(t - (80 - i) * 37, true)} ${msgs[(i * 7) % msgs.length]}`)
    return out
  }),
}

