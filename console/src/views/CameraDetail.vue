<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import { useLive } from '../stores/live'
import { useSession } from '../stores/session'
import { useAsync } from '../lib/useAsync'
import { formatTime } from '../lib/format'
import { useWords } from '../lib/words'
import LiveFrame from '../components/LiveFrame.vue'
import YlLedger from '../components/YlLedger.vue'
import FullscreenButton from '../components/FullscreenButton.vue'
import SpaceTable from '../components/SpaceTable.vue'
import SpacePanel from '../components/SpacePanel.vue'
import StateBlock from '../components/StateBlock.vue'
import ReceiptSheet from '../components/ReceiptSheet.vue'
import ZoneSwatch from '../components/ZoneSwatch.vue'
import Icon from '../components/Icon.vue'

const props = defineProps<{ id: string }>()
const live = useLive()
const s = useSession()
const { t } = useI18n()
const { en, describe, zoneCode } = useWords()
const cid = computed(() => Number(props.id))
const cam = computed(() => live.byId.get(cid.value))
const zones = computed(() => live.zones[cid.value] ?? [])
const receipt = ref<number | null>(null)
const space = ref<number | null>(null)
const hover = ref<number | null>(null)
const showZones = ref(true)
const frameStage = ref<HTMLElement>()
const recent = useAsync(() => api.history({ camera_id: cid.value, limit: 12 }))
watch(cid, () => {
  space.value = null
  void recent.run()
})
watch(() => live.violationTick, () => void recent.run())

const hasPk = computed(() => !!cam.value?.modules.includes('parking'))
const hasYl = computed(() => !!cam.value?.modules.includes('yellow_line'))
const yellowKinds = ['yellow_1_4', 'yellow_1_10', 'yellow_1_17'] as const
const health = computed(() => (cam.value?.enabled ? cam.value.health.state : 'disabled'))
const tone = computed(() => ({ online: 'ok', connecting: 'warn', offline: 'due', disabled: 'off', error: 'due' })[health.value])
/** "1.4 · у светофора" is drawn as code + name; a name that only repeats the code is dropped. */
function zoneName(label: string, kind: string): string {
  const code = zoneCode(kind)
  const rest = code ? label.replace(new RegExp(`^${code.replace('.', '\\.')}\\s*[·:-]?\\s*`), '') : label
  return rest === code ? '' : rest
}
</script>

<template>
  <div class="page detail">
    <StateBlock
      :loading="live.loading && !live.loaded"
      :error="live.error"
      :empty="live.loaded && !cam"
      :empty-title="t('cameras.not_found')" icon="camera"
      shape="frame"
      @retry="live.loadCameras()"
    >
      <template #empty-action>
        <RouterLink to="/cameras" class="btn">{{ t('nav.cameras') }}</RouterLink>
      </template>
      <template v-if="cam">
        <div class="page-head">
          <div class="title">
            <RouterLink to="/live" class="text-link back"><Icon name="left" :size="14" />{{ t('nav.wall') }}</RouterLink>
            <h1>{{ cam.name }}</h1>
            <p class="small muted">
              {{ cam.location }}
              <span class="state" :class="`h-${tone}`"><span class="dot" />{{ t(`health.${health}`) }}<template v-if="health === 'online'"> · <span class="mono">{{ Math.round(cam.health.fps) }} {{ t('health.fps') }}</span></template></span>
            </p>
          </div>
          <label class="check small"><input v-model="showZones" type="checkbox" />{{ t('cameras.show_zones') }}</label>
          <FullscreenButton :target="frameStage" />
          <RouterLink :to="`/cameras/${cam.id}/geometry`" class="btn btn-s"><Icon name="polygon" :size="14" />{{ t('cameras.draw') }}</RouterLink>
          <RouterLink v-if="s.isAdmin" :to="`/cameras/${cam.id}/edit`" class="btn btn-s btn-quiet"><Icon name="edit" :size="14" />{{ t('common.edit') }}</RouterLink>
        </div>

        <div class="cols">
          <div class="left">
            <div ref="frameStage" class="fullscreen-stage">
              <LiveFrame
                :camera="cam"
                :zones="showZones ? zones : []"
                :tracks="live.camTracks(cam.id)"
                :sessions="live.camSessions(cam.id)"
              />
            </div>
            <ul v-if="showZones && zones.some((z) => z.kind.startsWith('yellow_'))" class="yl-legend small" :aria-label="t('cameras.legend_title')">
              <li v-for="k in yellowKinds" :key="k" :title="t(`yl.rule_${k}`)">
                <ZoneSwatch :kind="k" /><b class="mono">{{ zoneCode(k) }}</b><span class="muted">{{ t(`cameras.legend_${k.slice(7)}`) }}</span>
              </li>
              <li><i class="yl-dot count" />{{ t('cameras.legend_count') }}</li>
              <li><i class="yl-dot due" />{{ t('cameras.legend_due') }}</li>
            </ul>
            <p class="small muted source-note">{{ t(cam.source_type === 'file' ? 'wall.recorded' : 'shell.live') }}</p>

            <section v-if="hasPk" class="section">
              <SpaceTable :camera-id="cam.id" :selected="space" @select="space = $event" />
            </section>

            <section class="section">
              <div class="sec-row">
                <h2>{{ t('cameras.recent_events') }}</h2>
                <RouterLink :to="{ path: '/history', query: { camera_id: cam.id } }" class="small">{{ t('history.open') }}</RouterLink>
              </div>
              <StateBlock
                :loading="recent.loading.value && !recent.data.value"
                :error="recent.error.value"
                :empty="!!recent.data.value && !recent.data.value.items.length"
                :empty-title="t('history.empty')" icon="history"
                :rows="4"
                @retry="recent.run()"
              >
                <table class="table tight ev">
                  <thead>
                    <tr><th>{{ t('common.time') }}</th><th>{{ t('history.reason') }}</th><th>{{ t('common.vehicle') }}</th><th>{{ t('history.zone') }}</th></tr>
                  </thead>
                  <tbody>
                    <tr v-for="p in recent.data.value?.items ?? []" :key="p.id" @mouseenter="hover = p.id" @mouseleave="hover = null" @focusin="hover = p.id" @focusout="hover = null">
                      <td class="mono">{{ formatTime(p.ts, true) }}</td>
                      <td>{{ en('reason', p.reason) }}</td>
                      <td class="carcell">
                        <RouterLink :to="{ path: '/history', query: { camera_id: cam.id } }">{{ describe(p) }}</RouterLink>
                        <img v-if="hover === p.id" :src="api.photoUrl(p.id, 'car')" alt="" class="peek" />
                      </td>
                      <td class="muted">{{ live.zoneById(p.zone_id)?.label ?? '—' }}</td>
                    </tr>
                  </tbody>
                </table>
              </StateBlock>
            </section>

            <section class="section">
              <h2>{{ t('cameras.zones') }}</h2>
              <p v-if="!zones.length" class="muted">
                {{ t('cameras.no_zones_long') }}
                <RouterLink :to="`/cameras/${cam.id}/geometry`">{{ t('cameras.draw') }}</RouterLink>
              </p>
              <ul v-else class="zlist">
                <li v-for="z in zones.filter((x) => x.kind !== 'space')" :key="z.id">
                  <ZoneSwatch :kind="z.kind" />
                  <b class="num">{{ zoneCode(z.kind) || en('zone', z.kind) }}</b>
                  <span>{{ zoneName(z.label, z.kind) }}</span>
                  <span v-if="typeof z.params.grace_s === 'number'" class="small muted num">{{ t('geom.limit_s', { n: z.params.grace_s }) }}</span>
                </li>
                <li v-if="zones.some((x) => x.kind === 'space')" class="muted small">{{ t('cameras.spaces_n', { n: zones.filter((x) => x.kind === 'space').length }) }}</li>
              </ul>
            </section>
          </div>
          <aside class="rail">
            <SpacePanel
              v-if="hasPk && space"
              :key="space"
              :camera-id="cam.id"
              :zone-id="space"
              @close="space = null"
              @receipt="receipt = $event"
            />
            <template v-else>
              <YlLedger v-if="hasYl" :camera-id="cam.id" />
              <p v-if="hasPk" class="muted small" :class="{ sep: hasYl }">{{ t('pk.pick_space_table') }}</p>
              <p v-if="!hasPk && !hasYl" class="muted small">{{ t('cameras.no_module_here') }}</p>
            </template>
          </aside>
        </div>
      </template>
    </StateBlock>
    <ReceiptSheet v-if="receipt" :session-id="receipt" @close="receipt = null" />
  </div>
</template>

<style scoped>
.source-note { margin-top: 8px; }
.yl-legend { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 16px; margin: 10px 0 0; padding: 0; list-style: none; }
.yl-legend li { display: inline-flex; align-items: center; gap: 6px; }
.yl-dot { width: 10px; height: 10px; border-radius: 3px; box-shadow: 0 0 0 1px rgb(var(--zone-halo-rgb) / 0.5); }
.yl-dot.count { background: var(--zone-count); }
.yl-dot.due { background: var(--zone-due); }
.title {
  margin-right: auto;
}
.back {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  text-decoration: none;
  margin-bottom: 2px;
}
.cols {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 360px;
  gap: 16px;
  align-items: start;
}
.state {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-left: 10px;
  font-weight: var(--weight-semibold);
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: currentColor;
}
.h-ok {
  color: var(--ok);
}
.h-warn {
  color: var(--warn);
}
.h-due {
  color: var(--due);
}
.h-off {
  color: var(--offline);
}
.tight {
  font-size: var(--fs-s);
}
.tight th,
.tight td {
  padding: 5px 8px;
  position: static;
}
.carcell {
  position: relative;
}
.peek {
  position: absolute;
  left: 0;
  bottom: calc(100% + 4px);
  z-index: 5;
  width: 160px;
  aspect-ratio: 4 / 3;
  object-fit: cover;
  border-radius: var(--r-s);
  box-shadow: var(--shadow-pop);
  background: var(--sunken);
  pointer-events: none;
}
.zlist {
  list-style: none;
  margin: 0;
  padding: 0;
}
.zlist li {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 0;
  border-bottom: 1px solid var(--line);
  flex-wrap: wrap;
}
.sec-row {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 10px;
}
.rail {
  position: sticky;
  top: 60px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: var(--r-m);
  background: var(--surface);
  max-height: calc(100vh - 72px);
  overflow-y: auto;
}
.sep {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
}
@media (max-width: 1000px) {
  .cols {
    grid-template-columns: minmax(0, 1fr);
  }
  .rail {
    position: static;
    max-height: none;
  }
}
</style>
