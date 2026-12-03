import { useI18n } from 'vue-i18n'
import type { ZoneKind } from '../api/types'

/** Translators for enum values (`enum.<type>.<value>`) and the "Car · sedan · blue" description. */
export function useWords() {
  const { t, te } = useI18n()
  const en = (type: string, value: string | null | undefined): string => {
    if (!value) return '—'
    const key = `enum.${type}.${value}`
    return te(key) ? t(key) : value
  }
  /** How an operator names a car without a plate: "серый седан", "белый автобус". */
  const describe = (x: { cls?: string | null; body?: string | null; colour?: string | null; plate?: string | null }): string => {
    const colour = x.colour && x.colour !== 'unknown' ? en('colour', x.colour) : ''
    const kind = x.body && x.body !== 'unknown' && x.cls !== 'bus' && x.cls !== 'truck' && x.cls !== 'motorcycle'
      ? en('body', x.body)
      : x.cls ? en('cls', x.cls).toLocaleLowerCase() : ''
    const out = [colour, kind].filter(Boolean).join(' ')
    const name = out ? out.charAt(0).toLocaleUpperCase() + out.slice(1) : t('car.unknown')
    return x.plate && x.plate !== 'NA' ? `${name} · ${x.plate}` : name
  }
  /** Road-marking number of a yellow zone kind ("1.4", "1.10", "1.17"); empty for other kinds. */
  const zoneCode = (k: ZoneKind | string): string =>
    k === 'yellow_1_4' ? '1.4' : k === 'yellow_1_10' ? '1.10' : k === 'yellow_1_17' ? '1.17' : ''
  /** Plain durations: "10 с", "6 мин", "1 ч 5 мин". Seconds only under a minute. */
  const duration = (s: number): string => {
    const total = Math.max(0, Math.floor(s))
    const h = Math.floor(total / 3600)
    const m = Math.floor((total % 3600) / 60)
    if (h) return m ? t('time.h_m', { h, m }) : t('time.h', { h })
    if (m) return t('time.m', { m })
    return t('time.s', { s: total })
  }
  /** "≈6 мин" for a time still to come. */
  const about = (s: number): string => (s >= 60 ? '≈' : '') + duration(s >= 60 ? Math.round(s / 60) * 60 : s)
  const ago = (ts: number): string => {
    const d = Date.now() / 1000 - ts
    if (d < 60) return t('time.just_now')
    if (d < 3600) return t('time.min_ago', { n: Math.floor(d / 60) })
    if (d < 86400) return t('time.h_ago', { n: Math.floor(d / 3600) })
    return t('time.d_ago', { n: Math.floor(d / 86400) })
  }
  return { en, describe, zoneCode, duration, about, ago }
}
