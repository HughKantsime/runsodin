import type { AccountingCause } from '../types/archive'
import type { Translate } from './translate'

export function badgeText(t: Translate, text: string | null | undefined, fallback: string) {
  return text ? t(`archive.badge.${text}`, fallback) : fallback
}

// Summaries only carry a title. Older servers and refusals have no text identifier.
export function causeText(t: Translate, cause?: Partial<AccountingCause>) {
  const { text, title, next_step } = cause ?? {}
  return {
    title: text ? t(`archive.cause.${text}.title`, title) : title,
    next: text && next_step ? t(`archive.cause.${text}.next`, next_step) : next_step,
  }
}
