import type { AccountingCause, FilamentReason, RefusalParams } from '../types/archive'
import en from './en.json'
import { requestMessage } from './requestError'
import type { Translate } from './translate'

export function badgeText(t: Translate, text: string | null | undefined, fallback: string) {
  return text ? t(`archive.badge.${text}`, fallback) : fallback
}

export function refusalText(t: Translate, text: string | null | undefined, params: RefusalParams | null | undefined, fallback: string) {
  const key = `archive.refusal.${text}`
  if (!text || !Object.prototype.hasOwnProperty.call(en, key)) return fallback
  const values = Object.fromEntries(Object.entries(params ?? {}).map(([name, value]) => [
    name, typeof value === 'number'
      ? new Intl.NumberFormat(t.locale, { maximumFractionDigits: 6, useGrouping: false }).format(value)
      : value,
  ]))
  const message = t(key, values)
  return /\{\w+\}/.test(message) ? fallback : message
}

export function reasonText(t: Translate, value?: FilamentReason) {
  return value?.reason && refusalText(t, value.reason_text, value.reason_params, value.reason)
}

export function refusalMessage(error: Error, t: Translate, showCode = false) {
  const detail = (error as { detail?: { code?: string; message?: string; text?: string; params?: RefusalParams } }).detail
  if (typeof detail?.message !== 'string') return requestMessage(error, t)
  const message = refusalText(t, detail.text, detail.params, detail.message)
  return showCode && detail.code ? `${detail.code} · ${message}` : message
}

// Summaries only carry a title. Older servers may omit the text identifier.
export function causeText(t: Translate, cause?: Partial<AccountingCause>) {
  const { text, title, next_step } = cause ?? {}
  if (cause?.code === 'not_settleable') return { title: refusalText(t, text, undefined, title ?? ''), next: next_step }
  return {
    title: text ? t(`archive.cause.${text}.title`, title) : title,
    next: text && next_step ? t(`archive.cause.${text}.next`, next_step) : next_step,
  }
}
