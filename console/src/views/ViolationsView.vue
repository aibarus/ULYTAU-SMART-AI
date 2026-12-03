<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import type { Category, Violation, ViolationStatus, YellowKind } from '../api/types'
import { useLive } from '../stores/live'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import { errorText, useAsync } from '../lib/useAsync'
import { dayStart, formatDateTime, formatKzt, formatTime, groupDigits, startOfToday } from '../lib/format'
import { useWords } from '../lib/words'
import { YELLOW_KINDS } from '../lib/zones'
import CarPhoto from '../components/CarPhoto.vue'
import MetricCard from '../components/MetricCard.vue'
import StateBlock from '../components/StateBlock.vue'
import ZoneSwatch from '../components/ZoneSwatch.vue'
import Icon from '../components/Icon.vue'

// What a camera cannot know (ПДД: boarding, loading, a forced stop...) is why every case is reviewed.
const rejectReasons = ['passengers', 'loading', 'forced_stop', 'emergency', 'police', 'false_detection', 'other'] as const
const categories: Category[] = ['taxi', 'route', 'municipal', 'emergency']

const live = useLive()
const s = useSession()
const toast = useToast()
const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const { describe, zoneCode, duration, en } = useWords()

const status = ref<ViolationStatus | ''>('pending')
const cameraId = ref<number | ''>('')
const kind = ref<YellowKind | ''>('')
const dayFrom = ref('')
const dayTo = ref('')
const limit = ref(200)
const range = computed(() => ({
  from: dayFrom.value ? dayStart(dayFrom.value) : undefined,
  to: dayTo.value ? dayStart(dayTo.value) + 86400 : undefined,
}))
const query = computed(() => ({ status: status.value || undefined, camera_id: cameraId.value || undefined, ...range.value }))
const q = useAsync(() => api.violations({ ...query.value, limit: limit.value }))
const settings = useAsync(() => api.settings())
const stats = useAsync(() => {
  const from = startOfToday()
  return api.ylStats({ from, to: from + 86400 })
})
watch([status, cameraId, dayFrom, dayTo], () => {
  limit.value = 200
  void q.run()
})
watch(limit, () => void q.run())
watch(() => live.violationTick, () => {
  void q.run()
  void stats.run()
})

// The server filters by status, camera and dates; the marking kind is narrowed here.
const items = computed(() => (q.data.value?.items ?? []).filter((v) => !kind.value || v.zone_kind === kind.value))
const total = computed(() => q.data.value?.total ?? 0)
const selectedId = ref<number | null>(route.query.id ? Number(route.query.id) : null)
const current = computed<Violation | null>(() => items.value.find((v) => v.id === selectedId.value) ?? null)
watch(items, (list) => {
  if (!list.length) return
  if (!selectedId.value || !list.some((v) => v.id === selectedId.value)) selectedId.value = list[0].id
})
watch(selectedId, (id) => {
  rejecting.value = false
  if (id && Number(route.query.id) !== id) void router.replace({ query: { ...route.query, id } })
})

function select(delta: number): void {
  const i = items.value.findIndex((v) => v.id === selectedId.value)
  const next = items.value[Math.max(0, Math.min(items.value.length - 1, i + delta))]
  if (next) selectedId.value = next.id
}

// ----- decisions -----
const busy = ref(false)
const rejecting = ref(false)
const reason = ref('')
const reasonText = ref('')

function replace(v: Violation): void {
  if (!q.data.value) return
  q.data.value = { ...q.data.value, items: q.data.value.items.map((x) => (x.id === v.id ? v : x)) }
}
function advanceFrom(id: number): void {
  const list = items.value
  const i = list.findIndex((v) => v.id === id)
  const rest = list.filter((v) => v.id !== id)
  if (status.value === 'pending' && q.data.value) q.data.value = { items: rest, total: Math.max(0, q.data.value.total - 1) }
  selectedId.value = rest[Math.min(i, rest.length - 1)]?.id ?? null
  void live.loadPending()
  void stats.run()
}
async function confirm(): Promise<void> {
  const v = current.value
  if (!v || v.status !== 'pending' || busy.value) return
  busy.value = true
  try {
    replace(await api.confirmViolation(v.id))
    toast.push(t('yl.confirmed_toast', { what: `${zoneCode(v.zone_kind)} · ${describe(v)}` }), 'ok')
    advanceFrom(v.id)
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    busy.value = false
  }
}
async function reject(): Promise<void> {
  const v = current.value
  if (!v || !reason.value) return
  busy.value = true
  try {
    const r = reason.value === 'other' ? reasonText.value.trim() || 'other' : reason.value
    replace(await api.rejectViolation(v.id, r))
    toast.push(t('yl.rejected_toast'), 'ok')
    rejecting.value = false
    reason.value = ''
    reasonText.value = ''
    advanceFrom(v.id)
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    busy.value = false
  }
}
async function setCategory(ev: Event): Promise<void> {
  const v = current.value
  if (!v) return
  const val = (ev.target as HTMLSelectElement).value as Category | ''
  busy.value = true
  try {
    replace(await api.setViolationCategory(v.id, val || null))
    toast.push(t('cat.saved'), 'ok')
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    busy.value = false
  }
}
function reasonLabel(r: string | null): string {
  if (!r) return ''
  return (rejectReasons as readonly string[]).includes(r) ? t(`yl.reason.${r}`) : r
}

function onKey(e: KeyboardEvent): void {
  const el = e.target as HTMLElement | null
  if (el && (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA')) return
  if (e.ctrlKey || e.metaKey || e.altKey) return
  const k = e.key.toLowerCase()
  if (k === 'j' || k === 'arrowdown') { e.preventDefault(); select(1) }
  else if (k === 'k' || k === 'arrowup') { e.preventDefault(); select(-1) }
  else if (!s.canAct || current.value?.status !== 'pending') return
  else if (k === 'c') void confirm()
  else if (k === 'r') rejecting.value = true
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))

const mrp = computed(() => settings.data.value?.mrp_kzt ?? 4325)
function limitOf(v: Violation): number {
  const own = live.zoneById(v.zone_id)?.params.grace_s
  if (typeof own === 'number') return own
  const yl = settings.data.value?.yl
  if (!yl) return v.flagged_ts - v.started_ts
  return v.zone_kind === 'yellow_1_4' ? yl.grace_1_4 : v.zone_kind === 'yellow_1_10' ? yl.limit_1_10 : yl.grace_1_17
}
const tabs: { key: ViolationStatus | ''; label: string }[] = [
  { key: 'pending', label: 'enum.vstatus.pending' },
  { key: 'confirmed', label: 'enum.vstatus.confirmed' },
  { key: 'rejected', label: 'enum.vstatus.rejected' },
  { key: '', label: 'common.all' },
]
const statusTone = (st: ViolationStatus) => (st === 'confirmed' ? 'ok' : st === 'rejected' ? 'off' : 'warn')
const shot = (v: Violation) => v.snapshot_ids[1] ?? v.snapshot_ids[0]
const ylCameras = computed(() => live.cameras.filter((c) => c.modules.includes('yellow_line')))
const todayFines = computed(() => (stats.data.value?.confirmed ?? 0) * 5 * mrp.value)
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div class="spacer"><h1>{{ t('yl.title') }}</h1><p class="page-subtitle">{{ t('yl.subtitle') }}</p></div>
      <a class="btn" :href="api.violationsExportUrl(query, s.lang)" target="_blank" rel="noopener"><Icon name="download" :size="16" />{{ t('common.export_csv') }}</a>
    </header>

    <section class="metric-grid yl-metrics" :aria-label="t('yl.today')">
      <MetricCard :label="t('enum.vstatus.pending')" :value="live.pendingTotal || live.pending.length" icon="alerts" tone="warn" />
      <MetricCard :label="t('yl.confirmed_today')" :value="stats.data.value?.confirmed ?? null" icon="check" tone="due" :loading="stats.loading.value && !stats.data.value" />
      <MetricCard :label="t('yl.fines_today')" :value="stats.data.value ? formatKzt(todayFines) : null" icon="receipt" :loading="stats.loading.value && !stats.data.value"
        :detail="t('yl.fines_today_hint', { n: groupDigits(mrp) })" />
      <MetricCard :label="t('yl.rejected_today')" :value="stats.data.value?.rejected ?? null" icon="x" tone="ok" :loading="stats.loading.value && !stats.data.value" />
    </section>

    <div class="toolbar">
      <div class="field">
        <span>{{ t('common.status') }}</span>
        <div class="seg" role="group" :aria-label="t('common.status')">
          <button v-for="tb in tabs" :key="tb.key" type="button" :aria-pressed="status === tb.key" @click="status = tb.key">{{ t(tb.label) }}</button>
        </div>
      </div>
      <label class="field"><span>{{ t('common.camera') }}</span>
        <select v-model="cameraId" class="select">
          <option value="">{{ t('common.all_cameras') }}</option>
          <option v-for="c in ylCameras" :key="c.id" :value="c.id">{{ c.name }}</option>
        </select>
      </label>
      <label class="field"><span>{{ t('yl.marking') }}</span>
        <select v-model="kind" class="select">
          <option value="">{{ t('common.all') }}</option>
          <option v-for="k in YELLOW_KINDS" :key="k" :value="k">{{ en('zone', k) }}</option>
        </select>
      </label>
      <label class="field"><span>{{ t('yl.date_from') }}</span><input v-model="dayFrom" class="input" type="date" :max="dayTo || undefined" /></label>
      <label class="field"><span>{{ t('yl.date_to') }}</span><input v-model="dayTo" class="input" type="date" :min="dayFrom || undefined" /></label>
    </div>

    <div class="cols">
      <section class="listcol" :aria-label="t('yl.title')">
        <StateBlock
          :loading="q.loading.value && !q.data.value"
          :error="q.error.value"
          :empty="!!q.data.value && !items.length"
          :empty-title="status === 'pending' ? t('yl.queue_empty') : t('yl.none_found')"
          :empty-text="status === 'pending' ? t('yl.queue_empty_text') : undefined"
          :icon="status === 'pending' ? 'check' : 'search'"
          @retry="q.run()"
        >
          <ul class="vlist" role="listbox" :aria-label="t('yl.title')" :title="t('yl.k_list')">
            <li v-for="v in items" :key="v.id" role="option" :aria-selected="v.id === selectedId">
              <button type="button" class="vrow" :class="{ sel: v.id === selectedId }" @click="selectedId = v.id">
                <CarPhoto :snapshot-id="shot(v)" />
                <span class="vmain">
                  <span class="line1">
                    <span class="code mono">{{ zoneCode(v.zone_kind) }}</span>
                    <b class="ell">{{ describe(v) }}</b>
                  </span>
                  <span class="small muted ell">{{ live.byId.get(v.camera_id)?.name }} · {{ duration(v.duration_s) }}</span>
                  <span class="small muted"><span class="mono">{{ formatDateTime(v.flagged_ts) }}</span></span>
                  <span class="tags">
                    <span v-if="status === ''" class="chip" :class="statusTone(v.status)">{{ en('vstatus', v.status) }}</span>
                    <span v-if="v.repeat" class="chip due">{{ t('yl.repeat') }}</span>
                    <span v-if="v.category" class="chip plain accent">{{ en('category', v.category) }}</span>
                  </span>
                </span>
              </button>
            </li>
          </ul>
          <div v-if="total" class="more small muted">
            <span class="num">{{ t('yl.shown_of', { n: items.length, total }) }}</span>
            <button v-if="(q.data.value?.items.length ?? 0) < total" type="button" class="btn btn-s" @click="limit += 200">{{ t('yl.show_more') }}</button>
          </div>
        </StateBlock>
      </section>

      <section class="surface-card review" :aria-label="t('yl.review')">
        <p v-if="!current" class="nosel muted">{{ items.length ? t('yl.pick') : t('yl.nothing_selected') }}</p>
        <template v-else>
          <header class="card-head">
            <div>
              <h2 class="zone-title">
                <ZoneSwatch :kind="current.zone_kind" :width="40" />
                <span class="mono">{{ zoneCode(current.zone_kind) }}</span>
                <span>{{ t(`yl.rule_${current.zone_kind}`) }}</span>
              </h2>
              <p>{{ live.byId.get(current.camera_id)?.name }} · {{ live.byId.get(current.camera_id)?.location }} · {{ current.zone_label }}</p>
            </div>
            <a class="btn btn-s" :href="api.evidenceUrl(current.id, s.lang)" target="_blank" rel="noopener"><Icon name="pdf" :size="15" />{{ t('yl.evidence_pdf') }}</a>
          </header>

          <div class="shots">
            <figure>
              <img :src="api.photoUrl(current.snapshot_ids[0], 'frame')" alt="" />
              <figcaption class="small muted">{{ t('yl.before') }} <b class="mono">{{ formatTime(current.started_ts, true) }}</b></figcaption>
            </figure>
            <figure>
              <img :src="api.photoUrl(shot(current), 'frame')" alt="" />
              <figcaption class="small muted">{{ t('yl.after') }} <b class="mono">{{ formatTime(current.flagged_ts, true) }}</b></figcaption>
            </figure>
          </div>

          <div class="facts">
            <CarPhoto :snapshot-id="shot(current)" class="carcrop" />
            <div class="fact-text">
              <p class="type-section">{{ t('yl.stood_of', { d: duration(current.duration_s), l: duration(limitOf(current)) }) }}</p>
              <p class="desc">{{ describe(current) }}</p>
              <p class="tags">
                <span v-if="current.repeat" class="chip due">{{ t('yl.repeat') }}</span>
                <span v-if="current.plate" class="chip plain mono">{{ current.plate }}</span>
                <span v-else class="chip plain">{{ t('yl.no_plate') }}</span>
              </p>
              <p class="small muted">{{ current.ended_ts ? t('yl.left_at', { t: formatTime(current.ended_ts) }) : t('yl.left_still') }}</p>
              <label v-if="s.canAct" class="field cat">
                <span>{{ t('yl.exemption') }}</span>
                <select class="select" :value="current.category ?? ''" :disabled="busy" @change="setCategory">
                  <option value="">{{ t('cat.none') }}</option>
                  <option v-for="c in categories" :key="c" :value="c">{{ en('category', c) }}</option>
                </select>
              </label>
              <p v-else-if="current.category" class="small">{{ t('cat.label') }}: {{ en('category', current.category) }}</p>
            </div>
            <div class="fine">
              <span class="small muted">{{ t('yl.fine_ref') }}</span>
              <b class="type-stat num">{{ formatKzt(current.fine_kzt) }}</b>
              <span class="small muted num">{{ current.fine_mrp }} {{ t('yl.mrp') }} × {{ groupDigits(mrp) }} ₸</span>
            </div>
          </div>
          <p class="small muted legal">{{ t('yl.legal_note') }}</p>

          <footer v-if="current.status === 'pending' && s.canAct" class="decide">
            <template v-if="!rejecting">
              <button class="btn btn-primary" type="button" :disabled="busy" :title="t('yl.k_key', { k: 'C' })" @click="confirm">
                <Icon name="check" :size="16" />{{ t('yl.confirm') }} <kbd>C</kbd>
              </button>
              <button class="btn" type="button" :disabled="busy" :title="t('yl.k_key', { k: 'R' })" @click="rejecting = true">
                <Icon name="x" :size="16" />{{ t('yl.reject') }} <kbd>R</kbd>
              </button>
            </template>
            <form v-else class="reject" @submit.prevent="reject">
              <p class="label">{{ t('yl.reject_why') }}</p>
              <div class="reasons">
                <label v-for="r in rejectReasons" :key="r" class="reason" :class="{ on: reason === r }">
                  <input v-model="reason" type="radio" name="reason" :value="r" class="sr-only" />{{ t(`yl.reason.${r}`) }}
                </label>
              </div>
              <input v-if="reason === 'other'" v-model="reasonText" class="input" :placeholder="t('yl.reason_text')" />
              <div class="actions">
                <button class="btn btn-primary" type="submit" :disabled="!reason || busy">{{ t('yl.reject_confirm') }}</button>
                <button class="btn btn-quiet" type="button" @click="rejecting = false">{{ t('common.cancel') }}</button>
              </div>
            </form>
          </footer>
          <footer v-else-if="current.status !== 'pending'" class="decided">
            <span class="chip" :class="statusTone(current.status)">{{ en('vstatus', current.status) }}</span>
            <span v-if="current.reject_reason" class="muted">{{ reasonLabel(current.reject_reason) }}</span>
          </footer>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.yl-metrics { margin-bottom: 24px; }
.toolbar .field { min-width: 150px; }
.toolbar .seg { min-height: var(--control-h); align-items: center; }
.cols { display: grid; grid-template-columns: minmax(300px, 380px) minmax(0, 1fr); gap: 20px; align-items: start; }
.listcol { position: sticky; top: calc(var(--top-height) + 16px); display: flex; flex-direction: column; max-height: calc(100dvh - var(--top-height) - 32px); }
.vlist { display: grid; gap: 8px; margin: 0; padding: 0 2px 2px 0; overflow-y: auto; list-style: none; }
.vrow {
  display: grid;
  grid-template-columns: 76px minmax(0, 1fr);
  gap: 12px;
  width: 100%;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: var(--r-m);
  background: var(--surface);
  color: var(--ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--motion), border-color var(--motion);
}
.vrow:hover { background: var(--hover); }
.vrow.sel { border-color: var(--accent-line); background: var(--accent-soft); }
.vmain { display: grid; gap: 2px; min-width: 0; }
.line1 { display: flex; align-items: center; gap: 8px; min-width: 0; }
.ell { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.code {
  flex: none;
  padding: 0 6px;
  border-radius: 4px;
  background: var(--zone-yellow);
  color: rgb(var(--zone-halo-rgb));
  font-size: var(--fs-xs);
  font-weight: var(--weight-bold);
}
.tags { display: flex; flex-wrap: wrap; gap: 4px 6px; }
.tags:empty { display: none; }
.tags .chip { font-size: var(--fs-xs); }
.more { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 2px 0; }
.review { min-width: 0; }
.nosel { padding: 40px 0; text-align: center; }
.zone-title { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.shots { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
figure { margin: 0; }
.shots img { display: block; width: 100%; aspect-ratio: 16 / 9; object-fit: cover; border-radius: var(--r-s); background: var(--sunken); }
figcaption { margin-top: 4px; }
.facts { display: grid; grid-template-columns: 140px minmax(0, 1fr) auto; gap: 16px; align-items: start; margin-top: 16px; }
.carcrop { width: 140px; }
.fact-text { display: grid; gap: 6px; min-width: 0; }
.desc { color: var(--ink-2); font-size: var(--fs-l); }
.cat { max-width: 260px; margin-top: 4px; }
.fine { display: grid; justify-items: end; gap: 2px; padding: 12px 16px; border-radius: var(--r-m); background: var(--due-soft); }
.fine b { color: var(--due); }
.legal { margin-top: 12px; }
.decide, .decided { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-top: 16px; padding-top: 16px; border-top: 1px solid var(--line); }
/* The decision is the one thing to do on this screen: keep it in reach on a short monitor. */
.decide { position: sticky; bottom: 0; z-index: 2; background: var(--surface); padding-bottom: 4px; }
.reject { display: grid; gap: 10px; width: 100%; }
.reasons { display: flex; flex-wrap: wrap; gap: 6px; }
.reason {
  display: inline-flex;
  align-items: center;
  min-height: var(--control-h-s);
  padding: 0 12px;
  border: 1px solid var(--line-strong);
  border-radius: var(--r-pill);
  font-size: var(--fs-s);
  font-weight: var(--weight-medium);
  cursor: pointer;
}
.reason.on { border-color: var(--accent-line); background: var(--accent-soft); color: var(--ink); }
.reason:focus-within { outline: 2px solid var(--focus); }
@media (max-width: 1180px) {
  .facts { grid-template-columns: 120px minmax(0, 1fr); }
  .carcrop { width: 120px; }
  .fine { grid-column: 1 / -1; justify-items: start; }
}
@media (max-width: 900px) {
  .cols { grid-template-columns: minmax(0, 1fr); }
  .listcol { position: static; max-height: 440px; }
}
@media (max-width: 520px) {
  .shots { grid-template-columns: 1fr; }
}
</style>
