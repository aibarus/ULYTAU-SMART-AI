<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { Camera } from '../api/types'
import { formatTime } from '../lib/format'

defineProps<{ cameras: Camera[] }>()
const { t } = useI18n()

function tone(c: Camera): string {
  if (!c.enabled) return 'off'
  return { online: 'ok', connecting: 'warn', offline: 'due', disabled: 'off', error: 'due' }[c.health.state]
}
function fresh(c: Camera): string {
  if (!c.health.last_frame_ts) return '—'
  const age = Date.now() / 1000 - c.health.last_frame_ts
  return age < 5 ? t('health.now') : formatTime(c.health.last_frame_ts, true)
}
</script>

<template>
  <ul class="strip" :aria-label="t('health.strip')">
    <li v-for="c in cameras" :key="c.id">
      <RouterLink :to="`/cameras/${c.id}`" class="cell" :class="`h-${tone(c)}`" :title="c.name">
        <span class="sq" />
        <span class="name">{{ c.name }}</span>
        <span v-if="c.enabled && c.health.state === 'online'" class="mono m">{{ c.health.fps.toFixed(1) }} {{ t('health.fps') }} · {{ c.health.latency_ms }} {{ t('health.ms') }} · {{ fresh(c) }}</span>
        <span v-else class="m" :title="c.health.error ?? undefined">{{ t(`health.${c.enabled ? c.health.state : 'disabled'}`) }}</span>
      </RouterLink>
    </li>
  </ul>
</template>

<style scoped>
.strip {
  display: flex;
  gap: 6px;
  margin: 0;
  padding: 0 0 2px;
  list-style: none;
  overflow-x: auto;
  scrollbar-width: thin;
}
.cell {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 32px;
  padding: 4px 10px;
  border: 1px solid var(--line);
  border-radius: var(--r-s);
  background: var(--surface);
  font-size: var(--fs-s);
  text-decoration: none;
  white-space: nowrap;
}
.cell:hover {
  border-color: var(--line-strong);
}
.sq {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: currentColor;
}
.name {
  font-weight: var(--weight-semibold);
  color: var(--ink);
  max-width: 190px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.m {
  color: var(--muted);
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
.h-warn .m,
.h-due .m {
  color: inherit;
  font-weight: var(--weight-semibold);
}
</style>
