import { english } from '../i18n/translate'

/**
 * "N minutes/hours/days ago" from an age in minutes.
 * Minutes under 1 h, hours under 48 h, then days. Under 1 minute (or not a number) reads "just now".
 * (AlertBell and DetectionFeed keep private helpers with different cut-offs; they are left alone.)
 */
export function formatMinutesAgo(minutes: number, t = english): string {
  const m = Math.floor(minutes)
  if (!Number.isFinite(m) || m < 1) return t('age.now')
  if (m < 60) return t('age.minutes', { count: m })
  const hours = Math.floor(m / 60)
  if (hours < 48) return t('age.hours', { count: hours })
  return t('age.days', { count: Math.floor(hours / 24) })
}
