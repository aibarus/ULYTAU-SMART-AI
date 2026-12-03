<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import type { Settings } from '../api/types'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import { errorText, useAsync } from '../lib/useAsync'
import { LANGS } from '../i18n'
import { formatKzt } from '../lib/format'
import StateBlock from '../components/StateBlock.vue'
import ZoneSwatch from '../components/ZoneSwatch.vue'

const s = useSession()
const toast = useToast()
const { t } = useI18n()
const q = useAsync(() => api.settings())
const form = ref<Settings | null>(null)
watch(() => q.data.value, (v) => (form.value = v ? structuredClone(v) : null), { immediate: true })
const dirty = computed(() => !!form.value && JSON.stringify(form.value) !== JSON.stringify(q.data.value))
const saving = ref(false)
const pruneDays = ref(14)
const pruning = ref(false)
const pw = ref({ next: '', repeat: '' })

async function save(): Promise<void> {
  if (!form.value) return
  saving.value = true
  try {
    q.data.value = await api.putSettings(form.value)
    toast.push(t('settings.saved'), 'ok')
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    saving.value = false
  }
}
async function prune(): Promise<void> {
  pruning.value = true
  try {
    const r = await api.prune(pruneDays.value)
    toast.push(t('settings.pruned', { n: r.deleted }), 'ok')
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    pruning.value = false
  }
}
async function changePassword(): Promise<void> {
  if (pw.value.next.length < 8 || pw.value.next !== pw.value.repeat) return
  try {
    await api.updateMe({ password: pw.value.next })
    pw.value = { next: '', repeat: '' }
    toast.push(t('settings.pw_changed'), 'ok')
  } catch (e) {
    toast.push(errorText(e), 'due')
  }
}
</script>

<template>
  <div class="page">
    <div class="page-head">
      <div class="spacer"><h1>{{ t('settings.title') }}</h1><p class="page-subtitle">{{ t('workspace.settings') }}</p></div>
      <span v-if="dirty" class="chip warn">{{ t('geom.unsaved') }}</span>
      <button class="btn btn-primary" type="button" :disabled="!dirty || saving || !s.isAdmin" @click="save">{{ saving ? t('common.saving') : t('common.save') }}</button>
    </div>
    <StateBlock :loading="q.loading.value && !q.data.value" :error="q.error.value" @retry="q.run()">
      <div v-if="form" class="sets">
        <fieldset>
          <legend>{{ t('settings.general') }}</legend>
          <div class="grid-form">
            <label class="field"><span>{{ t('settings.lang_default') }}</span>
              <select v-model="form.language_default" class="select"><option v-for="l in LANGS" :key="l.code" :value="l.code">{{ l.name }}</option></select>
            </label>
          </div>
          <div class="field">
            <span>{{ t('settings.modules') }}</span>
            <label class="check"><input v-model="form.modules_enabled" type="checkbox" value="yellow_line" />{{ t('module.yellow_line') }}</label>
            <label class="check"><input v-model="form.modules_enabled" type="checkbox" value="parking" />{{ t('module.parking') }}</label>
          </div>
        </fieldset>

        <fieldset v-if="form.yl">
          <legend>{{ t('module.yellow_line') }}</legend>
          <div class="grid-form">
            <label class="field"><span class="yl-label"><ZoneSwatch kind="yellow_1_4" :width="26" />{{ t('settings.grace_1_4') }}</span><input v-model.number="form.yl.grace_1_4" class="input num" type="number" min="10" max="600" /></label>
            <label class="field"><span class="yl-label"><ZoneSwatch kind="yellow_1_10" :width="26" />{{ t('settings.limit_1_10') }}</span><input v-model.number="form.yl.limit_1_10" class="input num" type="number" min="60" max="3600" /></label>
            <label class="field"><span class="yl-label"><ZoneSwatch kind="yellow_1_17" :width="26" />{{ t('settings.grace_1_17') }}</span><input v-model.number="form.yl.grace_1_17" class="input num" type="number" min="5" max="600" /></label>
            <label class="field"><span>{{ t('settings.congestion') }}</span><input v-model.number="form.yl.congestion_pct" class="input num" type="number" min="30" max="100" /></label>
          </div>
          <p class="hint">{{ t('settings.yl_hint') }}</p>
          <div class="grid-form">
            <label class="field"><span>{{ t('settings.mrp') }}</span><input v-model.number="form.mrp_kzt" class="input num" type="number" min="1000" step="1" /></label>
          </div>
          <p class="hint num">{{ t('settings.mrp_hint', { five: formatKzt(form.mrp_kzt * 5), one: formatKzt(form.mrp_kzt) }) }}</p>
        </fieldset>

        <fieldset>
          <legend>{{ t('settings.storage') }}</legend>
          <div class="grid-form">
            <label class="field"><span>{{ t('settings.retention') }}</span><input v-model.number="form.retention_days" class="input num" type="number" min="1" max="365" /></label>
          </div>
          <div class="actions">
            <label class="field inline"><span>{{ t('settings.prune_older') }}</span><input v-model.number="pruneDays" class="input num" type="number" min="1" max="365" /></label>
            <button class="btn" type="button" :disabled="pruning || !s.isAdmin" @click="prune">{{ pruning ? t('common.saving') : t('settings.prune') }}</button>
          </div>
        </fieldset>

        <fieldset>
          <legend>{{ t('settings.engine') }}</legend>
          <div class="grid-form">
            <label class="field"><span>{{ t('settings.workers') }}</span><input v-model.number="form.engine.workers" class="input num" type="number" min="1" max="8" /></label>
            <label class="field"><span>{{ t('settings.cpu_budget') }}</span><input v-model.number="form.engine.cpu_budget_pct" class="input num" type="number" min="20" max="100" /></label>
          </div>
          <p class="hint">{{ t('settings.engine_hint') }}</p>
        </fieldset>

        <fieldset>
          <legend>{{ t('settings.account') }}</legend>
          <form class="grid-form" @submit.prevent="changePassword">
            <label class="field"><span>{{ t('settings.new_password') }}</span><input v-model="pw.next" class="input" type="password" autocomplete="new-password" /></label>
            <label class="field"><span>{{ t('setup.repeat') }}</span><input v-model="pw.repeat" class="input" type="password" autocomplete="new-password" :aria-invalid="!!pw.repeat && pw.repeat !== pw.next" /></label>
            <button class="btn pwbtn" type="submit" :disabled="pw.next.length < 8 || pw.next !== pw.repeat">{{ t('settings.change_password') }}</button>
          </form>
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
.yl-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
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
.field > span:first-child {
  display: flex;
  align-items: center;
  gap: 6px;
}
.inline {
  width: 140px;
}
.actions {
  align-items: flex-end;
}
.pwbtn {
  align-self: end;
}
</style>
