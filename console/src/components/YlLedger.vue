<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useLive } from '../stores/live'
import { formatTime } from '../lib/format'
import { useWords } from '../lib/words'
import CarPhoto from './CarPhoto.vue'
import Icon from './Icon.vue'
import StateBlock from './StateBlock.vue'

// Violations waiting for an operator's decision, beside the video. Who is standing in a zone right now is
// already on the video (timers over the cars), so it is not repeated here.
const props = defineProps<{ cameraId?: number; limit?: number }>()
const live = useLive()
const { t } = useI18n()
const { zoneCode, duration, describe } = useWords()
const now = ref(Date.now() / 1000)
const tick = window.setInterval(() => (now.value = Date.now() / 1000), 1000)
// ended_ts of a still-standing car arrives with the next reload: keep the list fresh without waiting for an event
const refresh = window.setInterval(() => {
  if (live.pending.some((v) => !v.ended_ts)) void live.loadPending()
}, 20000)
onBeforeUnmount(() => {
  window.clearInterval(tick)
  window.clearInterval(refresh)
})

const queue = computed(() => live.pending.filter((v) => !props.cameraId || v.camera_id === props.cameraId))
const shown = computed(() => queue.value.slice(0, props.limit ?? 50))
const stood = (v: { started_ts: number; ended_ts: number | null; duration_s: number }) =>
  v.ended_ts ? v.duration_s : now.value - v.started_ts
</script>

<template>
  <section class="yl-ledger" :aria-label="t('yl.queue')">
    <header class="card-head">
      <div>
        <h2>{{ t('yl.queue') }} <span v-if="queue.length" class="chip due num">{{ cameraId ? queue.length : live.pendingTotal || queue.length }}</span></h2>
        <p>{{ t('yl.queue_hint') }}</p>
      </div>
      <RouterLink to="/yellow-line" class="text-link">{{ t('yl.see_all') }}<Icon name="chevron" :size="15" /></RouterLink>
    </header>
    <StateBlock
      :loading="live.pendingLoading && !queue.length"
      :error="live.pendingError"
      :empty="!queue.length"
      :empty-title="t('yl.queue_empty')" icon="check"
      :empty-text="t('yl.queue_empty_text')"
      :rows="3"
      @retry="live.loadPending()"
    >
      <ul class="queue">
        <li v-for="v in shown" :key="v.id">
          <RouterLink :to="{ path: '/yellow-line', query: { id: v.id } }" class="qrow">
            <CarPhoto :snapshot-id="v.snapshot_ids[1] ?? v.snapshot_ids[0]" />
            <span class="qmain">
              <span class="qtop"><span class="code mono">{{ zoneCode(v.zone_kind) }}</span><b class="num">{{ duration(stood(v)) }}</b></span>
              <span class="small ell">{{ describe(v) }}</span>
              <span class="small muted ell">
                <template v-if="!cameraId">{{ live.byId.get(v.camera_id)?.name }} · </template>
                <span class="mono">{{ formatTime(v.flagged_ts) }}</span> ·
                {{ v.ended_ts ? t('yl.left_at', { t: formatTime(v.ended_ts) }) : t('yl.still_there') }}
              </span>
            </span>
          </RouterLink>
        </li>
      </ul>
    </StateBlock>
  </section>
</template>

<style scoped>
.card-head h2 { display: flex; align-items: center; gap: 8px; }
.queue { display: grid; gap: 8px; margin: 0; padding: 0; list-style: none; }
.qrow {
  display: grid;
  grid-template-columns: 64px minmax(0, 1fr);
  gap: 10px;
  align-items: center;
  padding: 8px;
  border: 1px solid var(--line);
  border-radius: var(--r-s);
  color: inherit;
  text-decoration: none;
}
.qrow:hover { background: var(--hover); }
.qmain { display: grid; gap: 1px; min-width: 0; }
.qtop { display: flex; align-items: center; gap: 8px; }
.code {
  padding: 0 6px;
  border-radius: 4px;
  background: var(--zone-yellow);
  color: rgb(var(--zone-halo-rgb));
  font-size: var(--fs-xs);
  font-weight: var(--weight-bold);
}
.ell { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
