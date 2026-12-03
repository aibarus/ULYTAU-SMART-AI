import { api, ApiError } from './index'
import { getToken, unauthorized } from './auth'

// Telegram subscription bot (/api/telegram). Kept apart from the main Api contract; the mock
// below answers when the console runs with VITE_MOCK=1.

export type TelegramNotify = { tolls: boolean; fines: boolean; camera_offline: boolean }
export type TelegramState = 'off' | 'starting' | 'running' | 'error' | 'unauthorized' | 'conflict'

export interface TelegramStatus {
  configured: boolean
  enabled: boolean
  token: string // "***" when set: the real token never comes back
  token_hint: string
  has_password: boolean
  notify: TelegramNotify
  running: boolean
  state: TelegramState
  error: string | null
  since: number
  last_poll_ts: number | null
  bot_username: string | null
  bot_name: string | null
  link: string | null
  subscribers: number
  language: string
}

export interface TelegramInput {
  token?: string
  password?: string
  enabled?: boolean
  notify?: Partial<TelegramNotify>
  drop_subscribers?: boolean
}

export interface TelegramSubscriber {
  id: number
  chat_id: number
  username: string | null
  first_name: string
  language: string
  subscribed_ts: number
  last_sent_ts: number | null
  sent_count: number
}

export interface TelegramTestResult { sent: number; failed: number; removed: number; errors: string[] }

export interface TelegramApi {
  status(): Promise<TelegramStatus>
  save(body: TelegramInput): Promise<TelegramStatus>
  test(): Promise<TelegramTestResult>
  subscribers(): Promise<TelegramSubscriber[]>
  removeSubscriber(id: number): Promise<void>
}

export async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {}
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  let res: Response
  try {
    res = await fetch(path, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined })
  } catch {
    throw new ApiError(0, 'network')
  }
  if (res.status === 401) unauthorized()
  if (!res.ok) {
    let message = res.statusText
    try {
      const j = await res.json()
      message = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail ?? j)
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message)
  }
  return (res.status === 204 ? undefined : await res.json()) as T
}

const httpTelegram: TelegramApi = {
  status: () => req('GET', '/api/telegram'),
  save: (b) => req('PUT', '/api/telegram', b),
  test: () => req('POST', '/api/telegram/test', {}),
  subscribers: () => req('GET', '/api/telegram/subscribers'),
  removeSubscriber: (id) => req('DELETE', `/api/telegram/subscribers/${id}`),
}

// ---------------------------------------------------------------- mock
const now = () => Date.now() / 1000
const mockState = {
  token: '',
  password: false,
  enabled: true,
  notify: { tolls: true, fines: true, camera_offline: false } as TelegramNotify,
  subs: [
    { id: 1, chat_id: 501234567, username: 'aruzhan_k', first_name: 'Аружан', language: 'kk', subscribed_ts: now() - 86400 * 3, last_sent_ts: now() - 600, sent_count: 14 },
    { id: 2, chat_id: 509876543, username: null, first_name: 'Ерлан', language: 'ru', subscribed_ts: now() - 3600 * 5, last_sent_ts: null, sent_count: 0 },
  ] as TelegramSubscriber[],
}
const delay = <T>(v: T) => new Promise<T>((r) => setTimeout(() => r(structuredClone(v)), 150))

function mockStatus(): TelegramStatus {
  const on = !!mockState.token && mockState.enabled
  return {
    configured: !!mockState.token, enabled: mockState.enabled, token: mockState.token ? '***' : '',
    token_hint: mockState.token ? `${mockState.token.split(':')[0]}:…` : '', has_password: mockState.password,
    notify: { ...mockState.notify }, running: on, state: on ? 'running' : 'off', error: null, since: now() - 120,
    last_poll_ts: on ? now() - 3 : null, bot_username: on ? 'smart_city_parking_bot' : null, bot_name: on ? 'Smart City' : null,
    link: on ? 'https://t.me/smart_city_parking_bot' : null, subscribers: mockState.subs.length, language: 'kk',
  }
}

const mockTelegram: TelegramApi = {
  status: () => delay(mockStatus()),
  save: async (b) => {
    if (b.token !== undefined && b.token !== '***') {
      if (b.token && !/^\d{3,}:[\w-]{20,}$/.test(b.token)) throw new ApiError(422, 'token: expected the form 123456789:AA... given by @BotFather')
      mockState.token = b.token
    }
    if (b.password) {
      if (b.password.length < 4) throw new ApiError(422, 'password: 4 to 128 characters')
      mockState.password = true
      if (b.drop_subscribers) mockState.subs = []
    }
    if (b.enabled !== undefined) mockState.enabled = b.enabled
    if (b.notify) Object.assign(mockState.notify, b.notify)
    return delay(mockStatus())
  },
  test: async () => {
    if (!mockState.token) throw new ApiError(409, 'telegram bot is not configured')
    return delay({ sent: mockState.subs.length, failed: 0, removed: 0, errors: [] })
  },
  subscribers: () => delay(mockState.subs),
  removeSubscriber: async (id) => {
    mockState.subs = mockState.subs.filter((s) => s.id !== id)
    await delay(null)
  },
}

export function telegramApi(): TelegramApi {
  return api.mocked ? mockTelegram : httpTelegram
}
