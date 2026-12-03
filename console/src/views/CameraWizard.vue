<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import type { CameraInput, CameraTestResult, DiscoveredDevice, ModuleName, PresetKey, SourceType, UploadedVideo } from '../api/types'
import { useAsync, errorText } from '../lib/useAsync'
import { useLive } from '../stores/live'
import { useToast } from '../stores/toast'
import StateBlock from '../components/StateBlock.vue'
import Icon from '../components/Icon.vue'

const props = defineProps<{ id?: string }>()
const router = useRouter()
const live = useLive()
const toast = useToast()
const { t } = useI18n()
const editing = computed(() => !!props.id)
const step = ref(editing.value ? 2 : 1)
const presets = useAsync(() => api.presets())

const form = reactive<CameraInput>({
  name: '', location: '', group: '', source_type: 'rtsp', url: '', username: 'admin', password: '',
  preset: 'hikvision', channel: 1, modules: ['parking'], enabled: true, fps_cap: 8, infer_size: 640,
})
const conn = reactive({ ip: '', port: 554 })
const manualUrl = ref(false)
const loadedCamera = ref(false)

watch(() => live.byId.get(Number(props.id)), (cam) => {
  if (!cam || loadedCamera.value) return
  const { id: _id, health: _health, frame_size: _size, ...input } = cam
  Object.assign(form, input, { modules: [...input.modules] })
  const match = /@([\d.]+):(\d+)/.exec(cam.url)
  if (match) {
    conn.ip = match[1]
    conn.port = Number(match[2])
  }
  manualUrl.value = !cam.preset
  loadedCamera.value = true
}, { immediate: true })

const sources: SourceType[] = ['rtsp', 'mjpeg', 'snapshot', 'usb', 'file']
const brand = computed(() => presets.data.value?.find((p) => p.key === form.preset))
function fromTemplate(mask: boolean): string {
  if (!brand.value) return ''
  return brand.value.url_template
    .replace('{ip}', conn.ip || '192.168.1.64')
    .replace('{port}', String(conn.port || 554))
    .replace('{username}', encodeURIComponent(form.username || 'admin'))
    .replace('{password}', mask && form.password ? '***' : encodeURIComponent(form.password))
    .replace('{channel}', String(form.channel || 1))
}
const builtUrl = computed(() => fromTemplate(false))
const presetMode = computed(() => form.source_type === 'rtsp' && !!form.preset && !manualUrl.value)
const shownUrl = computed(() => (presetMode.value ? fromTemplate(true) : form.url))
watch(builtUrl, (u) => {
  if (form.source_type === 'rtsp' && form.preset && !manualUrl.value) form.url = u
}, { immediate: true })

function pickPreset(k: PresetKey | null): void {
  form.preset = k
  manualUrl.value = !k
  if (!k) form.url = ''
}

// ONVIF discovery
const discovering = ref(false)
const found = ref<DiscoveredDevice[] | null>(null)
const discoverError = ref<string | null>(null)
async function discover(): Promise<void> {
  discovering.value = true
  discoverError.value = null
  try {
    found.value = await api.discover()
  } catch (e) {
    discoverError.value = errorText(e)
  } finally {
    discovering.value = false
  }
}
function useDevice(d: DiscoveredDevice): void {
  conn.ip = d.ip
  const m = (d.manufacturer ?? '').toLowerCase()
  const k = (['hikvision', 'dahua', 'uniview', 'ezviz'] as PresetKey[]).find((x) => m.includes(x))
  pickPreset(k ?? null)
  if (!form.name) form.name = `${d.manufacturer ?? ''} ${d.ip}`.trim()
  step.value = 2
}

// Video file upload (file source): the server stores the clip and gives back its path
const uploading = ref(false)
const uploaded = ref<UploadedVideo | null>(null)
const uploadError = ref<string | null>(null)
async function browseVideo(file: File | undefined): Promise<void> {
  if (!file) return
  uploading.value = true
  uploadError.value = null
  try {
    const v = await api.uploadCameraVideo(file)
    uploaded.value = v
    form.url = v.path
    if (!form.name.trim()) form.name = v.filename.replace(/\.[^.]+$/, '')
  } catch (e) {
    uploadError.value = errorText(e)
  } finally {
    uploading.value = false
  }
}

// Test connection
const testing = ref(false)
const test = ref<CameraTestResult | null>(null)
async function runTest(): Promise<void> {
  testing.value = true
  test.value = null
  try {
    test.value = await api.testCamera({ ...form })
  } catch (e) {
    test.value = { ok: false, error: errorText(e) }
  } finally {
    testing.value = false
  }
}
watch(() => [form.url, form.password, form.source_type], () => (test.value = null))

const urlProblem = computed(() => {
  const u = form.url.trim()
  if (!u) return t('wizard.err_url')
  if (form.source_type === 'rtsp' && !/^rtsps?:\/\//.test(u)) return t('wizard.err_rtsp')
  if ((form.source_type === 'mjpeg' || form.source_type === 'snapshot') && !/^https?:\/\//.test(u)) return t('wizard.err_http')
  return null
})
const detailsProblem = computed(() => {
  if (!form.name.trim()) return t('wizard.err_name')
  if (!form.modules.length) return t('wizard.err_modules')
  return null
})

const saving = ref(false)
async function save(): Promise<void> {
  if (detailsProblem.value || urlProblem.value) return
  saving.value = true
  try {
    const body = { ...form, modules: [...form.modules] as ModuleName[] }
    const cam = props.id ? await api.updateCamera(Number(props.id), body) : await api.createCamera(body)
    await live.loadCameras()
    toast.push(props.id ? t('wizard.saved') : t('wizard.created'), 'ok')
    await router.push(props.id ? `/cameras/${cam.id}` : `/cameras/${cam.id}/geometry`)
  } catch (e) {
    toast.push(errorText(e), 'due')
  } finally {
    saving.value = false
  }
}

const steps = computed(() => [
  { n: 1, label: t('wizard.s_source') },
  { n: 2, label: t('wizard.s_connection') },
  { n: 3, label: t('wizard.s_test') },
  { n: 4, label: t('wizard.s_details') },
])
const urlPlaceholder: Record<SourceType, string> = {
  rtsp: 'rtsp://user:pass@192.168.1.64:554/stream1',
  mjpeg: 'http://192.168.1.80/video.mjpg',
  snapshot: 'http://192.168.1.80/snapshot.jpg',
  usb: '/dev/video0',
  file: '/data/clips/satpayev_1.mp4',
}
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h1>{{ editing ? t('wizard.edit_title') : t('wizard.title') }}</h1>
      <RouterLink :to="editing ? `/cameras/${id}` : '/cameras'" class="btn btn-quiet">{{ t('common.cancel') }}</RouterLink>
    </div>
    <StateBlock v-if="editing && !loadedCamera" :loading="!live.loaded" :error="live.error"
      :empty="live.loaded" :empty-title="t('cameras.not_found')" icon="camera" @retry="live.loadCameras()" />
    <div v-else class="wiz">
      <ol class="steps">
        <li v-for="st in steps" :key="st.n">
          <button type="button" :aria-current="step === st.n ? 'step' : undefined" :class="{ done: step > st.n }" @click="step = st.n">
            <span class="n num">{{ st.n }}</span>{{ st.label }}
          </button>
        </li>
      </ol>

      <section v-if="step === 1" class="pane">
        <h2>{{ t('wizard.s_source') }}</h2>
        <div class="field">
          <span>{{ t('wizard.source_type') }}</span>
          <div class="seg wrap">
            <button v-for="src in sources" :key="src" type="button" :aria-pressed="form.source_type === src" @click="form.source_type = src">
              {{ t(`enum.source.${src}`) }}
            </button>
          </div>
        </div>
        <template v-if="form.source_type === 'rtsp'">
          <div class="field">
            <span>{{ t('wizard.brand') }}</span>
            <StateBlock :loading="presets.loading.value" :error="presets.error.value" :rows="1" @retry="presets.run()">
              <select class="select brand-select" :value="form.preset ?? ''" :aria-label="t('wizard.brand')" @change="pickPreset((($event.target as HTMLSelectElement).value || null) as PresetKey | null)">
                <option v-for="p in presets.data.value ?? []" :key="p.key" :value="p.key">{{ p.label }}</option>
                <option value="">{{ t('wizard.other_brand') }}</option>
              </select>
              <span v-if="!form.preset" class="hint">{{ t('wizard.other_brand_hint') }}</span>
            </StateBlock>
          </div>
          <div class="discover">
            <div>
              <h3>{{ t('wizard.discover') }}</h3>
              <p class="small muted">{{ t('wizard.discover_hint') }}</p>
            </div>
            <button class="btn" type="button" :disabled="discovering" @click="discover">
              <Icon name="search" :size="16" />{{ discovering ? t('wizard.discovering') : t('wizard.discover_run') }}
            </button>
          </div>
          <div v-if="discovering" class="skeleton" style="height: 64px" />
          <p v-else-if="discoverError" class="err-text">{{ discoverError }}</p>
          <p v-else-if="found && !found.length" class="muted">{{ t('wizard.discover_none') }}</p>
          <ul v-else-if="found" class="found">
            <li v-for="d in found" :key="d.ip">
              <span><b class="num">{{ d.ip }}</b> · {{ d.manufacturer }} {{ d.model }}</span>
              <span class="mono small muted">{{ d.xaddr }}</span>
              <button class="btn btn-s" type="button" @click="useDevice(d)">{{ t('wizard.use_device') }}</button>
            </li>
          </ul>
        </template>
        <div class="nav-row">
          <span class="spacer" />
          <button class="btn btn-primary" type="button" @click="step = 2">{{ t('wizard.next') }}</button>
        </div>
      </section>

      <section v-else-if="step === 2" class="pane">
        <h2>{{ t('wizard.s_connection') }}</h2>
        <template v-if="form.source_type === 'rtsp' && form.preset">
          <div class="grid-form">
            <label class="field"><span>{{ t('wizard.ip') }}</span><input v-model="conn.ip" class="input num" placeholder="192.168.1.64" inputmode="decimal" /></label>
            <label class="field"><span>{{ t('login.username') }}</span><input v-model="form.username" class="input" autocomplete="off" /></label>
            <label class="field"><span>{{ t('login.password') }}</span><input v-model="form.password" class="input" type="password" autocomplete="new-password" :placeholder="editing ? t('wizard.password_keep') : ''" /></label>
          </div>
          <details class="more">
            <summary class="small">{{ t('wizard.more') }}</summary>
            <div class="grid-form">
              <label class="field"><span>{{ t('wizard.port') }}</span><input v-model.number="conn.port" class="input num" type="number" min="1" max="65535" /></label>
              <label class="field"><span>{{ t('wizard.channel') }}</span><input v-model.number="form.channel" class="input num" type="number" min="1" max="64" /></label>
            </div>
            <label class="check small manual"><input v-model="manualUrl" type="checkbox" />{{ t('wizard.manual_url') }}</label>
          </details>
        </template>
        <label v-if="!presetMode" class="field">
          <span>{{ t('wizard.url') }}</span>
          <input
            v-model="form.url"
            class="input mono"
            :placeholder="urlPlaceholder[form.source_type]"
            :aria-invalid="!!form.url && !!urlProblem"
          />
          <span v-if="form.url && urlProblem" class="err-text">{{ urlProblem }}</span>
          <span v-else-if="form.source_type === 'file'" class="hint">{{ t('wizard.file_hint') }}</span>
          <span v-else-if="form.source_type === 'rtsp'" class="hint">{{ t('wizard.rtsp_tcp_hint') }}</span>
        </label>
        <div v-if="form.source_type === 'file'" class="browse">
          <label class="btn" :class="{ disabled: uploading }">
            <Icon name="file" :size="16" />{{ uploading ? t('wizard.uploading') : t('wizard.browse') }}
            <input
              type="file"
              accept="video/*,.mkv,.ts,.mpg,.mpeg"
              class="sr-only"
              :disabled="uploading"
              @change="browseVideo(($event.target as HTMLInputElement).files?.[0]); ($event.target as HTMLInputElement).value = ''"
            />
          </label>
          <span v-if="uploaded && form.url === uploaded.path" class="small">
            <span class="chip ok">{{ t('wizard.uploaded') }}</span>
            <b>{{ uploaded.filename }}</b>
            <span class="num muted"> · {{ uploaded.width }} × {{ uploaded.height }} · {{ Math.round(uploaded.duration_s) }} s</span>
          </span>
          <span v-else-if="uploadError" class="err-text small" role="alert">{{ uploadError }}</span>
        </div>
        <template v-if="form.source_type !== 'file' && (form.source_type !== 'rtsp' || !form.preset)">
          <div class="grid-form">
            <label class="field"><span>{{ t('login.username') }}</span><input v-model="form.username" class="input" autocomplete="off" /></label>
            <label class="field"><span>{{ t('login.password') }}</span><input v-model="form.password" class="input" type="password" autocomplete="new-password" /></label>
          </div>
        </template>
        <div class="nav-row">
          <button class="btn" type="button" @click="step = 1">{{ t('wizard.back') }}</button>
          <span class="spacer" />
          <button class="btn btn-primary" type="button" :disabled="!!urlProblem" @click="step = 3">{{ t('wizard.next') }}</button>
        </div>
      </section>

      <section v-else-if="step === 3" class="pane">
        <h2>{{ t('wizard.s_test') }}</h2>
        <p class="muted">{{ t('wizard.test_hint') }}</p>
        <p class="mono small url-echo">{{ shownUrl || '—' }}</p>
        <button class="btn btn-primary" type="button" :disabled="testing || !!urlProblem" @click="runTest">
          <Icon name="signal" :size="16" />{{ testing ? t('wizard.testing') : t('wizard.test_run') }}
        </button>
        <div v-if="testing" class="skeleton shot" />
        <div v-else-if="test && test.ok" class="result ok">
          <p><span class="chip ok">{{ t('wizard.test_ok') }}</span> <span class="num">{{ test.width }} × {{ test.height }}</span></p>
          <img v-if="test.snapshot_b64" :src="`data:image/jpeg;base64,${test.snapshot_b64}`" alt="" class="shot" />
        </div>
        <div v-else-if="test" class="result" role="alert">
          <p><span class="chip due">{{ t('wizard.test_fail') }}</span></p>
          <p class="mono small">{{ test.error }}</p>
          <ul class="small muted tips">
            <li>{{ t('wizard.tip_network') }}</li>
            <li>{{ t('wizard.tip_creds') }}</li>
            <li>{{ t('wizard.tip_channel') }}</li>
          </ul>
        </div>
        <div class="nav-row">
          <button class="btn" type="button" @click="step = 2">{{ t('wizard.back') }}</button>
          <span class="spacer" />
          <span v-if="!test?.ok" class="small muted">{{ t('wizard.test_skip') }}</span>
          <button class="btn btn-primary" type="button" @click="step = 4">{{ t('wizard.next') }}</button>
        </div>
      </section>

      <section v-else class="pane">
        <h2>{{ t('wizard.s_details') }}</h2>
        <div class="grid-form">
          <label class="field"><span>{{ t('cameras.name') }}</span><input v-model="form.name" class="input" :placeholder="t('wizard.name_ph')" /></label>
          <label class="field"><span>{{ t('cameras.location') }}</span><input v-model="form.location" class="input" :placeholder="t('wizard.location_ph')" /></label>
          <label class="field">
            <span>{{ t('cameras.group') }}</span>
            <input v-model="form.group" class="input" list="groups" :placeholder="t('wizard.group_ph')" />
            <datalist id="groups"><option v-for="g in live.groups" :key="g.name" :value="g.name" /></datalist>
          </label>
        </div>
        <div class="field mods">
          <span>{{ t('cameras.modules') }}</span>
          <label class="check"><input v-model="form.modules" type="checkbox" value="yellow_line" />{{ t('module.yellow_line') }}</label>
          <label class="check"><input v-model="form.modules" type="checkbox" value="parking" />{{ t('module.parking') }}</label>
        </div>
        <div class="grid-form">
          <label class="field">
            <span>{{ t('cameras.fps_cap') }}</span>
            <input v-model.number="form.fps_cap" class="input num" type="number" min="1" max="30" />
            <span class="hint">{{ t('wizard.fps_hint') }}</span>
          </label>
          <label class="field">
            <span>{{ t('cameras.infer_size') }}</span>
            <select v-model.number="form.infer_size" class="select">
              <option v-for="n in [416, 512, 640, 800, 960]" :key="n" :value="n">{{ n }} px</option>
            </select>
            <span class="hint">{{ t('wizard.infer_hint') }}</span>
          </label>
          <label class="check enabled"><input v-model="form.enabled" type="checkbox" />{{ t('cameras.enabled') }}</label>
        </div>
        <p v-if="detailsProblem" class="err-text">{{ detailsProblem }}</p>
        <div class="nav-row">
          <button class="btn" type="button" @click="step = 3">{{ t('wizard.back') }}</button>
          <span class="spacer" />
          <button class="btn btn-primary" type="button" :disabled="saving || !!detailsProblem || !!urlProblem" @click="save">
            {{ saving ? t('common.saving') : editing ? t('common.save') : t('wizard.create') }}
          </button>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.wiz {
  display: grid;
  grid-template-columns: 200px minmax(0, 760px);
  gap: 24px;
}
.steps {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.steps button {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 40px;
  padding: 0 10px;
  border: 0;
  border-radius: var(--r-s);
  background: none;
  color: var(--muted);
  font: inherit;
  font-weight: var(--weight-semibold);
  text-align: left;
  cursor: pointer;
}
.steps button:hover {
  background: var(--hover);
}
.steps button[aria-current='step'] {
  background: var(--accent-soft);
  color: var(--ink);
}
.n {
  display: inline-grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border: 1px solid var(--line-strong);
  border-radius: 50%;
  font-size: var(--fs-s);
}
[aria-current='step'] .n {
  background: var(--accent);
  border-color: var(--accent-line);
  color: var(--accent-ink);
}
.done .n {
  border-color: var(--ok-soft);
  background: var(--ok-soft);
  color: var(--ok);
}
.pane {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 22px;
  border: 1px solid var(--line);
  border-radius: var(--r-l);
  background: var(--surface);
  box-shadow: var(--shadow-card);
}
.seg.wrap {
  flex-wrap: wrap;
  width: fit-content;
}
.brand-select {
  max-width: 320px;
}
.more summary {
  cursor: pointer;
  color: var(--muted);
  font-weight: var(--weight-semibold);
}
.more[open] summary {
  margin-bottom: 10px;
}
.discover {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
  flex-wrap: wrap;
}
.found {
  list-style: none;
  margin: 0;
  padding: 0;
}
.found li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 12px;
  padding: 10px 0;
  border-bottom: 1px solid var(--line);
}
.found li .btn {
  margin-left: auto;
}
.browse {
  display: flex;
  align-items: center;
  gap: 8px 12px;
  flex-wrap: wrap;
  margin-top: -4px;
}
.browse .btn.disabled {
  opacity: 0.6;
  pointer-events: none;
}
.manual {
  margin-top: -4px;
}
.url-echo {
  padding: 8px 10px;
  border-radius: var(--r-s);
  background: var(--sunken);
  color: var(--ink-2);
  overflow-wrap: anywhere;
}
.shot {
  width: 100%;
  max-width: 560px;
  aspect-ratio: 16 / 9;
  border-radius: var(--r-m);
  object-fit: cover;
}
.result {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.tips {
  margin: 0;
  padding-left: 18px;
}
.mods {
  flex-direction: row;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 18px;
}
.mods > span:first-child {
  width: 100%;
}
.enabled {
  align-self: end;
  min-height: var(--control-h);
}
.nav-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
  flex-wrap: wrap;
}
@media (max-width: 760px) {
  .wiz {
    grid-template-columns: minmax(0, 1fr);
    gap: 12px;
  }
  .steps {
    flex-direction: row;
    overflow-x: auto;
  }
  .steps button {
    white-space: nowrap;
  }
}
</style>
