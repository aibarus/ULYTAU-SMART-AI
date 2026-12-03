<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import type { AutoZonesResult, Pt, Zone, ZoneKind } from '../api/types'
import { useLive } from '../stores/live'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import { errorText, useAsync } from '../lib/useAsync'
import { ALL_KINDS } from '../lib/zones'
import GeometryEditor from '../components/GeometryEditor.vue'
import StateBlock from '../components/StateBlock.vue'
import Icon from '../components/Icon.vue'

const props = defineProps<{ id: string }>()
const live = useLive()
const s = useSession()
const toast = useToast()
const { t } = useI18n()
const cid = computed(() => Number(props.id))
const cam = computed(() => live.byId.get(cid.value))
const zones = ref<Zone[]>([])
const saved = ref('[]')
const saving = ref(false)
const imageUrl = ref('')
const copyTo = ref<number | ''>('')
const copying = ref(false)
const editor = ref<InstanceType<typeof GeometryEditor> | null>(null)

const load = useAsync(async () => {
  const z = await api.getZones(cid.value)
  zones.value = z
  saved.value = JSON.stringify(z)
  imageUrl.value = api.snapshotUrl(cid.value, Date.now())
  editor.value?.resetHistory()
  return z
})
watch(cid, () => void load.run())

const dirty = computed(() => JSON.stringify(zones.value) !== saved.value)
const kinds = computed<ZoneKind[]>(() => {
  const m = cam.value?.modules ?? []
  return ALL_KINDS.filter((k) => (k.startsWith('yellow') ? m.includes('yellow_line') : k === 'space' || k === 'gate' ? m.includes('parking') : true))
})
const settings = useAsync(() => api.settings())
const ylDefaults = computed<Partial<Record<ZoneKind, number>>>(() => {
  const yl = settings.data.value?.yl
  return yl ? { yellow_1_4: yl.grace_1_4, yellow_1_10: yl.limit_1_10, yellow_1_17: yl.grace_1_17 } : {}
})
const otherCams = computed(() => live.cameras.filter((c) => c.id !== cid.value))

async function save(): Promise<void> {
  saving.value = true
  try {
    const body = zones.value.map((z) => ({ ...z, id: z.id > 0 ? z.id : 0, camera_id: cid.value }))
    const res = await api.putZones(cid.value, body)
    zones.value = res
    saved.value = JSON.stringify(res)
    await live.loadZones(cid.value)
    toast.push(t('geom.saved', { n: res.length }), 'ok')
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    saving.value = false
  }
}

async function copy(): Promise<void> {
  if (!copyTo.value) return
  if (dirty.value) await save()
  copying.value = true
  try {
    await api.copyZones(cid.value, copyTo.value)
    await live.loadZones(copyTo.value)
    toast.push(t('geom.copied', { name: live.byId.get(copyTo.value)?.name ?? '' }), 'ok')
    copyTo.value = ''
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    copying.value = false
  }
}

// ---- automatic proposal: the proposed zones go into the editor as unsaved zones (a preview);
// Keep leaves them for manual editing + Save, Discard restores the zones as they were.
const auto = ref<{ before: string; result: AutoZonesResult; spaces: number; gaps: number } | null>(null)
const autoBusy = ref(false)
const canAuto = computed(() => (cam.value?.modules ?? []).includes('parking'))

function reasonText(r: string | null): string {
  const key = `geom.auto_reason_${r ?? 'none'}`
  const txt = t(key)
  return txt === key ? t('geom.auto_reason_none') : txt
}

async function runAuto(): Promise<void> {
  if (autoBusy.value || auto.value) return
  autoBusy.value = true
  try {
    const res = await api.autoZones(cid.value)
    const spaces = res.zones.filter((z) => z.kind === 'space')
    if (!spaces.length) {
      toast.push(reasonText(res.reason), 'plain', 6000)
      return
    }
    const before = JSON.stringify(zones.value)
    const hadSpaces = zones.value.some((z) => z.kind === 'space' || z.kind === 'boundary')
    // existing spaces / boundary are replaced unless the user wants to add the proposal next to them;
    // yellow-line zones and gates are never touched
    const replace = hadSpaces ? window.confirm(t('geom.auto_replace_q')) : true
    const kept = replace ? zones.value.filter((z) => z.kind !== 'space' && z.kind !== 'boundary') : zones.value
    const proposed: Zone[] = res.zones
      .filter((z) => z.kind === 'space' || (replace || !zones.value.some((x) => x.kind === 'boundary')))
      .map((z, i) => ({
        id: -100000 - i, camera_id: cid.value, kind: z.kind, label: z.label,
        polygon: z.polygon.map((p) => [p[0], p[1]] as [number, number]),
        params: z.kind === 'space' ? { tag: 'regular', auto: z.source } : { auto: z.source },
      }))
    zones.value = [...kept, ...proposed]
    auto.value = { before, result: res, spaces: spaces.length, gaps: spaces.filter((z) => z.source !== 'car').length }
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    autoBusy.value = false
  }
}
function keepAuto(): void {
  if (!auto.value) return
  toast.push(t('geom.auto_kept'), 'ok')
  auto.value = null
}
function discardAuto(): void {
  if (!auto.value) return
  zones.value = JSON.parse(auto.value.before)
  auto.value = null
}

// ---- divide a drawn row: one big 4-corner space around a row of stalls → N stalls in perspective.
// The result is a preview like Auto: −/+ re-splits with another count, Keep / Discard.
const divide = ref<{ before: string; polygon: Pt[]; label: string; count: number; source: string } | null>(null)
const divideBusy = ref(false)
const pickedRow = computed(() => {
  const id = editor.value?.selectedId ?? null
  const z = zones.value.find((x) => x.id === id)
  return z && z.kind === 'space' && z.polygon.length === 4 ? z : null
})

function spaceNumbers(list: Zone[]): number {
  let max = 0
  for (const z of list) {
    const m = z.kind === 'space' ? /(\d+)\s*$/.exec(z.label) : null
    if (m) max = Math.max(max, Number(m[1]))
  }
  return max
}

async function applyDivide(polygon: Pt[], count: number | undefined, base: Zone[]): Promise<void> {
  const res = await api.divideRow(cid.value, polygon, count)
  let n = spaceNumbers(base)
  const made: Zone[] = res.spaces.map((q, i) => ({
    id: -200000 - i, camera_id: cid.value, kind: 'space', label: `P-${String(++n).padStart(2, '0')}`,
    polygon: q.map((p) => [p[0], p[1]] as Pt), params: { tag: 'regular', auto: 'divide' },
  }))
  zones.value = [...base, ...made]
  if (divide.value) Object.assign(divide.value, { count: res.count, source: res.pitch_source })
}

async function runDivide(): Promise<void> {
  const z = pickedRow.value
  if (divideBusy.value || divide.value || auto.value) return
  if (!z) {
    toast.push(t('geom.divide_pick'), 'plain', 5000)
    return
  }
  divideBusy.value = true
  try {
    const before = JSON.stringify(zones.value)
    divide.value = { before, polygon: z.polygon.map((p) => [p[0], p[1]] as Pt), label: z.label, count: 0, source: '' }
    await applyDivide(divide.value.polygon, undefined, zones.value.filter((x) => x.id !== z.id))
    editor.value?.select(null)
  } catch (e) {
    divide.value = null
    toast.push(errorText(e), 'due')
  } finally {
    divideBusy.value = false
  }
}

async function recount(delta: number): Promise<void> {
  const d = divide.value
  if (!d || divideBusy.value) return
  const next = Math.min(60, Math.max(1, d.count + delta))
  if (next === d.count) return
  divideBusy.value = true
  try {
    const base = (JSON.parse(d.before) as Zone[]).filter((x) => !(x.kind === 'space' && x.label === d.label && x.polygon.length === 4))
    await applyDivide(d.polygon, next, base)
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    divideBusy.value = false
  }
}
function keepDivide(): void {
  if (!divide.value) return
  toast.push(t('geom.auto_kept'), 'ok')
  divide.value = null
}
function discardDivide(): void {
  if (!divide.value) return
  zones.value = JSON.parse(divide.value.before)
  divide.value = null
}
const divideSourceText = computed(() => {
  const src = divide.value?.source ?? ''
  if (src.includes('lines')) return t('geom.divide_from_lines')
  if (src === 'cars') return t('geom.divide_from_cars')
  if (src === 'default') return t('geom.divide_from_default')
  return ''
})

function refreshSnapshot(): void {
  // a nonce, not the 5 s bucket: a second click within 5 s must still fetch a new frame
  imageUrl.value = api.snapshotUrl(cid.value, Date.now())
}

function onKey(e: KeyboardEvent): void {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
    e.preventDefault()
    if (dirty.value && s.canAct) void save()
  }
}
function beforeUnload(e: BeforeUnloadEvent): void {
  if (dirty.value) e.preventDefault()
}
onMounted(() => {
  window.addEventListener('keydown', onKey)
  window.addEventListener('beforeunload', beforeUnload)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('beforeunload', beforeUnload)
})
onBeforeRouteLeave(() => (dirty.value ? window.confirm(t('geom.leave_q')) : true))
</script>

<template>
  <div class="page geo">
    <div class="page-head">
      <div class="title">
        <RouterLink :to="`/cameras/${id}`" class="text-link"><Icon name="left" :size="14" />{{ cam?.name ?? t('nav.cameras') }}</RouterLink>
        <h1>{{ t('geom.title') }}</h1>
      </div>
      <span v-if="dirty" class="chip warn">{{ t('geom.unsaved') }}</span>
      <span v-else-if="load.data.value" class="chip ok">{{ t('geom.all_saved') }}</span>
      <button class="btn" type="button" @click="refreshSnapshot"><Icon name="refresh" :size="16" />{{ t('geom.new_snapshot') }}</button>
      <button v-if="canAuto" class="btn" type="button" :disabled="autoBusy || !!auto || !s.canAct" :title="t('geom.auto_hint')" @click="runAuto">
        <Icon name="grid" :size="16" />{{ autoBusy ? t('geom.auto_running') : t('geom.auto') }}
      </button>
      <button v-if="canAuto" class="btn" type="button" :disabled="divideBusy || !!divide || !!auto || !s.canAct" :title="t('geom.divide_hint')" @click="runDivide">
        <Icon name="grid" :size="16" />{{ divideBusy && !divide ? t('geom.divide_running') : t('geom.divide') }}
      </button>
      <button class="btn btn-primary" type="button" :disabled="!dirty || saving || !s.canAct" @click="save">
        {{ saving ? t('common.saving') : t('common.save') }} <kbd>Ctrl S</kbd>
      </button>
    </div>
    <StateBlock :loading="load.loading.value && !load.data.value" :error="load.error.value" shape="frame" @retry="load.run()">
      <div v-if="auto" class="auto-bar surface-card" role="status">
        <div class="auto-txt">
          <strong>{{ t('geom.auto_proposed', { n: auto.spaces }) }}</strong>
          <span class="small muted">{{ t('geom.auto_review', { gaps: auto.gaps }) }}</span>
        </div>
        <button class="btn btn-primary" type="button" @click="keepAuto">{{ t('geom.auto_keep') }}</button>
        <button class="btn" type="button" @click="discardAuto">{{ t('geom.auto_discard') }}</button>
      </div>
      <div v-if="divide" class="auto-bar surface-card" role="status">
        <div class="auto-txt">
          <strong>{{ t('geom.divide_result', { n: divide.count }) }}</strong>
          <span v-if="divideSourceText" class="small muted">{{ divideSourceText }}</span>
        </div>
        <div class="stepper">
          <button class="btn" type="button" :disabled="divideBusy || divide.count <= 1" :aria-label="t('geom.divide_fewer')" :title="t('geom.divide_fewer')" @click="recount(-1)">−</button>
          <span class="count" aria-live="polite">{{ divide.count }}</span>
          <button class="btn" type="button" :disabled="divideBusy || divide.count >= 60" :aria-label="t('geom.divide_more')" :title="t('geom.divide_more')" @click="recount(1)">+</button>
        </div>
        <button class="btn btn-primary" type="button" :disabled="divideBusy" @click="keepDivide">{{ t('geom.auto_keep') }}</button>
        <button class="btn" type="button" :disabled="divideBusy" @click="discardDivide">{{ t('geom.auto_discard') }}</button>
      </div>
      <GeometryEditor
        ref="editor"
        v-model:zones="zones"
        :image-url="imageUrl"
        :camera-id="cid"
        :kinds="kinds"
        :defaults="ylDefaults"
      />
      <section class="copy surface-card">
        <h3>{{ t('geom.copy_title') }}</h3>
        <p class="small muted">{{ t('geom.copy_hint') }}</p>
        <div class="actions">
          <select v-model="copyTo" class="select copy-sel" :aria-label="t('geom.copy_target')">
            <option value="">{{ t('geom.copy_target') }}</option>
            <option v-for="c in otherCams" :key="c.id" :value="c.id">{{ c.name }}</option>
          </select>
          <button class="btn" type="button" :disabled="!copyTo || copying || !s.canAct" @click="copy">
            <Icon name="copy" :size="16" />{{ copying ? t('common.saving') : t('geom.copy_run') }}
          </button>
        </div>
      </section>
    </StateBlock>
  </div>
</template>

<style scoped>
.title {
  margin-right: auto;
}
.auto-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}
.auto-txt {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-right: auto;
}
.stepper {
  display: flex;
  align-items: center;
  gap: 8px;
}
.stepper .btn {
  min-width: 40px;
  justify-content: center;
  font-size: 18px;
}
.stepper .count {
  min-width: 2ch;
  text-align: center;
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}
.copy {
  margin-top: 24px;
  max-width: 640px;
}
.copy .actions {
  margin-top: 8px;
}
.copy-sel {
  width: auto;
  min-width: min(240px, 100%);
  max-width: 100%;
}
</style>
