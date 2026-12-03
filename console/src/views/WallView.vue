<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useLive } from '../stores/live'
import { useSession } from '../stores/session'
import CameraFeedCard from '../components/CameraFeedCard.vue'
import HealthStrip from '../components/HealthStrip.vue'
import StateBlock from '../components/StateBlock.vue'
import Icon from '../components/Icon.vue'
import YlLedger from '../components/YlLedger.vue'
import ZoneSwatch from '../components/ZoneSwatch.vue'

const live = useLive()
const s = useSession()
const { t } = useI18n()
const layouts = [1, 4, 9, 16]

function pref(key: string, fallback: string): string {
  try {
    return localStorage.getItem(key) ?? fallback
  } catch {
    return fallback
  }
}
const storedSize = Number(pref('console.wall.size', '4'))
const size = ref(layouts.includes(storedSize) ? storedSize : 4)
const group = ref(pref('console.wall.group', ''))
const page = ref(0)
watch([size, group], ([a, b]) => {
  page.value = 0
  try {
    localStorage.setItem('console.wall.size', String(a))
    localStorage.setItem('console.wall.group', b)
  } catch {
    /* storage blocked */
  }
})
watch(() => live.groups, (groups) => {
  if (live.loaded && group.value && !groups.some((item) => item.name === group.value)) group.value = ''
}, { immediate: true })

const visible = computed(() => {
  const selected = live.groups.find((item) => item.name === group.value)
  return live.cameras.filter((camera) => !selected || selected.camera_ids.includes(camera.id))
})
const pages = computed(() => Math.max(1, Math.ceil(visible.value.length / size.value)))
const shown = computed(() => visible.value.slice(page.value * size.value, (page.value + 1) * size.value))
const cols = computed(() => Math.sqrt(size.value))
const problems = computed(() => visible.value.filter((camera) => camera.enabled && camera.health.state !== 'online'))
/** The yellow-line review queue sits beside the tiles when a shown camera watches yellow markings. */
const hasYl = computed(() => visible.value.some((camera) => camera.modules.includes('yellow_line')))
const online = computed(() => visible.value.filter((camera) => camera.enabled && camera.health.state === 'online').length)
watch(pages, (count) => { if (page.value >= count) page.value = count - 1 })
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div class="spacer"><h1>{{ t('nav.wall') }}</h1><p class="page-subtitle">{{ t('wall.subtitle') }}</p></div>
      <RouterLink v-if="s.isAdmin" to="/cameras/new" class="btn btn-primary"><Icon name="plus" :size="17" />{{ t('cameras.add') }}</RouterLink>
    </header>

    <div class="toolbar feed-tools">
      <label class="field group-field">
        <span>{{ t('wall.group') }}</span>
        <select v-model="group" class="select">
          <option value="">{{ t('wall.all_groups') }}</option>
          <option v-for="item in live.groups" :key="item.name" :value="item.name">{{ item.name }} ({{ item.camera_ids.length }})</option>
        </select>
      </label>
      <div class="field">
        <span>{{ t('wall.grid') }}</span>
        <div class="seg" role="group" :aria-label="t('wall.grid')">
          <button v-for="n in layouts" :key="n" type="button" :aria-pressed="size === n" :aria-label="t('wall.grid_n', { n })"
            :title="t('wall.grid_n', { n })" @click="size = n">{{ n }}</button>
        </div>
      </div>
      <div v-if="pages > 1" class="pager">
        <button class="btn btn-s btn-icon" type="button" :disabled="page === 0" :aria-label="t('common.prev')" @click="page--"><Icon name="left" :size="15" /></button>
        <span class="num small">{{ page + 1 }} / {{ pages }}</span>
        <button class="btn btn-s btn-icon" type="button" :disabled="page >= pages - 1" :aria-label="t('common.next')" @click="page++"><Icon name="chevron" :size="15" /></button>
      </div>
      <span class="spacer" />
      <span v-if="live.loaded" class="chip ok">{{ t('wall.online_total', { online, total: visible.length }) }}</span>
    </div>

    <HealthStrip v-if="problems.length" :cameras="problems" class="health" />
    <StateBlock :loading="live.loading && !live.loaded" :error="live.error" :empty="live.loaded && !visible.length"
      shape="tiles" :rows="4" icon="camera" :empty-title="t(live.cameras.length ? 'wall.none_in_group' : 'wall.no_cameras')"
      :empty-text="live.cameras.length ? undefined : t('wall.no_cameras_text')" @retry="live.loadCameras()">
      <template v-if="s.isAdmin || live.cameras.length" #empty-action>
        <button v-if="live.cameras.length" class="btn" type="button" @click="group = ''">{{ t('wall.all_groups') }}</button>
        <RouterLink v-else to="/cameras/new" class="btn btn-primary">{{ t('cameras.add_first') }}</RouterLink>
      </template>
      <details class="overlay-key">
        <summary>{{ t('wall.overlay_legend') }}</summary>
        <ul>
          <li><span class="sample outline" />{{ t('wall.overlay_space') }}</li>
          <li><span class="sample parked" />{{ t('wall.overlay_parked') }}</li>
          <li><span class="sample billable" />{{ t('wall.overlay_billable') }}</li>
          <template v-if="hasYl">
            <li><ZoneSwatch kind="yellow_1_4" :width="26" />{{ t('wall.overlay_yl_1_4') }}</li>
            <li><ZoneSwatch kind="yellow_1_10" :width="26" />{{ t('wall.overlay_yl_1_10') }}</li>
            <li><ZoneSwatch kind="yellow_1_17" :width="26" />{{ t('wall.overlay_yl_1_17') }}</li>
            <li><span class="sample yl-count" />{{ t('cameras.legend_count') }}</li>
            <li><span class="sample yl-due" />{{ t('cameras.legend_due') }}</li>
          </template>
        </ul>
      </details>
      <div class="wall-body" :class="{ 'has-rail': hasYl }">
        <div class="tiles" :style="{ '--cols': cols }">
          <CameraFeedCard v-for="camera in shown" :key="camera.id" :camera="camera" :compact="size > 1" />
        </div>
        <aside v-if="hasYl" class="surface-card yl-rail"><YlLedger :limit="8" /></aside>
      </div>
    </StateBlock>
  </div>
</template>

<style scoped>
.feed-tools { align-items: flex-end; }
.feed-tools .seg { min-height: var(--control-h); }
.feed-tools .chip { align-self: center; }
.group-field { max-width: min(270px, 100%); }
.pager { display: flex; gap: 8px; align-items: center; min-height: var(--control-h); }
.health { margin-bottom: 16px; }
.overlay-key { margin-bottom: 16px; color: var(--muted-on-ground); font-size: var(--fs-s); }
.overlay-key summary { width: fit-content; cursor: pointer; color: var(--ink-2); font-weight: var(--weight-semibold); }
.overlay-key ul { display: flex; flex-wrap: wrap; gap: 8px 16px; margin: 8px 0 0; padding: 0; list-style: none; }
.overlay-key li { display: flex; align-items: center; gap: 6px; }
.sample { width: 15px; height: 11px; flex: none; border: 2px solid var(--line-field); border-radius: 3px; }
.sample.parked { border-color: var(--frame-ok); background: var(--ok-soft); }
.sample.billable { border-color: var(--frame-paid); background: var(--paid-soft); }
.sample.yl-count { border-color: var(--zone-count); background: rgb(var(--zone-count-rgb) / 0.2); }
.sample.yl-due { border-color: var(--zone-due); background: rgb(var(--zone-due-rgb) / 0.2); }
.tiles { display: grid; grid-template-columns: repeat(var(--cols), minmax(0, 1fr)); gap: 16px; }
.wall-body.has-rail { display: grid; grid-template-columns: minmax(0, 1fr) minmax(260px, 22%); gap: 20px; align-items: start; }
.yl-rail { position: sticky; top: calc(var(--top-height) + 16px); max-height: calc(100dvh - var(--top-height) - 32px); overflow-y: auto; }
@media (max-width: 1100px) {
  .wall-body.has-rail { grid-template-columns: minmax(0, 1fr); }
  .yl-rail { position: static; max-height: none; }
}
@media (max-width: 1240px) {
  .tiles { grid-template-columns: repeat(min(var(--cols), 3), minmax(0, 1fr)); }
}
@media (max-width: 860px) {
  .tiles { grid-template-columns: repeat(min(var(--cols), 2), minmax(0, 1fr)); }
}
@media (max-width: 560px) {
  .tiles { grid-template-columns: minmax(0, 1fr); }
  .feed-tools > .spacer { display: none; }
}
</style>
