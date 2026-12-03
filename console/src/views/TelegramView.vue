<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { telegramApi, type TelegramNotify, type TelegramTestResult } from '../api/telegram'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import { errorText, useAsync } from '../lib/useAsync'
import { formatDateTime } from '../lib/format'
import StateBlock from '../components/StateBlock.vue'
import Icon from '../components/Icon.vue'

const tg = telegramApi()
const s = useSession()
const toast = useToast()
const { t } = useI18n()
const st = useAsync(() => tg.status())
const subs = useAsync(() => (s.isAdmin || s.user?.role === 'operator' ? tg.subscribers() : Promise.resolve([])))

const token = ref('')
const password = ref('')
const dropSubs = ref(false)
const saving = ref(false)
const testing = ref(false)
const testResult = ref<TelegramTestResult | null>(null)
watch(() => st.data.value, (v) => { if (v) token.value = v.token }, { immediate: true })

const NOTIFY: (keyof TelegramNotify)[] = ['tolls', 'fines', 'camera_offline']
const stateChip = computed(() => {
  const v = st.data.value
  if (!v || v.state === 'off') return 'plain'
  return v.state === 'running' ? 'ok' : v.state === 'starting' ? 'warn' : 'due'
})

async function save(extra: Record<string, unknown> = {}): Promise<void> {
  saving.value = true
  try {
    const body: Record<string, unknown> = { token: token.value, ...extra }
    if (password.value) {
      body.password = password.value
      body.drop_subscribers = dropSubs.value
    }
    st.data.value = await tg.save(body)
    password.value = ''
    dropSubs.value = false
    await subs.run()
    toast.push(t('telegram.saved'), 'ok')
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    saving.value = false
  }
}
async function toggle(key: keyof TelegramNotify, on: boolean): Promise<void> {
  try {
    st.data.value = await tg.save({ notify: { [key]: on } })
  } catch (e) {
    toast.push(errorText(e), 'due')
  }
}
async function setEnabled(on: boolean): Promise<void> {
  try {
    st.data.value = await tg.save({ enabled: on })
  } catch (e) {
    toast.push(errorText(e), 'due')
  }
}
async function sendTest(): Promise<void> {
  testing.value = true
  try {
    testResult.value = await tg.test()
    await subs.run()
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    testing.value = false
  }
}
async function remove(id: number): Promise<void> {
  try {
    await tg.removeSubscriber(id)
    await Promise.all([subs.run(), st.run()])
  } catch (e) {
    toast.push(errorText(e), 'due')
  }
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div class="spacer"><h1>{{ t('telegram.title') }}</h1><p class="page-subtitle">{{ t('telegram.subtitle') }}</p></div>
      <button class="btn btn-s" type="button" @click="st.run(); subs.run()"><Icon name="refresh" :size="14" />{{ t('common.refresh') }}</button>
    </header>

    <StateBlock :loading="st.loading.value && !st.data.value" :error="st.error.value" @retry="st.run()">
      <div v-if="st.data.value" class="sets">
        <fieldset>
          <legend>{{ t('telegram.bot') }}</legend>
          <div class="status-row">
            <span class="chip" :class="stateChip">{{ t(`telegram.state_${st.data.value.state}`) }}</span>
            <a v-if="st.data.value.link" :href="st.data.value.link" target="_blank" rel="noopener" class="mono">@{{ st.data.value.bot_username }}</a>
            <span class="small muted">{{ t('telegram.subscribers_n', { n: st.data.value.subscribers }) }}</span>
            <span class="spacer" />
            <label v-if="st.data.value.configured" class="check"><input type="checkbox" :checked="st.data.value.enabled" :disabled="!s.isAdmin" @change="setEnabled(($event.target as HTMLInputElement).checked)" />{{ t('telegram.enabled') }}</label>
          </div>
          <p v-if="st.data.value.error && st.data.value.state !== 'off'" class="err-text small">{{ st.data.value.error }}</p>
          <form class="grid-form" @submit.prevent="save()">
            <label class="field"><span>{{ t('telegram.token') }}</span>
              <input v-model="token" class="input mono" type="password" autocomplete="off" :placeholder="t('telegram.token_ph')" :disabled="!s.isAdmin" @focus="token === '***' && (token = '')" @blur="!token && st.data.value?.configured && (token = '***')" />
              <small class="hint">{{ st.data.value.token_hint ? t('telegram.token_set', { hint: st.data.value.token_hint }) : t('telegram.token_help') }}</small>
            </label>
            <label class="field"><span>{{ st.data.value.has_password ? t('telegram.password_change') : t('telegram.password') }}</span>
              <input v-model="password" class="input" type="password" autocomplete="new-password" minlength="4" :disabled="!s.isAdmin" />
              <small class="hint">{{ st.data.value.has_password ? t('telegram.password_set') : t('telegram.password_help') }}</small>
            </label>
            <label v-if="password && st.data.value.has_password" class="check small"><input v-model="dropSubs" type="checkbox" />{{ t('telegram.drop_subs') }}</label>
            <div class="actions">
              <button class="btn btn-primary" type="submit" :disabled="!s.isAdmin || saving">{{ saving ? t('common.saving') : t('common.save') }}</button>
            </div>
          </form>
        </fieldset>

        <fieldset>
          <legend>{{ t('telegram.how') }}</legend>
          <ol class="steps">
            <li>{{ t('telegram.step1') }} <a v-if="st.data.value.link" :href="st.data.value.link" target="_blank" rel="noopener" class="mono">t.me/{{ st.data.value.bot_username }}</a></li>
            <li>{{ t('telegram.step2') }}</li>
            <li>{{ t('telegram.step3') }}</li>
          </ol>
        </fieldset>

        <fieldset>
          <legend>{{ t('telegram.notify') }}</legend>
          <label v-for="k in NOTIFY" :key="k" class="check"><input type="checkbox" :checked="st.data.value.notify[k]" :disabled="!s.isAdmin" @change="toggle(k, ($event.target as HTMLInputElement).checked)" />{{ t(`telegram.notify_${k}`) }}</label>
          <div class="actions">
            <button class="btn" type="button" :disabled="!s.isAdmin || testing || !st.data.value.configured" @click="sendTest">{{ testing ? t('alerts.testing') : t('telegram.send_test') }}</button>
            <span v-if="testResult" class="chip" :class="testResult.failed ? 'due' : 'ok'">{{ t('telegram.test_result', { n: testResult.sent }) }}</span>
          </div>
          <p v-if="testResult?.errors.length" class="err-text small">{{ testResult.errors.join(' · ') }}</p>
        </fieldset>

        <fieldset>
          <legend>{{ t('telegram.subscribers') }}</legend>
          <StateBlock :loading="subs.loading.value && !subs.data.value" :error="subs.error.value" :empty="!!subs.data.value && !subs.data.value.length" :empty-title="t('telegram.no_subs')" icon="alerts" :rows="2" @retry="subs.run()">
            <ul class="rows">
              <li v-for="u in subs.data.value ?? []" :key="u.id">
                <b>{{ u.first_name || u.chat_id }}</b>
                <span v-if="u.username" class="mono small muted">@{{ u.username }}</span>
                <span class="small muted">{{ t('telegram.since', { d: formatDateTime(u.subscribed_ts) }) }}</span>
                <span class="small muted">{{ t('telegram.sent_n', { n: u.sent_count }) }}</span>
                <span class="spacer" />
                <button v-if="s.isAdmin" class="btn btn-s btn-icon btn-quiet btn-danger" type="button" :aria-label="t('common.delete')" @click="remove(u.id)"><Icon name="trash" :size="14" /></button>
              </li>
            </ul>
          </StateBlock>
        </fieldset>
      </div>
    </StateBlock>
  </div>
</template>

<style scoped>
.sets {
  display: flex;
  flex-direction: column;
  gap: 24px;
  max-width: 900px;
}
fieldset {
  min-inline-size: 0;
  margin: 0;
  padding: 16px 20px 20px;
  border: 1px solid var(--line);
  border-radius: var(--r-l);
  background: var(--surface);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
legend {
  padding: 0 8px;
}
.status-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
}
.steps {
  margin: 0;
  padding-left: 20px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.rows {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 1px solid var(--line);
  border-radius: var(--r-m);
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
</style>
