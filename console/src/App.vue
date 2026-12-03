<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { api } from './api'
import { LANGS } from './i18n'
import { useSession } from './stores/session'
import { useLive } from './stores/live'
import { formatDate, formatTime } from './lib/format'
import BrandMark from './components/BrandMark.vue'
import Icon from './components/Icon.vue'
import ToastHost from './components/ToastHost.vue'

interface NavItem {
  to: string
  label: string
  icon: string
  matches?: string[]
  /** Items waiting for a decision (e.g. the yellow-line review queue); hidden when 0. */
  count?: number
}

const s = useSession()
const live = useLive()
const route = useRoute()
const { t } = useI18n()
const drawer = ref(false)
const menuButton = ref<HTMLButtonElement>()
const closeButton = ref<HTMLButtonElement>()
const content = ref<HTMLElement>()
const mobileQuery = window.matchMedia('(max-width: 960px)')
const clock = ref(Date.now() / 1000)
const tick = window.setInterval(() => { clock.value = Date.now() / 1000 }, 15000)
const collapsed = ref(false)
try {
  collapsed.value = localStorage.getItem('console.sidebar.collapsed') === 'true'
} catch {
  // The layout still works when storage is unavailable.
}

const bare = computed(() => !!route.meta.bare)
const demoLabel = computed(() => api.mocked ? t('shell.mock') : '')
const connected = computed(() => live.socketStatus === 'open')
const connectionLabel = computed(() => t(connected.value ? 'dashboard.connected' : 'shell.reconnecting'))
const initials = computed(() => Array.from(s.user?.username.trim() ?? '').slice(0, 2).join('').toLocaleUpperCase())

const nav = computed<{ title: string; items: NavItem[] }[]>(() => [
  { title: 'nav.main', items: [
    { to: '/', label: 'nav.overview', icon: 'wall' },
    { to: '/live', label: 'nav.wall', icon: 'camera' },
  ] },
  { title: 'nav.monitoring', items: [
    { to: '/parking', label: 'nav.smart_parking', icon: 'parking', matches: ['/parking/sessions', '/parking/tariff'] },
    { to: '/yellow-line', label: 'nav.violations', icon: 'yellow', count: live.pendingTotal || live.pending.length },
    { to: '/alerts', label: 'nav.alerts', icon: 'alerts' },
    { to: '/telegram', label: 'nav.telegram', icon: 'signal' },
  ] },
  { title: 'nav.insights', items: [
    { to: '/history', label: 'nav.history', icon: 'history' },
    { to: '/parking/revenue', label: 'nav.reports', icon: 'signal' },
  ] },
  { title: 'nav.g_system', items: [
    { to: '/cameras', label: 'nav.cameras', icon: 'cameras' },
    { to: '/testing', label: 'nav.testing', icon: 'testing' },
    ...(s.isAdmin ? [{ to: '/users', label: 'nav.users', icon: 'users' }] : []),
    { to: '/settings', label: 'nav.settings', icon: 'settings' },
    { to: '/system', label: 'nav.system', icon: 'system' },
  ] },
])

function isCurrent(item: NavItem): boolean {
  const path = route.path.replace(/\/$/, '') || '/'
  return path === item.to || !!item.matches?.includes(path) ||
    (item.to === '/cameras' && path.startsWith('/cameras/'))
}

const currentGroup = computed(() => nav.value.find((g) => g.items.some(isCurrent)))
const currentItem = computed(() => currentGroup.value?.items.find(isCurrent))
const collapseLabel = computed(() => t(collapsed.value ? 'shell.expand_nav' : 'shell.collapse_nav'))

async function openDrawer(): Promise<void> {
  drawer.value = true
  await nextTick()
  if (drawer.value) closeButton.value?.focus({ preventScroll: true })
}

async function closeDrawer(restoreFocus = true): Promise<void> {
  drawer.value = false
  if (restoreFocus) {
    await nextTick()
    menuButton.value?.focus()
  }
}

function onDrawerKey(event: KeyboardEvent): void {
  if (drawer.value && event.key === 'Tab') {
    const items = (event.currentTarget as HTMLElement)
      .querySelectorAll<HTMLElement>('a[href], button:not([disabled]), select')
    const visible = [...items].filter((item) => item.getClientRects().length)
    const first = visible[0]
    const last = visible[visible.length - 1]
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault()
      last?.focus()
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault()
      first?.focus()
    }
  }
}

function onEscape(event: KeyboardEvent): void {
  if (drawer.value && event.key === 'Escape' && !event.defaultPrevented) {
    event.preventDefault()
    void closeDrawer()
  }
}

function onLayoutChange(): void {
  if (!mobileQuery.matches && drawer.value) void closeDrawer(false)
}

mobileQuery.addEventListener('change', onLayoutChange)
window.addEventListener('keydown', onEscape)
onBeforeUnmount(() => {
  window.clearInterval(tick)
  mobileQuery.removeEventListener('change', onLayoutChange)
  window.removeEventListener('keydown', onEscape)
})
watch(collapsed, (value) => {
  try {
    localStorage.setItem('console.sidebar.collapsed', String(value))
  } catch {
    // Layout preference is optional.
  }
})
watch(() => s.loggedIn, (value) => {
  if (value) {
    void live.start()
  } else {
    live.stop()
  }
}, { immediate: true })
watch(() => route.fullPath, () => {
  if (drawer.value) void closeDrawer()
})
</script>

<template>
  <RouterView v-if="bare" />
  <div v-else class="shell" :class="{ 'nav-open': drawer, 'is-collapsed': collapsed }">
    <a class="skip-link" href="#main-content" :inert="drawer" @click.prevent="content?.focus()">{{ t('shell.skip') }}</a>
    <aside
      id="console-sidebar"
      class="sidebar"
      :role="drawer ? 'dialog' : undefined"
      :aria-modal="drawer ? true : undefined"
      :aria-label="t('shell.nav')"
      @keydown="onDrawerKey"
    >
      <div class="sidebar-top">
        <RouterLink to="/" class="brand" :aria-label="t('nav.overview')" @click="drawer && closeDrawer()">
          <BrandMark />
          <span class="brand-copy"><strong class="type-brand">Smart City AI</strong><span>{{ t('shell.product') }}</span></span>
        </RouterLink>
        <button ref="closeButton" class="side-button mobile-only" type="button" :aria-label="t('common.close')" @click="closeDrawer()">
          <Icon name="x" :size="20" />
        </button>
      </div>
      <nav class="nav" :aria-label="t('shell.nav')">
        <div v-for="group in nav" :key="group.title" class="nav-group">
          <p class="nav-title">{{ t(group.title) }}</p>
          <RouterLink
            v-for="item in group.items"
            :key="item.to"
            :to="item.to"
            class="nav-item"
            :class="{ 'is-active': isCurrent(item) }"
            :aria-current="isCurrent(item) ? (route.path === item.to ? 'page' : 'location') : undefined"
            :aria-label="t(item.label)"
            :title="collapsed && !drawer ? t(item.label) : undefined"
            @click="drawer && item.to === route.path && closeDrawer()"
          >
            <Icon :name="item.icon" :size="19" />
            <span class="nav-label">{{ t(item.label) }}</span>
            <span v-if="item.count" class="nav-count num">{{ item.count > 99 ? '99+' : item.count }}</span>
          </RouterLink>
        </div>
      </nav>
      <div class="sidebar-foot">
        <label class="side-language" :title="t('shell.language')">
          <Icon name="globe" :size="19" />
          <select :value="s.lang" :aria-label="t('shell.language')" @change="s.setLang(($event.target as HTMLSelectElement).value as typeof s.lang)">
            <option v-for="language in LANGS" :key="language.code" :value="language.code" :lang="language.code">{{ language.name }}</option>
          </select>
          <Icon name="down" :size="14" class="language-arrow" />
        </label>
        <div class="connection" :class="{ connected }" :title="connectionLabel" role="status" :aria-label="connectionLabel">
          <span class="connection-dot" />
          <span class="connection-copy">{{ connectionLabel }}</span>
        </div>
      </div>
    </aside>
    <div v-if="drawer" class="scrim" aria-hidden="true" @click="closeDrawer()" />

    <header class="top" :inert="drawer">
      <button ref="menuButton" class="btn btn-quiet btn-icon mobile-only" type="button" :aria-label="t('shell.menu')" :aria-expanded="drawer" aria-controls="console-sidebar" @click="openDrawer">
        <Icon name="menu" :size="22" />
      </button>
      <button class="btn btn-quiet btn-icon desktop-only" type="button" :aria-label="collapseLabel" :title="collapseLabel" :aria-expanded="!collapsed" aria-controls="console-sidebar" @click="collapsed = !collapsed">
        <Icon name="sidebar" :size="21" />
      </button>
      <div v-if="currentGroup && currentItem" class="breadcrumbs">
        <span class="crumb-group">{{ t(currentGroup.title) }}</span>
        <Icon name="chevron" :size="13" class="crumb-group" />
        <b>{{ t(currentItem.label) }}</b>
      </div>
      <span class="spacer" />
      <span v-if="demoLabel" class="chip warn mockchip" :title="t('shell.mock_hint')">{{ demoLabel }}</span>
      <span class="clock mono" :title="t('shell.tz')"><Icon name="calendar" :size="17" />{{ formatDate(clock) }} <span>{{ formatTime(clock) }}</span></span>
      <button class="btn btn-quiet btn-icon" type="button" :aria-label="t('shell.theme')" :title="t('shell.theme')" @click="s.theme = s.theme === 'dark' ? 'light' : 'dark'">
        <Icon :name="s.theme === 'dark' ? 'sun' : 'moon'" :size="19" />
      </button>
      <RouterLink v-if="s.user" to="/settings" class="avatar" :title="s.user.username" :aria-label="t('nav.settings')">{{ initials }}</RouterLink>
    </header>

    <main id="main-content" ref="content" class="main" tabindex="-1" :inert="drawer">
      <RouterView v-slot="{ Component }">
        <Transition name="page-enter">
          <component :is="Component" :key="route.name === 'camera-new' || route.name === 'camera-edit' ? route.path : undefined" />
        </Transition>
      </RouterView>
    </main>
  </div>
  <ToastHost />
</template>

<style scoped>
.shell {
  display: grid;
  grid-template-columns: var(--sidebar-width) minmax(0, 1fr);
  grid-template-rows: var(--top-height) 1fr;
  min-height: 100dvh;
  transition: grid-template-columns var(--motion);
}
.shell.is-collapsed { grid-template-columns: 76px minmax(0, 1fr); }
.sidebar {
  grid-column: 1;
  grid-row: 1 / -1;
  position: sticky;
  top: 0;
  z-index: 25;
  height: 100dvh;
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: var(--brand);
  color: var(--on-brand);
}
.sidebar-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 82px;
  padding: 16px 20px;
  border-bottom: 1px solid var(--sidebar-line);
}
.brand {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
  text-decoration: none;
}
.brand-copy { display: grid; gap: 3px; min-width: 0; line-height: var(--lh-meta); }
.brand-copy strong { color: white; white-space: nowrap; }
.brand-copy span { color: var(--sidebar-muted); font-size: var(--fs-xs); }
.nav {
  flex: 1;
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--brand-secondary) transparent;
  padding: 14px 12px;
}
.nav-group + .nav-group { margin-top: 12px; }
.nav-title {
  padding: 0 10px 5px;
  color: var(--sidebar-muted);
  font-size: var(--fs-2xs);
  font-weight: var(--weight-semibold);
  text-transform: uppercase;
  letter-spacing: var(--tracking-label);
}
.nav-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 11px;
  min-height: 39px;
  padding: 6px 10px;
  border-radius: 9px;
  color: var(--on-brand);
  text-decoration: none;
  font-size: var(--fs-nav);
  font-weight: var(--weight-medium);
  line-height: var(--lh-control);
  transition: background-color var(--motion), color var(--motion);
}
.nav-item .icon { color: var(--sidebar-muted); }
.nav-item:hover { background: var(--sidebar-hover); color: white; }
.nav-item.is-active { background: var(--sidebar-active); color: white; font-weight: var(--weight-semibold); }
.nav-item.is-active .icon { color: var(--brand-mint); }
.nav-item.is-active::after {
  content: '';
  width: 6px;
  height: 6px;
  margin-left: auto;
  flex: none;
  border-radius: 50%;
  background: var(--brand-mint);
}
.nav-count {
  margin-left: auto;
  min-width: 20px;
  padding: 0 6px;
  border-radius: var(--r-pill);
  background: var(--warning-color);
  color: var(--brand);
  font-size: var(--fs-2xs);
  font-weight: var(--weight-bold);
  line-height: 18px;
  text-align: center;
}
.nav-item:has(.nav-count).is-active::after { display: none; }
.sidebar :focus-visible { outline-color: var(--brand-mint); }
.sidebar-foot { padding: 10px 12px 14px; border-top: 1px solid var(--sidebar-line); }
.side-language {
  position: relative;
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 36px;
  padding: 0 10px;
  border-radius: 8px;
  color: var(--sidebar-muted);
}
.side-language:hover, .side-language:focus-within { background: var(--sidebar-hover); }
.side-language select {
  appearance: none;
  position: absolute;
  inset: 0;
  width: 100%;
  min-width: 0;
  padding: 0 30px 0 39px;
  border: 0;
  border-radius: inherit;
  background: transparent;
  color: var(--on-brand);
  font: inherit;
  font-size: var(--fs-s);
  cursor: pointer;
}
.side-language option { background: var(--brand); color: white; }
.language-arrow { margin-left: auto; }
.connection {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 34px;
  padding: 2px 10px;
  color: var(--sidebar-muted);
  font-size: var(--fs-xs);
  font-weight: var(--weight-medium);
}
.connection-dot {
  width: 8px;
  height: 8px;
  margin: 0 4px;
  flex: none;
  border-radius: 50%;
  background: var(--warning-color);
}
.connected .connection-dot { background: var(--brand-mint); }
.top {
  grid-column: 2;
  position: sticky;
  top: 0;
  z-index: 20;
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 0 var(--page-gutter);
  background: var(--surface);
  border-bottom: 1px solid var(--line);
}
.breadcrumbs, .clock { display: flex; align-items: center; gap: 8px; color: var(--muted); font-size: var(--fs-s); }
.breadcrumbs { min-width: 0; }
.breadcrumbs b { overflow-wrap: anywhere; color: var(--ink); }
.crumb-group, .clock { white-space: nowrap; }
.clock span { color: var(--ink); font-weight: var(--weight-semibold); }
.avatar {
  display: grid;
  width: 36px;
  height: 36px;
  flex: none;
  place-items: center;
  border-radius: 50%;
  background: var(--accent-soft);
  color: var(--ink);
  font-size: var(--fs-xs);
  font-weight: var(--weight-semibold);
  text-decoration: none;
}
.avatar:hover { box-shadow: inset 0 0 0 1px var(--accent-line); }
.main { grid-column: 2; min-width: 0; outline: none; }
.skip-link {
  position: fixed;
  top: -100px;
  left: 12px;
  z-index: 60;
  padding: 8px 16px;
  border-radius: 8px;
  background: var(--surface);
}
.skip-link:focus { top: 12px; }
.page-enter-enter-active { transition: opacity var(--motion), transform var(--motion); }
.page-enter-enter-from { opacity: 0; transform: translateY(4px); }
.mobile-only, .scrim { display: none; }

@media (min-width: 961px) {
  .is-collapsed .sidebar-top { padding-inline: 18px; }
  .is-collapsed .brand-copy, .is-collapsed .nav-title, .is-collapsed .nav-label,
  .is-collapsed .connection-copy, .is-collapsed .language-arrow,
  .is-collapsed .nav-item.is-active::after, .is-collapsed .nav-count { display: none; }
  .is-collapsed .nav-item, .is-collapsed .side-language, .is-collapsed .connection { justify-content: center; }
  .is-collapsed .side-language select { color: transparent; padding: 0; }
  .is-collapsed .nav-group + .nav-group { padding-top: 8px; margin-top: 8px; border-top: 1px solid var(--sidebar-line); }
}
@media (min-width: 961px) and (max-height: 800px) {
  .sidebar-top { min-height: 72px; }
  .nav { padding-block: 10px; }
  .nav-item { min-height: 35px; }
  .nav-group + .nav-group { margin-top: 8px; }
}
@media (max-width: 960px) {
  .shell, .shell.is-collapsed { grid-template-columns: minmax(0, 1fr); transition: none; }
  .top, .main { grid-column: 1; }
  .desktop-only { display: none; }
  .mobile-only { display: inline-flex; }
  .sidebar {
    position: fixed;
    inset: 0 auto 0 0;
    z-index: 40;
    width: min(288px, calc(100vw - 48px));
    visibility: hidden;
    transform: translateX(-100%);
    transition: transform var(--motion), visibility 0s linear 180ms;
  }
  .nav-open .sidebar { visibility: visible; transform: translateX(0); transition: transform var(--motion); }
  :global(body:has(.nav-open)) { overflow: hidden; }
  .nav-open .scrim { display: block; position: fixed; inset: 0; z-index: 35; background: var(--scrim); }
  .side-button {
    align-items: center;
    justify-content: center;
    width: 38px;
    height: 38px;
    flex: none;
    border: 0;
    border-radius: var(--r-s);
    background: transparent;
    color: var(--on-brand);
    cursor: pointer;
  }
  .side-button:hover { background: var(--sidebar-hover); }
}
@media (max-width: 620px) {
  .top { gap: 6px; padding-inline: 12px; }
  .crumb-group, .clock, .avatar { display: none; }
  .mockchip { font-size: var(--fs-2xs); }
}
</style>
