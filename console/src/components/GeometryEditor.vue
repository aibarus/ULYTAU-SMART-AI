<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { Pt, Zone, ZoneKind } from '../api/types'
import { ALL_KINDS, YELLOW_DEFAULT_S, centroid, distToSegment, gateArrow, isYellow, pointInPolygon, pointsAttr, zigzagPath } from '../lib/zones'
import { useWords } from '../lib/words'
import ZoneSwatch from './ZoneSwatch.vue'
import Icon from './Icon.vue'

type Tool = 'select' | ZoneKind

const props = withDefaults(defineProps<{
  zones: Zone[]
  imageUrl: string
  cameraId: number
  kinds?: ZoneKind[]
  /** Site-wide yellow timers (settings.yl) used as the starting value of a new yellow zone. */
  defaults?: Partial<Record<ZoneKind, number>>
}>(), { kinds: () => ALL_KINDS, defaults: () => ({}) })
const emit = defineEmits<{ 'update:zones': [zones: Zone[]] }>()
const { t } = useI18n()
const { en, zoneCode } = useWords()

const W = ref(1280)
const H = ref(720)
const imgState = ref<'loading' | 'ok' | 'error'>('loading')
const svg = ref<SVGSVGElement | null>(null)
const tool = ref<Tool>('select')
const draft = ref<Pt[]>([])
const cursor = ref<Pt | null>(null)
const selectedId = ref<number | null>(null)
const selectedVertex = ref<number | null>(null)
const snap = ref(true)
const past = ref<string[]>([])
const future = ref<string[]>([])
let tempId = -1
const svgWidth = ref(1000)

const list = computed(() => props.zones)
const selected = computed(() => list.value.find((z) => z.id === selectedId.value) ?? null)
const scale = computed(() => W.value / (svgWidth.value || W.value))
const handle = computed(() => 9 * scale.value)

function onImg(e: Event): void {
  const im = e.target as HTMLImageElement
  if (!im.naturalWidth || !im.naturalHeight) {
    imgState.value = 'error'
    return
  }
  W.value = im.naturalWidth
  H.value = im.naturalHeight
  imgState.value = 'ok'
}
watch(() => props.imageUrl, () => (imgState.value = 'loading'))
/** Zones live in the frame's pixel space: until a frame has loaded that space is unknown, so editing geometry
 *  is blocked (a default size would save zones in the wrong coordinates and clamp would cut existing ones). */
const ready = computed(() => imgState.value === 'ok')
watch(ready, (ok) => {
  if (ok) return
  draft.value = []
  drag = null
  cursor.value = null
})

let ro: ResizeObserver | null = null
onMounted(() => {
  ro = new ResizeObserver(() => (svgWidth.value = svg.value?.clientWidth ?? 1000))
  if (svg.value) ro.observe(svg.value)
  window.addEventListener('keydown', onKey)
})
onBeforeUnmount(() => {
  ro?.disconnect()
  window.removeEventListener('keydown', onKey)
})

// ----- history -----
function commit(next: Zone[]): void {
  past.value = [...past.value.slice(-99), JSON.stringify(list.value)]
  future.value = []
  emit('update:zones', next)
}
function undo(): void {
  const prev = past.value.at(-1)
  if (!prev) return
  future.value = [JSON.stringify(list.value), ...future.value]
  past.value = past.value.slice(0, -1)
  emit('update:zones', JSON.parse(prev))
}
function redo(): void {
  const nxt = future.value[0]
  if (!nxt) return
  past.value = [...past.value, JSON.stringify(list.value)]
  future.value = future.value.slice(1)
  emit('update:zones', JSON.parse(nxt))
}
defineExpose({
  resetHistory: () => { past.value = []; future.value = [] },
  selectedId,
  select: (id: number | null) => { selectedId.value = id; selectedVertex.value = null },
})

// ----- geometry helpers -----
function toFrame(e: { clientX: number; clientY: number }): Pt {
  const el = svg.value
  if (!el) return [0, 0]
  const r = el.getBoundingClientRect()
  return [((e.clientX - r.left) / r.width) * W.value, ((e.clientY - r.top) / r.height) * H.value]
}
function clamp(p: Pt): Pt {
  return [Math.max(0, Math.min(W.value, p[0])), Math.max(0, Math.min(H.value, p[1]))]
}
function snapPt(p: Pt, ignore?: { id: number; index: number }): Pt {
  if (!snap.value) return clamp(p)
  const reach = 10 * scale.value
  let best: Pt | null = null
  let bestD = reach
  for (const z of list.value) {
    z.polygon.forEach((q, i) => {
      if (ignore && z.id === ignore.id && i === ignore.index) return
      const d = Math.hypot(q[0] - p[0], q[1] - p[1])
      if (d < bestD) {
        bestD = d
        best = q
      }
    })
  }
  for (const q of draft.value) {
    const d = Math.hypot(q[0] - p[0], q[1] - p[1])
    if (d < bestD) {
      bestD = d
      best = q
    }
  }
  if (best) return [best[0], best[1]]
  const g = 8
  return clamp([Math.round(p[0] / g) * g, Math.round(p[1] / g) * g])
}

function nextLabel(kind: ZoneKind): string {
  if (kind === 'space') {
    let prefix = 'P'
    let max = 0
    for (const z of list.value) {
      const m = /^([A-ZА-ЯӘҒҚҢӨҰҮҺІ]+)-(\d+)$/i.exec(z.label)
      if (z.kind === 'space' && m) {
        prefix = m[1]
        max = Math.max(max, Number(m[2]))
      }
    }
    return `${prefix}-${String(max + 1).padStart(2, '0')}`
  }
  const n = list.value.filter((z) => z.kind === kind).length + 1
  if (isYellow(kind)) return `${zoneCode(kind)} · ${t('geom.zone_n', { n })}`
  if (kind === 'gate') return `${t('enum.zone.gate')} ${n}`
  return `${t('enum.zone.boundary')} ${n}`
}

function defaultParams(kind: ZoneKind): Record<string, unknown> {
  if (isYellow(kind)) return { grace_s: props.defaults[kind] ?? YELLOW_DEFAULT_S[kind] }
  if (kind === 'space') return { tag: 'regular' }
  if (kind === 'gate') return { direction: 'both', in_side: 'left' }
  return {}
}

function finishDraft(): void {
  const kind = tool.value
  if (kind === 'select') return
  const need = kind === 'gate' ? 2 : 3
  if (draft.value.length < need) return
  const z: Zone = { id: tempId--, camera_id: props.cameraId, kind, label: nextLabel(kind), polygon: draft.value.slice(0, kind === 'gate' ? 2 : undefined), params: defaultParams(kind) }
  draft.value = []
  commit([...list.value, z])
  selectedId.value = z.id
  selectedVertex.value = null
}

// ----- pointer handling -----
type Drag = { kind: 'vertex'; id: number; index: number } | { kind: 'zone'; id: number; start: Pt; orig: Pt[] }
let drag: Drag | null = null
let dragMoved = false
let before = ''

function hitZone(p: Pt): Zone | null {
  const tol = 8 * scale.value
  for (let i = list.value.length - 1; i >= 0; i--) {
    const z = list.value[i]
    if (z.kind === 'gate') {
      if (z.polygon.length === 2 && distToSegment(p, z.polygon[0], z.polygon[1]) < tol) return z
    } else if (pointInPolygon(p, z.polygon)) return z
  }
  return null
}

function onDown(e: PointerEvent): void {
  if (e.button !== 0 || !ready.value) return
  const p = toFrame(e)
  if (tool.value !== 'select') {
    const sp = snapPt(p)
    const first = draft.value[0]
    if (first && draft.value.length >= 3 && Math.hypot(first[0] - sp[0], first[1] - sp[1]) < 12 * scale.value) {
      finishDraft()
      return
    }
    draft.value = [...draft.value, sp]
    if ((tool.value === 'gate' && draft.value.length === 2) || (tool.value === 'space' && draft.value.length === 4)) finishDraft()
    return
  }
  const z = hitZone(p)
  selectedId.value = z?.id ?? null
  selectedVertex.value = null
  if (z) {
    before = JSON.stringify(list.value)
    drag = { kind: 'zone', id: z.id, start: p, orig: z.polygon.map((q) => [q[0], q[1]] as Pt) }
    dragMoved = false
    svg.value?.setPointerCapture(e.pointerId)
  }
}

function onVertexDown(e: PointerEvent, z: Zone, index: number): void {
  if (tool.value !== 'select' || !ready.value) return
  e.stopPropagation()
  if (e.altKey) {
    removeVertex(z, index)
    return
  }
  selectedId.value = z.id
  selectedVertex.value = index
  before = JSON.stringify(list.value)
  drag = { kind: 'vertex', id: z.id, index }
  dragMoved = false
  svg.value?.setPointerCapture(e.pointerId)
}

function onMove(e: PointerEvent): void {
  if (!ready.value) return
  const p = toFrame(e)
  cursor.value = tool.value !== 'select' ? snapPt(p) : null
  if (!drag) return
  const d = drag
  const next = list.value.map((z) => {
    if (z.id !== d.id) return z
    if (d.kind === 'vertex') {
      const poly = z.polygon.slice()
      poly[d.index] = snapPt(p, { id: z.id, index: d.index })
      return { ...z, polygon: poly }
    }
    const dx = p[0] - d.start[0]
    const dy = p[1] - d.start[1]
    return { ...z, polygon: d.orig.map((q) => clamp([q[0] + dx, q[1] + dy])) }
  })
  dragMoved = true
  emit('update:zones', next)
}

function onUp(): void {
  if (drag && dragMoved) {
    past.value = [...past.value.slice(-99), before]
    future.value = []
  }
  drag = null
}

function onDbl(e: MouseEvent): void {
  if (!ready.value) return
  if (tool.value !== 'select') {
    finishDraft()
    return
  }
  const p = toFrame(e)
  const z = selected.value
  if (!z || z.kind === 'gate') return
  let best = -1
  let bestD = 14 * scale.value
  z.polygon.forEach((a, i) => {
    const b = z.polygon[(i + 1) % z.polygon.length]
    const d = distToSegment(p, a, b)
    if (d < bestD) {
      bestD = d
      best = i
    }
  })
  if (best < 0) return
  const poly = z.polygon.slice()
  poly.splice(best + 1, 0, snapPt(p))
  commit(list.value.map((x) => (x.id === z.id ? { ...x, polygon: poly } : x)))
  selectedVertex.value = best + 1
}

function removeVertex(z: Zone, index: number): void {
  if (z.kind === 'gate' || z.polygon.length <= 3) return
  commit(list.value.map((x) => (x.id === z.id ? { ...x, polygon: x.polygon.filter((_, i) => i !== index) } : x)))
  selectedVertex.value = null
}

// ----- zone operations -----
function removeSelected(): void {
  const z = selected.value
  if (!z) return
  if (selectedVertex.value !== null && z.kind !== 'gate' && z.polygon.length > 3) return removeVertex(z, selectedVertex.value)
  commit(list.value.filter((x) => x.id !== z.id))
  selectedId.value = null
}
function duplicate(): void {
  const z = selected.value
  if (!z || !ready.value) return
  const off = 24
  const copy: Zone = { ...structuredClone(z), id: tempId--, label: z.kind === 'space' ? nextLabel('space') : `${z.label} (2)`, polygon: z.polygon.map((q) => clamp([q[0] + off, q[1] + off])) }
  commit([...list.value, copy])
  selectedId.value = copy.id
}
function nudge(dx: number, dy: number): void {
  const z = selected.value
  if (!z || !ready.value) return
  commit(list.value.map((x) => (x.id === z.id ? { ...x, polygon: x.polygon.map((q) => clamp([q[0] + dx, q[1] + dy])) } : x)))
}
function patch(fields: Partial<Zone>): void {
  const z = selected.value
  if (!z) return
  commit(list.value.map((x) => (x.id === z.id ? { ...x, ...fields } : x)))
}
function patchParam(key: string, value: unknown): void {
  const z = selected.value
  if (z) patch({ params: { ...z.params, [key]: value } })
}
function setKind(kind: ZoneKind): void {
  const z = selected.value
  if (!z || kind === 'gate' || z.kind === 'gate') return
  patch({ kind, params: defaultParams(kind) })
}
function flipGate(): void {
  const z = selected.value
  if (z?.kind === 'gate') patchParam('in_side', z.params.in_side === 'right' ? 'left' : 'right')
}

function pickTool(k: Tool): void {
  tool.value = k
  draft.value = []
  if (k !== 'select') selectedId.value = null
}

const keyTools: Record<string, Tool> = { v: 'select', '1': 'yellow_1_4', '2': 'yellow_1_10', '3': 'yellow_1_17', '4': 'space', '5': 'boundary', '6': 'gate' }

function onKey(e: KeyboardEvent): void {
  const el = e.target as HTMLElement | null
  if (el && (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA')) return
  const mod = e.ctrlKey || e.metaKey
  const k = e.key.toLowerCase()
  if (mod && k === 'z') {
    e.preventDefault()
    if (e.shiftKey) redo()
    else undo()
  } else if (mod && k === 'y') {
    e.preventDefault()
    redo()
  } else if (mod && k === 'd') {
    e.preventDefault()
    duplicate()
  } else if (mod) {
    return
  } else if (k === 'escape') {
    if (draft.value.length) draft.value = []
    else if (tool.value !== 'select') tool.value = 'select'
    else selectedId.value = null
  } else if (k === 'enter') {
    finishDraft()
  } else if (k === 'backspace' && draft.value.length) {
    draft.value = draft.value.slice(0, -1)
  } else if (k === 'delete' || k === 'backspace') {
    e.preventDefault()
    removeSelected()
  } else if (k === 's') {
    snap.value = !snap.value
  } else if (k in keyTools && props.kinds.includes(keyTools[k] as ZoneKind) || k === 'v') {
    pickTool(keyTools[k])
  } else if (k.startsWith('arrow') && selected.value) {
    e.preventDefault()
    const step = e.shiftKey ? 10 : 1
    nudge(k === 'arrowleft' ? -step : k === 'arrowright' ? step : 0, k === 'arrowup' ? -step : k === 'arrowdown' ? step : 0)
  }
}

const rubber = computed(() => (draft.value.length && cursor.value ? pointsAttr([...draft.value, cursor.value]) : ''))
const tools = computed(() => [
  { key: 'select' as Tool, label: t('geom.select'), hot: 'V' },
  ...props.kinds.map((k) => ({ key: k as Tool, label: zoneCode(k) || en('zone', k), hot: String(ALL_KINDS.indexOf(k) + 1) })),
])
const hint = computed(() => {
  if (!ready.value) return t('geom.locked_hint')
  if (tool.value === 'select') return selected.value ? t('geom.hint_selected') : t('geom.hint_select')
  if (tool.value === 'gate') return t('geom.hint_gate')
  if (tool.value === 'space') return t('geom.hint_space')
  return t('geom.hint_polygon')
})
</script>

<template>
  <div class="editor">
    <div class="tools" role="toolbar" :aria-label="t('geom.tools')">
      <button
        v-for="tl in tools"
        :key="tl.key"
        type="button"
        class="tool"
        :aria-pressed="tool === tl.key"
        :title="`${tl.label} (${tl.hot})`"
        @click="pickTool(tl.key)"
      >
        <Icon v-if="tl.key === 'select'" name="pointer" :size="16" />
        <ZoneSwatch v-else :kind="tl.key" :width="26" />
        <span>{{ tl.label }}</span>
        <kbd>{{ tl.hot }}</kbd>
      </button>
      <span class="sep" />
      <button type="button" class="btn btn-s btn-icon" :disabled="!past.length" :title="`${t('geom.undo')} (Ctrl+Z)`" :aria-label="t('geom.undo')" @click="undo"><Icon name="undo" :size="15" /></button>
      <button type="button" class="btn btn-s btn-icon" :disabled="!future.length" :title="`${t('geom.redo')} (Ctrl+Shift+Z)`" :aria-label="t('geom.redo')" @click="redo"><Icon name="redo" :size="15" /></button>
      <button type="button" class="btn btn-s" :aria-pressed="snap" :class="{ on: snap }" :title="`${t('geom.snap')} (S)`" @click="snap = !snap"><Icon name="magnet" :size="15" />{{ t('geom.snap') }}</button>
    </div>

    <div class="stage-wrap">
      <div class="stage" :class="{ drawing: tool !== 'select' }">
        <img :src="imageUrl" alt="" class="snap-img" @load="onImg" @error="imgState = 'error'" />
        <div v-if="imgState === 'loading'" class="skeleton cover" role="status"><span class="sr-only">{{ t('geom.loading_frame') }}</span></div>
        <div v-else-if="imgState === 'error'" class="cover err" role="alert">{{ t('geom.no_snapshot') }}</div>
        <svg
          ref="svg"
          class="overlay"
          :class="{ locked: !ready }"
          :aria-disabled="!ready"
          :viewBox="`0 0 ${W} ${H}`"
          preserveAspectRatio="none"
          @pointerdown="onDown"
          @pointermove="onMove"
          @pointerup="onUp"
          @pointercancel="onUp"
          @dblclick="onDbl"
          @pointerleave="cursor = null"
        >
          <g v-for="z in list" :key="z.id" :class="[`z-${z.kind}`, { sel: z.id === selectedId }]">
            <template v-if="z.kind === 'gate'">
              <polyline :points="pointsAttr(z.polygon)" class="gate-line" vector-effect="non-scaling-stroke" />
              <path :d="gateArrow(z.polygon, String(z.params.in_side ?? 'left'))" class="gate-line" vector-effect="non-scaling-stroke" />
            </template>
            <template v-else>
              <polygon v-if="isYellow(z.kind) && z.kind !== 'yellow_1_17'" :points="pointsAttr(z.polygon)" class="halo" vector-effect="non-scaling-stroke" />
              <path v-if="z.kind === 'yellow_1_17'" :d="zigzagPath(z.polygon)" class="halo" vector-effect="non-scaling-stroke" />
              <polygon :points="pointsAttr(z.polygon)" class="fill" vector-effect="non-scaling-stroke" />
              <path v-if="z.kind === 'yellow_1_17'" :d="zigzagPath(z.polygon)" class="zig" vector-effect="non-scaling-stroke" />
            </template>
            <text
              :x="centroid(z.polygon)[0]"
              :y="centroid(z.polygon)[1]"
              class="zl"
              :font-size="13 * scale"
              text-anchor="middle"
              dominant-baseline="middle"
            >{{ z.kind === 'space' ? z.label : zoneCode(z.kind) || en('zone', z.kind) }}</text>
          </g>
          <template v-if="selected">
            <rect
              v-for="(q, i) in selected.polygon"
              :key="i"
              :x="q[0] - handle / 2"
              :y="q[1] - handle / 2"
              :width="handle"
              :height="handle"
              class="handle"
              :class="{ on: i === selectedVertex }"
              vector-effect="non-scaling-stroke"
              @pointerdown="onVertexDown($event, selected, i)"
            />
          </template>
          <polyline v-if="rubber" :points="rubber" class="rubber" vector-effect="non-scaling-stroke" />
          <rect
            v-for="(q, i) in draft"
            :key="`d${i}`"
            :x="q[0] - handle / 2"
            :y="q[1] - handle / 2"
            :width="handle"
            :height="handle"
            class="handle"
            :class="{ first: i === 0 }"
            vector-effect="non-scaling-stroke"
          />
        </svg>
      </div>
      <p class="hintline small">{{ hint }}</p>
    </div>

    <aside class="side">
      <section>
        <h3>{{ t('geom.zones') }} <span class="num muted">{{ list.length }}</span></h3>
        <p v-if="!list.length" class="small muted">{{ t('geom.no_zones') }}</p>
        <ul class="zlist">
          <li v-for="z in list" :key="z.id">
            <button type="button" :aria-pressed="z.id === selectedId" @click="selectedId = z.id; tool = 'select'">
              <ZoneSwatch :kind="z.kind" :width="26" />
              <span class="lbl">{{ z.label }}</span>
              <span class="small muted">{{ en('zone', z.kind) }}</span>
            </button>
          </li>
        </ul>
      </section>

      <section v-if="selected" class="props">
        <h3>{{ t('geom.properties') }}</h3>
        <label class="field">
          <span>{{ t('geom.label') }}</span>
          <input class="input" :value="selected.label" @change="patch({ label: ($event.target as HTMLInputElement).value })" />
        </label>
        <label v-if="selected.kind !== 'gate'" class="field">
          <span>{{ t('geom.kind') }}</span>
          <select class="select" :value="selected.kind" @change="setKind(($event.target as HTMLSelectElement).value as ZoneKind)">
            <option v-for="k in kinds.filter((x) => x !== 'gate')" :key="k" :value="k">{{ en('zone', k) }}</option>
          </select>
        </label>
        <label v-if="isYellow(selected.kind)" class="field">
          <span>{{ selected.kind === 'yellow_1_10' ? t('geom.limit') : t('geom.grace') }}</span>
          <input class="input num" type="number" min="5" max="3600" :value="selected.params.grace_s" @change="patchParam('grace_s', Number(($event.target as HTMLInputElement).value))" />
          <span class="hint">{{ t(`geom.rule_${selected.kind}`) }}</span>
        </label>
        <label v-else-if="selected.kind === 'space'" class="field">
          <span>{{ t('geom.tag') }}</span>
          <select class="select" :value="selected.params.tag ?? 'regular'" @change="patchParam('tag', ($event.target as HTMLSelectElement).value)">
            <option v-for="tg in ['regular', 'disabled', 'reserved', 'ev']" :key="tg" :value="tg">{{ en('tag', tg) }}</option>
          </select>
        </label>
        <template v-else-if="selected.kind === 'gate'">
          <label class="field">
            <span>{{ t('geom.direction') }}</span>
            <select class="select" :value="selected.params.direction ?? 'both'" @change="patchParam('direction', ($event.target as HTMLSelectElement).value)">
              <option v-for="d in ['in', 'out', 'both']" :key="d" :value="d">{{ en('direction', d) }}</option>
            </select>
          </label>
          <button type="button" class="btn btn-s" @click="flipGate">{{ t('geom.flip') }}</button>
        </template>
        <p class="small muted num">{{ t('geom.points', { n: selected.polygon.length }) }}</p>
        <div class="actions">
          <button type="button" class="btn btn-s" @click="duplicate"><Icon name="copy" :size="14" />{{ t('geom.duplicate') }}</button>
          <button type="button" class="btn btn-s btn-danger" @click="removeSelected"><Icon name="trash" :size="14" />{{ t('common.delete') }}</button>
        </div>
      </section>

      <details class="keys">
        <summary class="small">{{ t('geom.shortcuts') }}</summary>
        <dl class="small">
          <div><dt><kbd>1</kbd>–<kbd>6</kbd></dt><dd>{{ t('geom.k_tools') }}</dd></div>
          <div><dt><kbd>V</kbd></dt><dd>{{ t('geom.select') }}</dd></div>
          <div><dt><kbd>Enter</kbd></dt><dd>{{ t('geom.k_close') }}</dd></div>
          <div><dt><kbd>Esc</kbd></dt><dd>{{ t('geom.k_cancel') }}</dd></div>
          <div><dt><kbd>Del</kbd></dt><dd>{{ t('geom.k_delete') }}</dd></div>
          <div><dt><kbd>Ctrl</kbd>+<kbd>Z</kbd></dt><dd>{{ t('geom.undo') }}</dd></div>
          <div><dt><kbd>Ctrl</kbd>+<kbd>⇧</kbd>+<kbd>Z</kbd></dt><dd>{{ t('geom.redo') }}</dd></div>
          <div><dt><kbd>Ctrl</kbd>+<kbd>D</kbd></dt><dd>{{ t('geom.duplicate') }}</dd></div>
          <div><dt><kbd>S</kbd></dt><dd>{{ t('geom.snap') }}</dd></div>
          <div><dt><kbd>←</kbd><kbd>→</kbd></dt><dd>{{ t('geom.k_nudge') }}</dd></div>
          <div><dt>{{ t('geom.k_dbl') }}</dt><dd>{{ t('geom.k_insert') }}</dd></div>
          <div><dt><kbd>Alt</kbd>+{{ t('geom.k_click') }}</dt><dd>{{ t('geom.k_remove_pt') }}</dd></div>
        </dl>
      </details>
    </aside>
  </div>
</template>

<style scoped>
.editor {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 280px;
  grid-template-rows: auto 1fr;
  gap: 10px 14px;
}
.tools {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.tool {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: var(--control-h-s);
  padding: 0 8px;
  border: 1px solid var(--line-strong);
  border-radius: var(--r-s);
  background: var(--surface);
  color: var(--ink);
  font: inherit;
  font-size: var(--fs-s);
  font-weight: var(--weight-semibold);
  cursor: pointer;
}
.tool[aria-pressed='true'] {
  border-color: var(--accent-line);
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
}
.sep {
  width: 1px;
  height: 22px;
  background: var(--line);
  margin: 0 4px;
}
.btn.on {
  border-color: var(--accent-line);
  background: var(--accent-soft);
}
.stage {
  position: relative;
  border-radius: var(--r-m);
  overflow: hidden;
  background: var(--frame-bg);
  user-select: none;
  touch-action: none;
}
.snap-img {
  display: block;
  width: 100%;
  height: auto;
  min-height: 120px;
}
.cover {
  position: absolute;
  inset: 0;
}
.cover.err {
  display: grid;
  place-items: center;
  color: var(--on-frame);
}
.overlay.locked {
  pointer-events: none;
}
.overlay {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  cursor: default;
}
.drawing .overlay {
  cursor: crosshair;
}
.fill {
  stroke-width: 2;
  cursor: move;
}
.halo {
  fill: none;
  stroke: rgb(var(--zone-halo-rgb) / 0.7);
  stroke-width: 5;
  stroke-linejoin: round;
  pointer-events: none;
}
.z-yellow_1_10 .halo {
  stroke-dasharray: 16 7;
}
.z-yellow_1_4 .fill {
  fill: rgb(var(--zone-yellow-rgb) / 0.2);
  stroke: var(--zone-yellow);
  stroke-width: 2.5;
}
.z-yellow_1_10 .fill {
  fill: rgb(var(--zone-yellow-rgb) / 0.16);
  stroke: var(--zone-yellow);
  stroke-width: 2.5;
  stroke-dasharray: 14 9;
}
.z-yellow_1_17 .fill {
  fill: rgb(var(--zone-yellow-rgb) / 0.14);
  stroke: none;
}
.zig {
  fill: none;
  stroke: var(--zone-yellow);
  stroke-width: 2.5;
  stroke-linejoin: miter;
  pointer-events: none;
}
.z-space .fill {
  fill: rgb(var(--on-frame-rgb) / 0.14);
  stroke: var(--on-frame);
  stroke-width: 1.5;
}
.z-boundary .fill {
  fill: rgb(var(--on-frame-rgb) / 0.04);
  stroke: rgb(var(--on-frame-rgb) / 0.6);
  stroke-dasharray: 14 8;
}
.gate-line {
  fill: none;
  stroke: var(--on-frame);
  stroke-width: 3;
  cursor: move;
}
.sel .fill,
.sel .gate-line {
  stroke-width: 3;
}
.sel .fill {
  fill-opacity: 1;
}
.zl {
  fill: var(--on-frame);
  font-weight: var(--weight-semibold);
  paint-order: stroke;
  stroke: rgb(var(--shade-rgb) / 0.7);
  stroke-width: 3px;
  pointer-events: none;
}
.handle {
  fill: var(--on-frame);
  stroke: var(--frame-bg);
  stroke-width: 1.5;
  cursor: grab;
}
.handle.on,
.handle.first {
  fill: var(--frame-accent);
}
.rubber {
  fill: none;
  stroke: var(--frame-accent);
  stroke-width: 2;
  stroke-dasharray: 4 4;
  pointer-events: none;
}
.hintline {
  margin-top: 6px;
  color: var(--muted);
}
.side {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}
.side h3 {
  margin-bottom: 6px;
}
.zlist {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: 260px;
  overflow-y: auto;
}
.zlist button > .small {
  width: 100%;
  padding-left: 34px;
  margin-top: -2px;
}
.zlist button {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0 8px;
  width: 100%;
  padding: 5px 6px;
  border: 0;
  border-radius: var(--r-s);
  background: none;
  color: var(--ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.zlist button:hover {
  background: var(--hover);
}
.zlist button[aria-pressed='true'] {
  background: var(--accent-soft);
}
.lbl {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.props {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
.keys dl {
  margin: 8px 0 0;
}
.keys dl div {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  padding: 3px 0;
}
.keys dd {
  margin: 0;
  color: var(--muted);
  text-align: right;
}
.keys summary {
  cursor: pointer;
  font-weight: var(--weight-semibold);
}
@media (max-width: 980px) {
  .editor {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
