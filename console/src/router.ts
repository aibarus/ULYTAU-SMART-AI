import { createRouter, createWebHashHistory, type RouteRecordRaw } from 'vue-router'
import { useSession } from './stores/session'

const routes: RouteRecordRaw[] = [
  { path: '/setup', name: 'setup', component: () => import('./views/SetupView.vue'), meta: { bare: true, public: true } },
  { path: '/login', name: 'login', component: () => import('./views/LoginView.vue'), meta: { bare: true, public: true } },
  { path: '/', name: 'overview', component: () => import('./views/OverviewView.vue') },
  { path: '/live', name: 'wall', component: () => import('./views/WallView.vue') },
  { path: '/cameras', name: 'cameras', component: () => import('./views/CamerasView.vue') },
  { path: '/cameras/new', name: 'camera-new', component: () => import('./views/CameraWizard.vue'), meta: { admin: true } },
  { path: '/cameras/:id', name: 'camera', component: () => import('./views/CameraDetail.vue'), props: true },
  { path: '/cameras/:id/edit', name: 'camera-edit', component: () => import('./views/CameraWizard.vue'), props: true, meta: { admin: true } },
  { path: '/cameras/:id/geometry', name: 'geometry', component: () => import('./views/GeometryView.vue'), props: true },
  { path: '/yellow-line', name: 'violations', component: () => import('./views/ViolationsView.vue') },
  { path: '/parking', name: 'parking', component: () => import('./views/ParkingView.vue') },
  { path: '/parking/sessions', name: 'sessions', component: () => import('./views/SessionsView.vue') },
  { path: '/parking/tariff', name: 'tariff', component: () => import('./views/TariffView.vue') },
  { path: '/parking/revenue', name: 'revenue', component: () => import('./views/RevenueView.vue') },
  { path: '/history', name: 'history', component: () => import('./views/HistoryView.vue') },
  { path: '/testing', name: 'testing', component: () => import('./views/TestingView.vue') },
  { path: '/alerts', name: 'alerts', component: () => import('./views/AlertsView.vue') },
  { path: '/telegram', name: 'telegram', component: () => import('./views/TelegramView.vue') },
  { path: '/users', name: 'users', component: () => import('./views/UsersView.vue'), meta: { admin: true } },
  { path: '/settings', name: 'settings', component: () => import('./views/SettingsView.vue') },
  { path: '/system', name: 'system', component: () => import('./views/SystemView.vue') },
  { path: '/:rest(.*)*', redirect: '/' },
]

export const router = createRouter({
  history: createWebHashHistory(),
  routes,
  scrollBehavior: (to, from, saved) => saved ?? (to.path !== from.path ? { top: 0 } : undefined),
})

router.beforeEach(async (to) => {
  const s = useSession()
  const needsSetup = await s.checkSetup()
  if (needsSetup) return to.name === 'setup' ? true : { name: 'setup' }
  if (!s.loggedIn) await s.tryLocalLogin()
  if (to.name === 'setup') return { name: s.loggedIn ? 'overview' : 'login' }
  if (!to.meta.public && !s.loggedIn) return { name: 'login', query: to.fullPath !== '/' ? { next: to.fullPath } : {} }
  if (to.name === 'login' && s.loggedIn) return { name: 'overview' }
  if (to.meta.admin && !s.isAdmin) return { name: 'overview' }
  return true
})
