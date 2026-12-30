import { english } from '../../i18n/translate'
import { format } from 'date-fns'
import type { Job } from '../../types/job'
import { parseServerDate } from '../../utils/shared'

/** One plain line saying what the job is waiting for (server-computed waiting_reason). */
export function waitingLine(reason: NonNullable<Job['waiting_reason']>, t = english, locale?: string): string {
  if (reason.code === 'printer_offline_long') {
    return typeof reason.hours === 'number' && Number.isFinite(reason.hours)
      ? t('waiting.printer_offline_long', { count: reason.hours })
      : t('waiting.unavailable')
  }
  if (reason.code === 'circuit_limit') {
    return reason.circuit_name ? t('waiting.circuit_limit', { name: reason.circuit_name }) : t('waiting.power')
  }
  if (reason.code === 'no_printer_can_run_it' && reason.nozzle) {
    if (reason.nozzle.scope === 'loaded') return t('waiting.nozzle_mismatch_loaded', reason.nozzle)
    return t('waiting.nozzle_mismatch', reason.nozzle)
  }
  if (reason.code === 'printer_busy' && reason.ahead != null && reason.ahead >= 1) {
    return t('waiting.behind', { count: reason.ahead })
  }
  const labels: Record<string, string> = {
    outside_available_hours: t('waiting.hours'), longer_than_available_hours: t('waiting.hours_long'),
    awaiting_approval: t('waiting.approval'), scheduled_later: t('waiting.later'),
    on_hold: t('waiting.hold'), needs_filament_mapping: t('waiting.mapping'),
    plug_wake_failed: t('waiting.plug_wake_failed'),
    printer_offline: t('waiting.offline'), printer_busy: t('waiting.busy'), quiet_hours: t('waiting.quiet'),
    staggered_start: t('waiting.staggered'), no_printer_can_run_it: t('waiting.unavailable'), dispatch_refused: t('waiting.refused'),
  }
  const known = Object.prototype.hasOwnProperty.call(labels, reason.code)
  const detail = reason.detail?.trim()
  // The server words the missing material or tag and the refusal; the other codes are worded here.
  if (detail && (reason.code === 'no_printer_can_run_it' || reason.code === 'dispatch_refused' || reason.code === 'staggered_start' || !known)) {
    if ((locale ?? t.locale) !== 'en') return detail
    return detail.charAt(0).toUpperCase() + detail.slice(1)
  }
  const time = reason.until && waitingTime(reason.until, locale)
  if (time) {
    if (reason.code === 'scheduled_later') return t('waiting.after', { time })
    if (reason.code === 'printer_busy') return t('waiting.busy_until', { time })
    if (reason.code === 'quiet_hours') return t('waiting.quiet_until', { time })
    if (reason.code === 'outside_available_hours') return t('waiting.hours_until', { time })
  }
  if (known) return labels[reason.code]
  if (reason.code === 'printer_reserved') return t('waiting.reserved')
  if (reason.code === 'plate_clear') return t('waiting.plate_clear')
  return t.locale === 'en' ? reason.code.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase()) : reason.code
}

export function waitingTime(value: string, locale?: string): string {
  const until = parseServerDate(value)
  if (Number.isNaN(until.getTime())) return ''
  const today = until.toDateString() === new Date().toDateString()
  return locale && !today ? until.toLocaleString(locale, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
    : format(until, today ? 'HH:mm' : 'MMM d HH:mm')
}
