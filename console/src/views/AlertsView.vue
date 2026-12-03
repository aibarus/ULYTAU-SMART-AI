<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import type { AlertChannel, AlertEventType, AlertRule, ChannelType } from '../api/types'
import { useLive } from '../stores/live'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import { errorText, useAsync } from '../lib/useAsync'
import { formatDateTime } from '../lib/format'
import { useWords } from '../lib/words'
import StateBlock from '../components/StateBlock.vue'
import Icon from '../components/Icon.vue'

const live = useLive()
const s = useSession()
const toast = useToast()
const { t } = useI18n()
const { en } = useWords()
const channels = useAsync(() => api.alertChannels())
const rules = useAsync(() => api.alertRules())
const history = useAsync(() => api.alertHistory(50))

const CFG: Record<ChannelType, string[]> = { telegram: ['bot_token', 'chat_id'], webhook: ['url'], mqtt: ['host', 'port', 'topic'] }
const EVENTS: AlertEventType[] = ['violation_candidate', 'lot_almost_full', 'camera_offline']

type ChDraft = Omit<AlertChannel, 'id'> & { id?: number }
type RuleDraft = Omit<AlertRule, 'id'> & { id?: number }
const ch = ref<ChDraft | null>(null)
const rule = ref<RuleDraft | null>(null)
const testing = ref<number | null>(null)
const testResult = ref<Record<number, { ok: boolean; error?: string }>>({})

function newChannel(): void {
  ch.value = { type: 'telegram', name: '', config: { bot_token: '', chat_id: '' } }
}
function setType(tp: ChannelType): void {
  if (!ch.value) return
  ch.value.type = tp
  ch.value.config = Object.fromEntries(CFG[tp].map((k) => [k, k === 'port' ? 1883 : '']))
}
async function saveChannel(): Promise<void> {
  if (!ch.value?.name) return
  try {
    await api.saveAlertChannel(ch.value)
    ch.value = null
    await channels.run()
    toast.push(t('alerts.saved'), 'ok')
  } catch (e) {
    toast.push(errorText(e), 'due')
  }
}
async function delChannel(id: number): Promise<void> {
  try {
    await api.deleteAlertChannel(id)
    await Promise.all([channels.run(), rules.run()])
  } catch (e) {
    toast.push(errorText(e), 'due')
  }
}
async function testChannel(id: number): Promise<void> {
  testing.value = id
  try {
    testResult.value = { ...testResult.value, [id]: await api.testAlertChannel(id) }
  } catch (e) {
    testResult.value = { ...testResult.value, [id]: { ok: false, error: errorText(e) } }
  } finally {
    testing.value = null
  }
}

function newRule(): void {
  rule.value = { event_type: 'lot_almost_full', camera_ids: null, module: 'parking', channel_ids: [], params: {} }
}
function moduleFor(et: AlertEventType): AlertRule['module'] {
  return et === 'violation_candidate' ? 'yellow_line' : et === 'camera_offline' ? null : 'parking'
}
async function saveRule(): Promise<void> {
  if (!rule.value || !rule.value.channel_ids.length) return
  try {
    await api.saveAlertRule({ ...rule.value, module: moduleFor(rule.value.event_type) })
    rule.value = null
    await rules.run()
    toast.push(t('alerts.saved'), 'ok')
  } catch (e) {
    toast.push(errorText(e), 'due')
  }
}
async function delRule(id: number): Promise<void> {
  try {
    await api.deleteAlertRule(id)
    await rules.run()
  } catch (e) {
    toast.push(errorText(e), 'due')
  }
}
async function retry(id: number): Promise<void> {
  try {
    await api.retryAlert(id)
    await history.run()
  } catch (e) {
    toast.push(errorText(e), 'due')
  }
}
const chName = (id: number) => channels.data.value?.find((c) => c.id === id)?.name ?? `#${id}`
function editChannel(c: AlertChannel): void {
  ch.value = structuredClone({ ...c, config: { ...c.config } })
}
function editRule(r: AlertRule): void {
  rule.value = structuredClone({ ...r, params: { ...r.params }, camera_ids: r.camera_ids ? [...r.camera_ids] : null, channel_ids: [...r.channel_ids] })
}
function toggleIn(list: number[], id: number): number[] {
  return list.includes(id) ? list.filter((x) => x !== id) : [...list, id]
}
</script>

<template>
  <div class="page">
    <header class="page-head"><div><h1>{{ t('alerts.title') }}</h1><p class="page-subtitle">{{ t('workspace.alerts') }}</p></div></header>

    <section class="section first">
      <div class="sec-row">
        <h2>{{ t('alerts.channels') }}</h2>
        <button v-if="s.isAdmin" class="btn btn-s" type="button" @click="newChannel"><Icon name="plus" :size="14" />{{ t('alerts.add_channel') }}</button>
      </div>
      <form v-if="ch" class="panel form" @submit.prevent="saveChannel">
        <div class="seg">
          <button v-for="tp in (['telegram', 'webhook', 'mqtt'] as ChannelType[])" :key="tp" type="button" :aria-pressed="ch.type === tp" @click="setType(tp)">{{ en('channel', tp) }}</button>
        </div>
        <div class="grid-form">
          <label class="field"><span>{{ t('alerts.name') }}</span><input v-model="ch.name" class="input" /></label>
          <label v-for="k in CFG[ch.type]" :key="k" class="field">
            <span>{{ t(`alerts.cfg_${k}`) }}</span>
            <input v-model="ch.config[k]" class="input mono" :type="k === 'bot_token' ? 'password' : k === 'port' ? 'number' : 'text'" />
          </label>
        </div>
        <div class="actions">
          <button class="btn btn-primary" type="submit" :disabled="!ch.name">{{ t('common.save') }}</button>
          <button class="btn btn-quiet" type="button" @click="ch = null">{{ t('common.cancel') }}</button>
        </div>
      </form>
      <StateBlock :loading="channels.loading.value && !channels.data.value" :error="channels.error.value" :empty="!!channels.data.value && !channels.data.value.length" :empty-title="t('alerts.no_channels')" icon="alerts" :empty-text="t('alerts.no_channels_text')" :rows="3" @retry="channels.run()">
        <ul class="rows">
          <li v-for="c in channels.data.value ?? []" :key="c.id">
            <span class="chip plain">{{ en('channel', c.type) }}</span>
            <b>{{ c.name }}</b>
            <span class="mono small muted cfg">{{ Object.entries(c.config).filter(([k]) => k !== 'bot_token').map(([, v]) => v).join(' · ') }}</span>
            <span v-if="testResult[c.id]" class="chip" :class="testResult[c.id].ok ? 'ok' : 'due'" :title="testResult[c.id].error">
              {{ testResult[c.id].ok ? t('alerts.test_ok') : t('alerts.test_fail') }}
            </span>
            <span class="spacer" />
            <button class="btn btn-s" type="button" :disabled="testing === c.id" @click="testChannel(c.id)">{{ testing === c.id ? t('alerts.testing') : t('alerts.test') }}</button>
            <template v-if="s.isAdmin">
              <button class="btn btn-s btn-icon" type="button" :aria-label="t('common.edit')" @click="editChannel(c)"><Icon name="edit" :size="14" /></button>
              <button class="btn btn-s btn-icon btn-quiet btn-danger" type="button" :aria-label="t('common.delete')" @click="delChannel(c.id)"><Icon name="trash" :size="14" /></button>
            </template>
            <p v-if="testResult[c.id]?.error" class="err-text small full">{{ testResult[c.id].error }}</p>
          </li>
        </ul>
      </StateBlock>
    </section>

    <section class="section">
      <div class="sec-row">
        <h2>{{ t('alerts.rules') }}</h2>
        <button v-if="s.isAdmin" class="btn btn-s" type="button" :disabled="!channels.data.value?.length" @click="newRule"><Icon name="plus" :size="14" />{{ t('alerts.add_rule') }}</button>
      </div>
      <form v-if="rule" class="panel form" @submit.prevent="saveRule">
        <div class="grid-form">
          <label class="field"><span>{{ t('alerts.when') }}</span>
            <select v-model="rule.event_type" class="select"><option v-for="e in EVENTS" :key="e" :value="e">{{ en('alert', e) }}</option></select>
          </label>
          <label v-if="rule.event_type === 'lot_almost_full'" class="field"><span>{{ t('alerts.threshold') }}</span>
            <input v-model.number="rule.params.threshold_pct" class="input num" type="number" min="50" max="100" />
          </label>
        </div>
        <div class="field">
          <span>{{ t('alerts.cameras') }}</span>
          <label class="check"><input type="checkbox" :checked="rule.camera_ids === null" @change="rule.camera_ids = rule.camera_ids === null ? [] : null" />{{ t('common.all_cameras') }}</label>
          <div v-if="rule.camera_ids !== null" class="checks">
            <label v-for="c in live.cameras" :key="c.id" class="check small"><input type="checkbox" :checked="rule.camera_ids.includes(c.id)" @change="rule.camera_ids = toggleIn(rule.camera_ids ?? [], c.id)" />{{ c.name }}</label>
          </div>
        </div>
        <div class="field">
          <span>{{ t('alerts.send_to') }}</span>
          <div class="checks">
            <label v-for="c in channels.data.value ?? []" :key="c.id" class="check small"><input type="checkbox" :checked="rule.channel_ids.includes(c.id)" @change="rule!.channel_ids = toggleIn(rule!.channel_ids, c.id)" />{{ c.name }}</label>
          </div>
        </div>
        <div class="actions">
          <button class="btn btn-primary" type="submit" :disabled="!rule.channel_ids.length">{{ t('common.save') }}</button>
          <button class="btn btn-quiet" type="button" @click="rule = null">{{ t('common.cancel') }}</button>
        </div>
      </form>
      <StateBlock :loading="rules.loading.value && !rules.data.value" :error="rules.error.value" :empty="!!rules.data.value && !rules.data.value.length" :empty-title="t('alerts.no_rules')" icon="alerts" :rows="3" @retry="rules.run()">
        <ul class="rows">
          <li v-for="r in rules.data.value ?? []" :key="r.id">
            <b>{{ en('alert', r.event_type) }}</b>
            <span v-if="r.params.threshold_pct" class="num small">≥ {{ r.params.threshold_pct }}%</span>
            <span class="small muted">{{ r.camera_ids === null ? t('common.all_cameras') : r.camera_ids.map((id) => live.byId.get(id)?.name ?? id).join(', ') }}</span>
            <span class="small">→ {{ r.channel_ids.map(chName).join(', ') || '—' }}</span>
            <span class="spacer" />
            <template v-if="s.isAdmin">
              <button class="btn btn-s btn-icon" type="button" :aria-label="t('common.edit')" @click="editRule(r)"><Icon name="edit" :size="14" /></button>
              <button class="btn btn-s btn-icon btn-quiet btn-danger" type="button" :aria-label="t('common.delete')" @click="delRule(r.id)"><Icon name="trash" :size="14" /></button>
            </template>
          </li>
        </ul>
      </StateBlock>
    </section>

    <section class="section">
      <div class="sec-row">
        <h2>{{ t('alerts.history') }}</h2>
        <button class="btn btn-s" type="button" @click="history.run()"><Icon name="refresh" :size="14" />{{ t('common.refresh') }}</button>
      </div>
      <StateBlock :loading="history.loading.value && !history.data.value" :error="history.error.value" :empty="!!history.data.value && !history.data.value.length" :empty-title="t('alerts.no_history')" icon="alerts" @retry="history.run()">
        <div class="table-wrap">
          <table class="table">
            <thead><tr><th>{{ t('common.time') }}</th><th>{{ t('alerts.when') }}</th><th>{{ t('alerts.message') }}</th><th>{{ t('alerts.channel') }}</th><th>{{ t('common.status') }}</th><th /></tr></thead>
            <tbody>
              <tr v-for="a in history.data.value ?? []" :key="a.id">
                <td class="mono small">{{ formatDateTime(a.ts) }}</td>
                <td class="small">{{ en('alert', a.event_type) }}</td>
                <td class="small">{{ a.message }}</td>
                <td class="small">{{ chName(a.channel_id) }}</td>
                <td>
                  <span class="chip" :class="a.status === 'sent' ? 'ok' : a.status === 'failed' ? 'due' : 'warn'">{{ en('delivery', a.status) }}</span>
                  <p v-if="a.error" class="small muted">{{ a.error }}</p>
                </td>
                <td><button v-if="a.status === 'failed'" class="btn btn-s" type="button" @click="retry(a.id)">{{ t('alerts.retry') }}</button></td>
              </tr>
            </tbody>
          </table>
        </div>
      </StateBlock>
    </section>
  </div>
</template>

<style scoped>
.first {
  margin-top: 0;
}
.sec-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}
.form {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  margin-bottom: 12px;
}
.rows {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 1px solid var(--line);
  border-radius: var(--r-m);
  background: var(--surface);
}
.rows li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  padding: 9px 12px;
  border-bottom: 1px solid var(--line);
}
.rows li:last-child {
  border-bottom: 0;
}
.cfg {
  overflow-wrap: anywhere;
}
.full {
  width: 100%;
}
.checks {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 16px;
}
</style>
