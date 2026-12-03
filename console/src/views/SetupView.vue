<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import type { ModuleName } from '../api/types'
import { useSession } from '../stores/session'
import { LANGS } from '../i18n'
import { errorText } from '../lib/useAsync'
import AuthLayout from '../components/AuthLayout.vue'

const s = useSession()
const router = useRouter()
const { t } = useI18n()
const username = ref('admin')
const password = ref('')
const repeat = ref('')
const modules = ref<ModuleName[]>(['yellow_line', 'parking'])
const busy = ref(false)
const error = ref<string | null>(null)

const problems = computed(() => {
  const p: string[] = []
  if (username.value.trim().length < 3) p.push(t('setup.err_username'))
  if (password.value.length < 8) p.push(t('setup.err_password'))
  if (repeat.value && repeat.value !== password.value) p.push(t('setup.err_repeat'))
  if (!modules.value.length) p.push(t('setup.err_modules'))
  return p
})

async function submit(): Promise<void> {
  error.value = null
  if (problems.value.length || repeat.value !== password.value) {
    error.value = problems.value[0] ?? t('setup.err_repeat')
    return
  }
  busy.value = true
  try {
    await api.setup({ username: username.value.trim(), password: password.value, language: s.lang, modules: modules.value })
    s.setupDone()
    await s.login(username.value.trim(), password.value)
    await router.replace('/')
  } catch (e) {
    error.value = errorText(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <AuthLayout>
    <form class="box surface-card" novalidate @submit.prevent="submit">
      <header>
        <p class="kicker">{{ t('setup.kicker') }}</p>
        <h1>{{ t('setup.title') }}</h1>
        <p class="page-subtitle">{{ t('setup.intro') }}</p>
      </header>

      <fieldset class="group">
        <legend>{{ t('setup.admin') }}</legend>
        <label class="field">
          <span>{{ t('login.username') }}</span>
          <input v-model="username" class="input" autocomplete="username" />
        </label>
        <div class="two">
          <label class="field">
            <span>{{ t('login.password') }}</span>
            <input v-model="password" class="input" type="password" autocomplete="new-password" />
          </label>
          <label class="field">
            <span>{{ t('setup.repeat') }}</span>
            <input v-model="repeat" class="input" type="password" autocomplete="new-password" :aria-invalid="!!repeat && repeat !== password" />
          </label>
        </div>
        <p class="hint">{{ t('setup.password_rule') }}</p>
      </fieldset>

      <fieldset class="group">
        <legend>{{ t('setup.language') }}</legend>
        <p class="hint">{{ t('setup.language_hint', { lang: LANGS.find((l) => l.code === s.lang)?.name }) }}</p>
      </fieldset>

      <fieldset class="group">
        <legend>{{ t('setup.modules') }}</legend>
        <label class="check mod">
          <input v-model="modules" type="checkbox" value="yellow_line" />
          <span><b>{{ t('module.yellow_line') }}</b><br /><span class="small muted">{{ t('setup.yl_desc') }}</span></span>
        </label>
        <label class="check mod">
          <input v-model="modules" type="checkbox" value="parking" />
          <span><b>{{ t('module.parking') }}</b><br /><span class="small muted">{{ t('setup.pk_desc') }}</span></span>
        </label>
      </fieldset>

      <p v-if="error" class="err-text" role="alert">{{ error }}</p>
      <button class="btn btn-primary submit" type="submit" :disabled="busy">
        {{ busy ? t('setup.creating') : t('setup.submit') }}
      </button>
    </form>
  </AuthLayout>
</template>

<style scoped>
.box {
  width: min(560px, 100%);
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: clamp(20px, 3vw, 32px);
}
.kicker {
  margin-bottom: 5px;
  font-size: var(--fs-s);
  color: var(--muted);
  font-weight: var(--weight-medium);
}
.group {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 0;
  padding: 12px 0 0;
  border: 0;
  border-top: 1px solid var(--line);
}
legend {
  padding: 0 0 6px;
}
.two {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.mod {
  align-items: flex-start;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: var(--r-m);
}
.mod:has(input:checked) {
  border-color: var(--accent-line);
  background: var(--accent-soft);
}
.mod input {
  margin-top: 4px;
}
.submit {
  min-height: 42px;
  font-size: var(--fs-m);
}
@media (max-width: 480px) {
  .two {
    grid-template-columns: 1fr;
  }
}
</style>
