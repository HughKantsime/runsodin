import { english } from '../i18n/translate'
// The farm's time zone (Settings > General): the server counts "today" and daily totals in it.
// Instants are still shown in each viewer's own zone; these helpers only say when the two differ.

/** Minutes east of UTC that `zone` is at `at`; null for a zone this browser does not know. */
export function zoneOffsetMinutes(zone: string, at: Date = new Date()): number | null {
  try {
    const parts = new Intl.DateTimeFormat('en-US', { timeZone: zone, hourCycle: 'h23', year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric' }).formatToParts(at)
    const n = (type: string) => Number(parts.find(p => p.type === type)?.value)
    return Math.round((Date.UTC(n('year'), n('month') - 1, n('day'), n('hour'), n('minute')) - at.getTime()) / 60000)
  } catch { return null }
}

/** Short name of `zone` at `at`, such as "EST"; the IANA name when the browser has none. */
export function zoneShortName(zone: string, at: Date = new Date()): string {
  try {
    return new Intl.DateTimeFormat('en-US', { timeZone: zone, timeZoneName: 'short' }).formatToParts(at).find(p => p.type === 'timeZoneName')?.value || zone
  } catch { return zone }
}

/** "farm time, EST" when the farm's day starts at a different moment from the viewer's; '' when
 *  the two zones are on the same clock right now, or the farm zone is not known yet. */
export function farmDayNote(farmZone: string | null | undefined, viewerZone: string, at: Date = new Date(), t = english): string {
  if (!farmZone || farmZone === viewerZone) return ''
  const farm = zoneOffsetMinutes(farmZone, at)
  if (farm === null || farm === zoneOffsetMinutes(viewerZone, at)) return ''
  return t('dashboard.farm', { zone: zoneShortName(farmZone, at) })
}

/** The IANA time zone this browser is set to. */
export function browserTimeZone(): string {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC' } catch { return 'UTC' }
}

/** Time zones offered in Settings: what the browser knows, plus any the caller needs listed. */
export function timeZoneChoices(...always: string[]): string[] {
  let known: string[] = []
  try { known = (Intl as any).supportedValuesOf?.('timeZone') ?? [] } catch { known = [] }
  return Array.from(new Set([...always.filter(Boolean), 'UTC', ...known])).sort()
}

/** The farm wall-clock minute for a datetime-local input. */
export function farmWallMinute(at: Date, zone: string): string {
  const minute = Math.floor(at.getTime() / 60000) * 60000
  const offset = zoneOffsetMinutes(zone, new Date(minute))
  return offset === null ? '' : new Date(minute + offset * 60000).toISOString().slice(0, 16)
}

/** UTC instants for a wall-clock minute, earliest first. A DST gap has no match. */
export function farmInstants(value: string, zone: string): string[] {
  const wall = Date.parse(value + 'Z')
  if (!Number.isFinite(wall)) return []
  const day = 86_400_000
  const offsets = [wall - day, wall + day].map(ms => zoneOffsetMinutes(zone, new Date(ms)))
  const matches: string[] = []
  for (const offset of new Set(offsets)) {
    if (offset == null) continue
    const instant = new Date(wall - offset * 60_000)
    if (zoneOffsetMinutes(zone, instant) === offset) matches.push(instant.toISOString())
  }
  return matches.sort()
}

/** Visits use the first occurrence of a repeated time. */
export function farmInstant(value: string, zone: string, t = english): string {
  if (!Number.isFinite(Date.parse(value + 'Z'))) throw new Error(t('customField.invalid'))
  const [first] = farmInstants(value, zone)
  if (first) return first
  throw new Error(t('customField.no_time', { zone }))
}

export function farmWindow(start: string, end: string, zone?: string, t = english) {
  if (!zone) throw new Error(t('jobAction.load_the_farm_time_zone'))
  const entry = { start: farmInstant(start, zone, t), end: farmInstant(end, zone, t) }
  if (entry.start >= entry.end) throw new Error(t('jobAction.end_time_must_be_after'))
  return entry
}

/** Instants where the farm's calendar date changes inside a UTC timeline range. */
export function farmDayBreaks(start: number, end: number, zone: string): number[] {
  const formatter = new Intl.DateTimeFormat('sv-SE', { timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit' })
  const date = formatter.format(start)
  const first = Date.parse(date + 'T00:00:00Z')
  const breaks: number[] = []
  for (let day = first + 86400000; day <= end + 86400000; day += 86400000) {
    const nextDate = new Date(day).toISOString().slice(0, 10)
    // Some zones advance the clock at midnight. Find the first real minute of that date.
    let low = Math.floor((day - 86400000) / 60000), high = Math.ceil((day + 86400000) / 60000)
    while (low < high) {
      const mid = Math.floor((low + high) / 2)
      if (formatter.format(mid * 60000) < nextDate) low = mid + 1
      else high = mid
    }
    const boundary = low * 60000
    if (boundary > start && boundary < end && boundary !== breaks[breaks.length - 1]) breaks.push(boundary)
  }
  return breaks
}
