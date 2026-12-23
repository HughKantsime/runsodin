import { english } from '../i18n/translate'
import { format, isSameDay } from 'date-fns'
import type { AttendedHoursConfig, AttendedHoursDay } from '../api/system'
import type { Printer, PrintJob, TimelineResponse, TimelineWindow } from '../types'
import { displayName } from './displayName'
import { isPrintingState, parseServerDate } from './shared'

export const ATTENDED_DAYS: { key: AttendedHoursDay; label: string; short: string }[] = [
  { key: 'mon', label: 'Monday', short: 'Mon' },
  { key: 'tue', label: 'Tuesday', short: 'Tue' },
  { key: 'wed', label: 'Wednesday', short: 'Wed' },
  { key: 'thu', label: 'Thursday', short: 'Thu' },
  { key: 'fri', label: 'Friday', short: 'Fri' },
  { key: 'sat', label: 'Saturday', short: 'Sat' },
  { key: 'sun', label: 'Sunday', short: 'Sun' },
]

export const WEEKDAY_KEYS: AttendedHoursDay[] = ['mon', 'tue', 'wed', 'thu', 'fri']

export const MAX_WINDOWS_PER_DAY = 4

export function localizedDays(locale: string, weekday: 'long' | 'short' = 'long') {
  const formatter = new Intl.DateTimeFormat(locale, { weekday, timeZone: 'UTC' })
  // ATTENDED_DAYS starts on Monday, as did January 2024.
  return ATTENDED_DAYS.map(({ key }, index) => ({
    key, label: formatter.format(Date.UTC(2024, 0, 1 + index)),
  }))
}

export function emptyAttendedHours(): AttendedHoursConfig {
  return {
    enabled: false,
    weekly: { mon: [], tue: [], wed: [], thu: [], fri: [], sat: [], sun: [] },
    visits: [],
    away: [],
    bed_clear_minutes: 5,
  }
}

export function normalizeAttendedHours(raw?: Partial<AttendedHoursConfig> | null): AttendedHoursConfig {
  const base = emptyAttendedHours()
  if (!raw || typeof raw !== 'object') return base
  const weekly = { ...base.weekly }
  if (raw.weekly && typeof raw.weekly === 'object') {
    for (const { key } of ATTENDED_DAYS) {
      const entries = raw.weekly[key]
      weekly[key] = Array.isArray(entries)
        ? entries.filter((w): w is [string, string] => Array.isArray(w) && w.length === 2).map(([s, e]) => [String(s), String(e)])
        : []
    }
  }
  return {
    enabled: Boolean(raw.enabled),
    weekly,
    visits: Array.isArray(raw.visits) ? raw.visits.map(v => ({ start: String(v.start), end: String(v.end) })) : [],
    away: Array.isArray(raw.away) ? raw.away.map(v => ({ start: String(v.start), end: String(v.end) })) : [],
    bed_clear_minutes: typeof raw.bed_clear_minutes === 'number' && Number.isFinite(raw.bed_clear_minutes)
      ? Math.max(0, Math.min(120, Math.round(raw.bed_clear_minutes)))
      : 5,
  }
}

const ACTIVE_STATUSES = new Set(['pending', 'scheduled', 'printing', 'paused'])

/** Plain-language expected finish line, e.g. "Finishes Tue 03:10 · nobody there until 05:00". */
export function formatExpectedFinish(job: {
  status?: string | null
  expected_end?: string | null
  scheduled_end?: string | null
  finish_attended?: boolean | null
  ready_at?: string | null
}, t = english, locale?: string): string | null {
  if (!job.status || !ACTIVE_STATUSES.has(job.status)) return null
  if (job.finish_attended == null) return null
  const finishRaw = job.expected_end || job.scheduled_end || (job.finish_attended ? job.ready_at : null)
  if (!finishRaw) return null
  const finishDate = parseServerDate(finishRaw)
  if (Number.isNaN(finishDate.getTime())) return null
  const time = weekdayTime(finishDate, locale)
  const finishLabel = t('jobs.finish', { time })
  if (job.finish_attended) return finishLabel
  if (!job.ready_at) return t('jobs.nobody', { time })
  const readyDate = parseServerDate(job.ready_at)
  if (Number.isNaN(readyDate.getTime())) return finishLabel
  const readyText = isSameDay(finishDate, readyDate)
    ? format(readyDate, 'HH:mm')
    : weekdayTime(readyDate, locale)
  return t('jobs.unattended', { time, ready: readyText })
}

/** Complement of attended windows within [rangeStartMs, rangeEndMs] for timeline shading. */
export function unattendedRanges(
  rangeStartMs: number,
  rangeEndMs: number,
  attendedWindows: TimelineWindow[],
): { startMs: number; endMs: number }[] {
  if (rangeEndMs <= rangeStartMs) return []
  const intervals = attendedWindows
    .map(w => ({
      startMs: Math.max(rangeStartMs, parseServerDate(w.start).getTime()),
      endMs: Math.min(rangeEndMs, parseServerDate(w.end).getTime()),
    }))
    .filter(w => Number.isFinite(w.startMs) && Number.isFinite(w.endMs) && w.endMs > w.startMs)
    .sort((a, b) => a.startMs - b.startMs)

  const gaps: { startMs: number; endMs: number }[] = []
  let cursor = rangeStartMs
  for (const win of intervals) {
    if (win.startMs > cursor) {
      gaps.push({ startMs: cursor, endMs: win.startMs })
    }
    if (win.endMs > cursor) {
      cursor = win.endMs
    }
  }
  if (cursor < rangeEndMs) {
    gaps.push({ startMs: cursor, endMs: rangeEndMs })
  }
  return gaps
}

export interface TimelineBand {
  kind: 'unavailable' | 'unattended'
  left: number
  width: number
}

/** Scale to pixels in the planner or percentages in Foundry. Shade each instant only once. */
export function timelineBands(data: TimelineResponse | undefined, start: number, end: number, width: number) {
  const scale = width / (end - start)
  const closed = new Map<number, TimelineWindow[]>()
  for (const { printer_id, starts_at, ends_at } of data?.unavailable ?? []) {
    const windows = closed.get(printer_id) ?? []
    windows.push({ start: starts_at, end: ends_at })
    closed.set(printer_id, windows)
  }

  const bands = (windows: TimelineWindow[]): TimelineBand[] => {
    // Exclude the printer's own shading from the gaps in farm attendance.
    const gaps = data?.attended_hours_enabled
      ? unattendedRanges(start, end, [...(data.attended_windows ?? []), ...windows]) : []
    const result: TimelineBand[] = gaps.map(({ startMs, endMs }) => ({
      kind: 'unattended', left: (startMs - start) * scale, width: (endMs - startMs) * scale,
    }))
    for (const window of windows) {
      const from = Math.max(start, +parseServerDate(window.start))
      const to = Math.min(end, +parseServerDate(window.end))
      if (to > from) result.push({ kind: 'unavailable', left: (from - start) * scale, width: (to - from) * scale })
    }
    return result
  }
  const common = bands([])
  return (printerId: number) => {
    const windows = closed.get(printerId)
    return windows ? bands(windows) : common
  }
}

export interface PrinterFinishingSoon {
  printer: Printer
  jobName: string
  finishMs: number
}

/** Printers whose current print has a known live finish before the window ends. */
export function printersDoneBefore(
  windowEndMs: number,
  printers: Printer[],
  prints: PrintJob[] = [],
  nowMs: number = Date.now(),
): PrinterFinishingSoon[] {
  if (!Number.isFinite(windowEndMs)) return []
  const items: PrinterFinishingSoon[] = []
  for (const printer of printers) {
    const live = prints
      .filter(p => p.printer_id === printer.id && p.status === 'running')
      .sort((a, b) => b.id - a.id)[0]
    if (!live || !isPrintingState(printer.gcode_state)) continue
    const remaining = live.remaining_minutes
    if (typeof remaining !== 'number' || !Number.isFinite(remaining) || remaining < 0) continue
    const finishMs = nowMs + remaining * 60_000
    if (finishMs < windowEndMs) items.push({ printer, jobName: displayName(live), finishMs })
  }
  return items.sort((a, b) => a.finishMs - b.finishMs)
}

function weekdayTime(date: Date, locale?: string) {
  return locale ? date.toLocaleString(locale, { weekday: 'short', hour: '2-digit', minute: '2-digit' }) : format(date, 'EEE HH:mm')
}

export function formatWindowEnd(endIso: string, nowMs: number = Date.now(), locale?: string): string {
  const endDate = parseServerDate(endIso)
  if (Number.isNaN(endDate.getTime())) return ''
  const nowDate = new Date(nowMs)
  return isSameDay(endDate, nowDate) ? format(endDate, 'HH:mm') : weekdayTime(endDate, locale)
}
