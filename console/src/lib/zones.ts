import type { Pt, Zone, ZoneKind } from '../api/types'

export const YELLOW_KINDS = ['yellow_1_4', 'yellow_1_10', 'yellow_1_17'] as const
export const ALL_KINDS: ZoneKind[] = [...YELLOW_KINDS, 'space', 'boundary', 'gate']

export function isYellow(k: ZoneKind | string): k is (typeof YELLOW_KINDS)[number] {
  return k === 'yellow_1_4' || k === 'yellow_1_10' || k === 'yellow_1_17'
}

/** Built-in timer of a yellow kind when neither the zone nor the site settings give one (docs/rules-kz.md). */
export const YELLOW_DEFAULT_S: Record<(typeof YELLOW_KINDS)[number], number> = { yellow_1_4: 60, yellow_1_10: 300, yellow_1_17: 30 }

export function pointsAttr(poly: Pt[]): string {
  return poly.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ')
}

export function centroid(poly: Pt[]): Pt {
  const n = poly.length || 1
  return [poly.reduce((a, p) => a + p[0], 0) / n, poly.reduce((a, p) => a + p[1], 0) / n]
}

/**
 * The 1.17 outline: the polygon's own border drawn as a zigzag, edge by edge, closed. Tooth size follows the
 * zone size (frame px) so near and far zones read alike; corners stay on the true vertices.
 */
export function zigzagPath(poly: Pt[], step = 0): string {
  if (poly.length < 2) return ''
  const n = poly.length
  const edges = poly.map((p, i) => [p, poly[(i + 1) % n]] as [Pt, Pt]).slice(0, n > 2 ? n : 1)
  const lens = edges.map(([p, q]) => Math.hypot(q[0] - p[0], q[1] - p[1]))
  const short = Math.min(...lens.filter((l) => l > 1))
  const st = step || Math.max(8, Math.min(28, short / 4))
  const amp = st * 0.45
  let d = ''
  edges.forEach(([p, q], k) => {
    const L = lens[k]
    if (L < 1) return
    const ux = (q[0] - p[0]) / L
    const uy = (q[1] - p[1]) / L
    const m = Math.max(2, Math.round(L / st))
    for (let i = 0; i <= m; i++) {
      if (k > 0 && i === 0) continue
      const t = (L * i) / m
      const off = i === 0 || i === m ? 0 : i % 2 ? amp : -amp
      const x = p[0] + ux * t - uy * off
      const y = p[1] + uy * t + ux * off
      d += `${d ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`
    }
  })
  return n > 2 ? d + 'Z' : d
}

/** Arrow head for a gate line, pointing to its "in" side. */
export function gateArrow(line: Pt[], inSide: string): string {
  if (line.length < 2) return ''
  const [a, b] = line
  const mx = (a[0] + b[0]) / 2
  const my = (a[1] + b[1]) / 2
  const dx = b[0] - a[0]
  const dy = b[1] - a[1]
  const len = Math.hypot(dx, dy) || 1
  const sgn = inSide === 'right' ? 1 : -1
  const nx = (-dy / len) * sgn
  const ny = (dx / len) * sgn
  const L = Math.min(60, len * 0.35)
  const tip: Pt = [mx + nx * L, my + ny * L]
  const ux = dx / len
  const uy = dy / len
  const w = L * 0.35
  const back: Pt = [tip[0] - nx * w * 1.4, tip[1] - ny * w * 1.4]
  return `M${mx},${my}L${tip[0]},${tip[1]}M${back[0] + ux * w},${back[1] + uy * w}L${tip[0]},${tip[1]}L${back[0] - ux * w},${back[1] - uy * w}`
}

export function labelAnchor(z: Zone): Pt {
  if (z.kind === 'gate') return z.polygon[0] ?? [0, 0]
  let top = z.polygon[0]
  for (const p of z.polygon) if (p[1] + p[0] * 0.05 < top[1] + top[0] * 0.05) top = p
  return top ?? [0, 0]
}

export function pointInPolygon(p: Pt, poly: Pt[]): boolean {
  let inside = false
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i]
    const [xj, yj] = poly[j]
    if (yi > p[1] !== yj > p[1] && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi) inside = !inside
  }
  return inside
}

export function distToSegment(p: Pt, a: Pt, b: Pt): number {
  const dx = b[0] - a[0]
  const dy = b[1] - a[1]
  const l2 = dx * dx + dy * dy || 1
  const t = Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
  return Math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))
}
