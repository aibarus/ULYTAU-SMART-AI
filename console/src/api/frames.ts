// Canvas-drawn stand-ins for camera frames and car crops. Mock only: nothing here
// ships when VITE_MOCK is off. Colours are written as hsl() because they are scene paint, not UI.
import type { Colour, Pt, TrackDTO, VehicleClass, Zone } from './types'
import { formatDate, formatTime } from '../lib/format'

export const FRAME_W = 1280
export const FRAME_H = 720

export type SceneKind = 'street' | 'busstop' | 'lot'

export const PAINT: Record<Colour, string> = {
  white: 'hsl(40 10% 93%)',
  black: 'hsl(220 8% 13%)',
  grey: 'hsl(220 4% 46%)',
  silver: 'hsl(210 6% 72%)',
  red: 'hsl(2 66% 40%)',
  blue: 'hsl(214 58% 36%)',
  green: 'hsl(140 36% 29%)',
  yellow: 'hsl(46 82% 54%)',
  brown: 'hsl(25 38% 29%)',
  beige: 'hsl(38 32% 70%)',
  orange: 'hsl(24 80% 49%)',
  unknown: 'hsl(220 4% 40%)',
}

const MARKING = 'hsl(47 92% 52%)'

function hash(n: number): number {
  let x = (n * 2654435761) >>> 0
  x ^= x >>> 15
  return (x % 1000) / 1000
}

/** Builds and caches the static part of each scene (buildings, asphalt, painted markings). */
const bgCache = new Map<string, HTMLCanvasElement>()

function background(cameraId: number, scene: SceneKind, zones: Zone[]): HTMLCanvasElement {
  const key = `${cameraId}:${scene}:${zones.map((z) => z.kind + z.polygon.join()).join('|')}`
  const hit = bgCache.get(key)
  if (hit) return hit
  const c = document.createElement('canvas')
  c.width = FRAME_W
  c.height = FRAME_H
  const g = c.getContext('2d')!
  if (scene === 'lot') paintLot(g, cameraId, zones)
  else paintStreet(g, cameraId, zones)
  // Sensor noise, baked once.
  const img = g.getImageData(0, 0, FRAME_W, FRAME_H)
  for (let i = 0; i < img.data.length; i += 4) {
    const n = (hash(i + cameraId * 7919) - 0.5) * 14
    img.data[i] += n
    img.data[i + 1] += n
    img.data[i + 2] += n
  }
  g.putImageData(img, 0, 0)
  bgCache.set(key, c)
  return c
}

function paintStreet(g: CanvasRenderingContext2D, cameraId: number, zones: Zone[]): void {
  // Facades
  g.fillStyle = 'hsl(30 8% 62%)'
  g.fillRect(0, 0, FRAME_W, 300)
  let x = -40 + hash(cameraId) * 60
  let i = 0
  while (x < FRAME_W) {
    const w = 180 + hash(cameraId * 31 + i) * 160
    const h = 170 + hash(cameraId * 17 + i) * 120
    const tone = 46 + hash(cameraId * 13 + i) * 24
    g.fillStyle = `hsl(${24 + hash(i) * 20} ${6 + hash(i + 3) * 10}% ${tone}%)`
    g.fillRect(x, 300 - h, w, h)
    g.fillStyle = 'hsl(210 12% 26%)'
    for (let wy = 300 - h + 22; wy < 270; wy += 38) {
      for (let wx = x + 16; wx < x + w - 26; wx += 34) g.fillRect(wx, wy, 18, 22)
    }
    x += w + 6
    i++
  }
  // Far sidewalk, road, near sidewalk
  g.fillStyle = 'hsl(30 5% 66%)'
  g.fillRect(0, 270, FRAME_W, 60)
  g.fillStyle = 'hsl(220 5% 31%)'
  poly(g, [[0, 330], [FRAME_W, 300], [FRAME_W, 640], [0, 700]])
  g.fill()
  g.fillStyle = 'hsl(30 5% 60%)'
  poly(g, [[0, 700], [FRAME_W, 640], [FRAME_W, FRAME_H], [0, FRAME_H]])
  g.fill()
  // Kerb stones
  g.strokeStyle = 'hsl(30 4% 76%)'
  g.lineWidth = 6
  line(g, [0, 700], [FRAME_W, 640])
  line(g, [0, 330], [FRAME_W, 300])
  // Centre lane dashes (white)
  g.strokeStyle = 'hsl(40 10% 88%)'
  g.lineWidth = 5
  g.setLineDash([46, 40])
  line(g, [0, 512], [FRAME_W, 468])
  g.setLineDash([])
  g.strokeStyle = 'hsl(40 10% 86%)'
  g.lineWidth = 4
  for (const z of zones) {
    if (z.kind !== 'space') continue
    line(g, z.polygon[0], z.polygon[3])
    line(g, z.polygon[1], z.polygon[2])
  }
  for (const z of zones) paintMarking(g, z)
}

function paintLot(g: CanvasRenderingContext2D, cameraId: number, zones: Zone[]): void {
  g.fillStyle = 'hsl(30 6% 56%)'
  g.fillRect(0, 0, FRAME_W, 150)
  g.fillStyle = 'hsl(90 14% 34%)'
  for (let i = 0; i < 9; i++) {
    const cx = 60 + i * 150 + hash(cameraId + i) * 40
    g.beginPath()
    g.ellipse(cx, 96, 46, 58, 0, 0, Math.PI * 2)
    g.fill()
  }
  g.fillStyle = 'hsl(220 5% 34%)'
  g.fillRect(0, 150, FRAME_W, FRAME_H - 150)
  g.strokeStyle = 'hsl(40 10% 86%)'
  g.lineWidth = 4
  for (const z of zones) {
    if (z.kind !== 'space') continue
    const p = z.polygon
    // Bay lines: the two sides and the back, open towards the aisle.
    line(g, p[0], p[3])
    line(g, p[1], p[2])
    line(g, p[0], p[1])
  }
  for (const z of zones) paintMarking(g, z)
}

/** Paints the real yellow marking pattern along the kerb edge of a yellow zone. */
function paintMarking(g: CanvasRenderingContext2D, z: Zone): void {
  if (!z.kind.startsWith('yellow')) return
  const p = z.polygon
  if (p.length < 4) return
  const a = p[3]
  const b = p[2]
  g.strokeStyle = MARKING
  g.lineWidth = 7
  g.lineCap = 'butt'
  if (z.kind === 'yellow_1_4') {
    line(g, a, b)
  } else if (z.kind === 'yellow_1_10') {
    g.setLineDash([34, 26])
    line(g, a, b)
    g.setLineDash([])
  } else {
    // 1.17: zigzag between the kerb and a parallel line about a third of the way into the zone.
    const top = [lerp(p[0], a, 0.35), lerp(p[1], b, 0.35)] as [Pt, Pt]
    line(g, a, b)
    g.beginPath()
    const steps = 12
    for (let s = 0; s <= steps; s++) {
      const t = s / steps
      const q = s % 2 === 0 ? lerp(a, b, t) : lerp(top[0], top[1], t)
      if (s === 0) g.moveTo(q[0], q[1])
      else g.lineTo(q[0], q[1])
    }
    g.stroke()
  }
}

function lerp(a: Pt, b: Pt, t: number): Pt {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]
}

function poly(g: CanvasRenderingContext2D, pts: Pt[]): void {
  g.beginPath()
  pts.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1])))
  g.closePath()
}

function line(g: CanvasRenderingContext2D, a: Pt, b: Pt): void {
  g.beginPath()
  g.moveTo(a[0], a[1])
  g.lineTo(b[0], b[1])
  g.stroke()
}

function roundRect(g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number): void {
  g.beginPath()
  g.moveTo(x + r, y)
  g.arcTo(x + w, y, x + w, y + h, r)
  g.arcTo(x + w, y + h, x, y + h, r)
  g.arcTo(x, y + h, x, y, r)
  g.arcTo(x, y, x + w, y, r)
  g.closePath()
}

/** A stylised vehicle seen from behind and above, filling its bbox. */
export function paintVehicle(g: CanvasRenderingContext2D, bbox: TrackDTO['bbox'], cls: VehicleClass, colour: Colour): void {
  const [x1, y1, x2, y2] = bbox
  const w = x2 - x1
  const h = y2 - y1
  g.fillStyle = 'hsla(220 20% 5% / 0.45)'
  g.beginPath()
  g.ellipse(x1 + w / 2, y2 - h * 0.04, w * 0.56, h * 0.1, 0, 0, Math.PI * 2)
  g.fill()
  const body = PAINT[colour]
  if (cls === 'bus') {
    g.fillStyle = body
    roundRect(g, x1, y1, w, h * 0.92, w * 0.05)
    g.fill()
    g.fillStyle = 'hsl(205 20% 20%)'
    g.fillRect(x1 + w * 0.06, y1 + h * 0.1, w * 0.88, h * 0.34)
    g.fillStyle = 'hsl(40 10% 90%)'
    g.fillRect(x1 + w * 0.38, y2 - h * 0.22, w * 0.24, h * 0.08)
  } else if (cls === 'truck') {
    g.fillStyle = 'hsl(40 6% 80%)'
    g.fillRect(x1, y1, w, h * 0.72)
    g.fillStyle = body
    g.fillRect(x1 + w * 0.04, y1 + h * 0.6, w * 0.92, h * 0.3)
  } else {
    // Cabin
    g.fillStyle = body
    poly(g, [[x1 + w * 0.18, y1 + h * 0.06], [x2 - w * 0.18, y1 + h * 0.06], [x2 - w * 0.06, y1 + h * 0.44], [x1 + w * 0.06, y1 + h * 0.44]])
    g.fill()
    g.fillStyle = 'hsl(205 22% 18%)'
    poly(g, [[x1 + w * 0.22, y1 + h * 0.12], [x2 - w * 0.22, y1 + h * 0.12], [x2 - w * 0.12, y1 + h * 0.41], [x1 + w * 0.12, y1 + h * 0.41]])
    g.fill()
    // Body
    g.fillStyle = body
    roundRect(g, x1, y1 + h * 0.42, w, h * 0.46, Math.min(w, h) * 0.08)
    g.fill()
    // Lights
    g.fillStyle = 'hsl(0 70% 38%)'
    g.fillRect(x1 + w * 0.04, y1 + h * 0.5, w * 0.16, h * 0.1)
    g.fillRect(x2 - w * 0.2, y1 + h * 0.5, w * 0.16, h * 0.1)
    // Number plate area (blank)
    g.fillStyle = 'hsl(40 10% 92%)'
    g.fillRect(x1 + w * 0.36, y1 + h * 0.66, w * 0.28, h * 0.1)
  }
  // Wheels
  g.fillStyle = 'hsl(220 8% 8%)'
  g.fillRect(x1 + w * 0.06, y2 - h * 0.14, w * 0.16, h * 0.14)
  g.fillRect(x2 - w * 0.22, y2 - h * 0.14, w * 0.16, h * 0.14)
}

function paintOsd(g: CanvasRenderingContext2D, cameraId: number, now: number): void {
  const label = `${formatDate(now)} ${formatTime(now, true)}   CAM ${String(cameraId).padStart(2, '0')}`
  g.font = '600 22px "JetBrains Mono", ui-monospace, "DejaVu Sans Mono", monospace'
  g.fillStyle = 'hsla(0 0% 0% / 0.5)'
  g.fillRect(18, 16, g.measureText(label).width + 20, 34)
  g.fillStyle = 'hsl(0 0% 96%)'
  g.fillText(label, 28, 41)
}

export interface SceneCar {
  bbox: TrackDTO['bbox']
  cls: VehicleClass
  colour: Colour
}

export function paintScene(
  g: CanvasRenderingContext2D, cameraId: number, scene: SceneKind, zones: Zone[], cars: SceneCar[], now: number,
): void {
  const sx = g.canvas.width / FRAME_W
  const sy = g.canvas.height / FRAME_H
  g.setTransform(sx, 0, 0, sy, 0, 0)
  g.drawImage(background(cameraId, scene, zones), 0, 0)
  const sorted = [...cars].sort((a, b) => a.bbox[3] - b.bbox[3])
  for (const c of sorted) paintVehicle(g, c.bbox, c.cls, c.colour)
  paintOsd(g, cameraId, now)
  g.setTransform(1, 0, 0, 1, 0, 0)
}

// ----- Still images for snapshots (JPEG data URLs, cached) -----

const stillCache = new Map<string, string>()

function still(key: string, w: number, h: number, draw: (g: CanvasRenderingContext2D) => void): string {
  const hit = stillCache.get(key)
  if (hit) return hit
  const c = document.createElement('canvas')
  c.width = w
  c.height = h
  draw(c.getContext('2d')!)
  const url = c.toDataURL('image/jpeg', 0.82)
  stillCache.set(key, url)
  return url
}

export function frameStill(
  key: string, cameraId: number, scene: SceneKind, zones: Zone[], cars: SceneCar[], ts: number, highlight?: Zone,
  w = 640, h = 360, boxes = true,
): string {
  return still(`f:${key}:${w}`, w, h, (g) => {
    paintScene(g, cameraId, scene, zones, cars, ts)
    if (!boxes) return
    g.setTransform(w / FRAME_W, 0, 0, h / FRAME_H, 0, 0)
    // The server draws geometry onto saved frames; the mock does the same for the zone involved.
    if (highlight) {
      g.strokeStyle = MARKING
      g.lineWidth = 4
      g.setLineDash([12, 8])
      poly(g, highlight.polygon)
      g.stroke()
      g.setLineDash([])
    }
    for (const c of cars) {
      g.strokeStyle = 'hsl(47 92% 52%)'
      g.lineWidth = 3
      g.strokeRect(c.bbox[0] - 4, c.bbox[1] - 4, c.bbox[2] - c.bbox[0] + 8, c.bbox[3] - c.bbox[1] + 8)
    }
  })
}

export function carStill(key: string, cls: VehicleClass, colour: Colour): string {
  return still(`c:${key}:${cls}:${colour}`, 320, 240, (g) => {
    g.fillStyle = 'hsl(220 5% 33%)'
    g.fillRect(0, 0, 320, 240)
    g.fillStyle = 'hsl(30 5% 58%)'
    g.fillRect(0, 196, 320, 44)
    paintVehicle(g, [34, 20, 286, 214], cls, colour)
  })
}

export function sceneFirstFrame(): string {
  return still('first-frame-fallback', FRAME_W, FRAME_H, (g) => {
    paintScene(g, 99, 'street', [], [
      { bbox: [180, 560, 400, 690], cls: 'car', colour: 'white' },
      { bbox: [760, 380, 930, 470], cls: 'car', colour: 'blue' },
    ], Date.now() / 1000)
  })
}
