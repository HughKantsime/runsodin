import { english, type Translate } from '../i18n/translate'
import bambuModels from './bambuModels.json'
import type { Printer, FilamentSlot, FilamentType } from '../types'

export const ONLINE_THRESHOLD_MS = 90_000

export type ReportedState = {
  gcode_state?: string | null
  api_type?: string | null
  state_needs_attention?: boolean
  display_state?: Printer['display_state']
}

// Fallback for older servers. Both implementations run the same firmware cases.
export const DISPLAY_STATES: Readonly<Record<string, NonNullable<Printer['display_state']>>> = {
  OFFLINE: 'offline', ATTENTION: 'needs_attention',
  ERROR: 'needs_attention', FAILED: 'needs_attention', RUNOUT: 'needs_attention',
  PAUSE: 'paused', PAUSED: 'paused', ONPAUSE: 'paused',
  RUNNING: 'printing', PRINTING: 'printing', PREPARE: 'printing', HEATING: 'printing', HOMING: 'printing', LEVELING: 'printing',
  BUSY: 'busy', STOPPING: 'busy',
  IDLE: 'ready', READY: 'ready', STANDBY: 'ready', FINISH: 'ready', FINISHED: 'ready',
  COMPLETE: 'ready', CANCELLED: 'ready', STOPPED: 'ready',
}

export function stateNeedsAttention(printer: ReportedState) {
  if (typeof printer.state_needs_attention === 'boolean') return printer.state_needs_attention
  const word = printer.gcode_state?.toUpperCase() || ''
  return word !== 'ATTENTION' && DISPLAY_STATES[word] === 'needs_attention'
}

export function displayState(printer: ReportedState): NonNullable<Printer['display_state']> {
  if (printer.display_state != null) return printer.display_state
  const word = (printer.gcode_state || '').trim().toUpperCase()
  const mapped = DISPLAY_STATES[word] ?? 'unknown'
  if (mapped === 'offline') return 'offline'
  if (stateNeedsAttention(printer) || word === 'ATTENTION') return 'needs_attention'
  if (word === 'FAILED') return 'ready'
  if (mapped === 'needs_attention') return 'unknown'
  if (printer.api_type === 'elegoo' && (word === 'HEATING' || word === 'HOMING' || word === 'LEVELING')) return 'busy'
  return mapped
}

type PrintReport = ReportedState | string | null | undefined

/** String-only callers can classify the firmware word. Printer callers also have server facts. */
export function printActivity(report: PrintReport): 'printing' | 'paused' | null {
  const state = displayState(typeof report === 'string' ? { gcode_state: report } : report ?? {})
  return state === 'printing' || state === 'paused' ? state : null
}

export function isActivePrintState(report: PrintReport): boolean {
  return printActivity(report) !== null
}

export function isPrintingState(report: PrintReport): boolean {
  return printActivity(report) === 'printing'
}

export function isPausedState(report: PrintReport): boolean {
  return printActivity(report) === 'paused'
}

// ---- Fan speed units ----
// Stored fan_speed is protocol-native: Bambu cooling_fan_speed is a 0-15
// gear, Moonraker is already converted to 0-100 %, Elegoo SDCP ModelFan is
// 0-100 %, PrusaLink fan_print is RPM.
export interface FanDisplay { value: number; unit: '%' | 'RPM'; text: string }

export function fanSpeedDisplay(apiType: string | null | undefined, raw: number | null | undefined): FanDisplay | null {
  if (raw == null || typeof raw !== 'number' || !Number.isFinite(raw) || raw < 0) return null
  const type = (apiType || '').toLowerCase()
  if (type === 'prusalink') {
    const rpm = Math.round(raw)
    return { value: rpm, unit: 'RPM', text: `${rpm} RPM` }
  }
  const percent = type === 'bambu'
    ? Math.round(Math.min(raw, 15) / 15 * 100)
    : Math.round(Math.min(raw, 100))
  return { value: percent, unit: '%', text: `${percent}%` }
}

const MATERIAL_NAMES = {
  empty: 'Empty', Unknown: 'Unknown', PLA: 'PLA', PETG: 'PETG', PCTG: 'PCTG', ABS: 'ABS', ASA: 'ASA', TPU: 'TPU', PA: 'PA', PC: 'PC', PVA: 'PVA',
  NYLON_CF: 'NYLON-CF', NYLON_GF: 'NYLON-GF', PC_ABS: 'PC-ABS', PC_CF: 'PC-CF', HIPS: 'HIPS', PPS: 'PPS', PPS_CF: 'PPS-CF', PPA_CF: 'PPA-CF', TPU_AMS: 'TPU for AMS',
  PLA_SUPPORT: 'PLA Support', PETG_SUPPORT: 'PETG Support', PA_SUPPORT: 'PA Support', SUPPORT: 'Support',
  PLA_CF: 'PLA-CF', PETG_CF: 'PETG-CF', PA_CF: 'PA-CF', PA_GF: 'PA-GF', PET_CF: 'PET-CF', ABS_GF: 'ABS-GF', ASA_CF: 'ASA-CF',
  PLA_AERO: 'PLA Aero', ASA_AERO: 'ASA Aero', PLA_SILK: 'PLA Silk', PLA_MATTE: 'PLA Matte', TPU_95A: 'TPU 95A', OTHER: 'Other',
} satisfies Record<FilamentType, string> & Record<string, string>
const FILAMENT_BRANDS = ['Bambu Lab', 'Bambu', 'Polymaker', 'Hatchbox', 'eSun', 'eSUN', 'Prusament', 'Overture', 'Elegoo', 'Sunlu', 'SUNLU', 'Anycubic', 'Creality', 'Generic']

/** A material code as people write it: "PLA_SUPPORT" is "PLA Support", "PETG_CF" is "PETG-CF". */
export function materialLabel(type: string | null | undefined, compact = false): string {
  const code = (type || '').trim()
  if (!code || code.toLowerCase() === 'empty') return 'Empty'
  const key = code.toUpperCase().replace(/-/g, '_')
  if (compact && key === 'TPU_AMS') return 'TPU-AMS'
  const known = (MATERIAL_NAMES as Record<string, string>)[key]
  if (known) return known
  return code.replace(/_(CF|GF)$/i, (_, fibre) => `-${fibre.toUpperCase()}`).replace(/_/g, ' ')
}

/** The colour or product name on a slot, without the "preset:" prefix, the brand, or a bare hex code. */
export function slotColorName(slot: string | FilamentSlot | null): string {
  let name = ((typeof slot === 'string' ? slot : slot?.color) || '').trim().replace(/^preset:\s*/i, '')
  if (!name || /^#?[0-9a-fA-F]{6,8}$/.test(name)) return ''
  for (const brand of FILAMENT_BRANDS) {
    if (name.toLowerCase().startsWith(brand.toLowerCase() + ' ')) { name = name.slice(brand.length + 1).trim(); break }
  }
  return name
}

/** What a small slot tile shows: the material ("PLA", "PLA Support"). The ring beside it shows the
 *  colour, so the colour name goes in the tooltip (slotFullName), not squeezed into the tile.
 *  With no material recorded, the colour name stands in. Never cut in code: the tile truncates. */
export function getShortName(slot: string | FilamentSlot | null, emptyLabel = 'Empty'): string {
  if (typeof slot === 'string') return slotColorName(slot) || emptyLabel
  const material = (slot?.filament_type || (slot as { material_type?: string } | null)?.material_type || '').trim()
  if (material && material.toLowerCase() !== 'empty') return materialLabel(material)
  return slotColorName(slot) || emptyLabel
}

/** Material and colour name together, for tooltips and wide rows: "PLA · Galaxy Black". */
export function slotFullName(slot: string | FilamentSlot | null, emptyLabel = 'Empty'): string {
  if (slot && typeof slot !== 'string' && slot.catalogue_name) return slot.catalogue_name
  const short = getShortName(slot, emptyLabel)
  const name = slotColorName(slot)
  if (!name || name.toLowerCase() === short.toLowerCase()) return short
  // "Support for PLA" beside "PLA Support" says the same thing twice
  const words = (text: string) => text.toLowerCase().replace(/[^a-z0-9 ]/g, ' ').split(/\s+/).filter(w => w && w !== 'for').sort().join(' ')
  return words(name) === words(short) ? short : `${short} \u00B7 ${name}`
}

/** Only local printer slots report an explicit null binding without a Ledger mapping. */
export function unassignedTray(slot: { material_type?: string | null; filament_type?: string; type?: string;
  assigned_spool_id?: number | null; externally_fed?: boolean; mapping_status?: string | null; device_status?: string | null }) {
  const material = slot.material_type || slot.filament_type || slot.type
  return slot.assigned_spool_id === null && !slot.externally_fed && !slot.mapping_status &&
    slot.device_status !== 'runout' && slot.device_status !== 'empty' && slot.filament_type !== 'empty' &&
    !!material && material.toLowerCase() !== 'empty'
}

/** Shared Classic card/detail appearance: absence of a colour name is not an empty tray. */
export function classicSlotAppearance(slot: Partial<FilamentSlot> & { type?: string }, t?: Translate) {
  const material = slot.material_type || slot.type || (slot.filament_type !== 'empty' && slot.filament_type)
  const hex = (slot.color_hex || (/^#?[0-9a-f]{6,8}$/i.test(slot.color || '') ? slot.color : '') || '').replace(/^#/, '')
  const named = slot.color && slot.color !== material && !/^preset:|^#?[0-9a-f]{6,8}$/i.test(slot.color) ? slot.color : null
  const empty = !slot.catalogue_name && !material && !slot.color && !slot.color_hex
  return {
    color: /^[0-9a-f]{6,8}$/i.test(hex) ? `#${hex}` : '#888',
    empty,
    name: slot.catalogue_name || named || (material ? materialLabel(material) : null) || (empty ? t?.('slot.empty') ?? 'Empty' : t?.('slot.material') ?? 'Material unknown'),
  }
}

export function durationLabel(totalMinutes: number, t: Translate): string {
  const hours = Math.floor(totalMinutes / 60)
  const minutes = totalMinutes % 60
  return hours > 0 ? t('detail.hours', { hours, minutes }) : t('detail.minutes', { minutes })
}

/** Format a duration given in minutes to "Xh Ym" display. */
export function formatDuration(minutes: number | null | undefined): string {
  if (!minutes || minutes <= 0) return '0m'
  const h = Math.floor(minutes / 60)
  const m = Math.round(minutes % 60)
  if (h === 0) return `${m}m`
  if (m === 0) return `${h}h`
  return `${h}h ${m}m`
}

/** Format a duration given in seconds to "Xh Ym" or "Xm Ys" display. */
export function formatDurationSecs(seconds: number | null | undefined): string {
  if (!seconds) return '--'
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  return h > 0 ? `${h}h ${m}m` : `${m}m`
}

/** Parse a timestamp sent by the server.
 *  The API sends UTC without a zone ("2026-11-13T03:18:20"); `new Date()` would read that as
 *  LOCAL time and show it hours off. A value that already carries a zone is used as it is, and a
 *  date with no time ("2026-11-13") is a calendar day, not an instant: it stays that local day. */
export function parseServerDate(value: string | number | Date | null | undefined): Date {
  if (value instanceof Date) return value
  if (typeof value === 'number') return new Date(value)
  if (!value) return new Date(NaN)
  const text = String(value).trim()
  const day = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text)
  if (day) return new Date(Number(day[1]), Number(day[2]) - 1, Number(day[3]))
  if (/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(text) && !/(?:Z|[+-]\d{2}:?\d{2})$/i.test(text)) {
    return new Date(text.replace(' ', 'T') + 'Z')
  }
  return new Date(text)
}

/** Read a calendar day sent by the server (a job's due date, for example).
 *  A day the user picked is stored as midnight UTC ("2026-11-20T00:00:00", sometimes with a "Z")
 *  or as a bare date. It is a day, not a moment: read as an instant it lands on Nov 19 for
 *  everyone west of UTC. Only the written year-month-day is used, and the result is that same
 *  day at local midnight, so it shows and compares as Nov 20 in every time zone.
 *  Never use this for real instants (created_at, started_at, last_seen): use parseServerDate. */
export function parseServerDay(value: string | null | undefined): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})(?:$|[T ])/.exec(String(value ?? '').trim())
  if (!match) return null
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])]
  const date = new Date(year, month - 1, day)
  // new Date() rolls an impossible day over (Feb 31 becomes Mar 3): refuse it instead.
  if (date.getFullYear() !== year || date.getMonth() !== month - 1 || date.getDate() !== day) return null
  return date
}

/** Show a server calendar day as the same day everywhere (e.g. "Nov 20, 2026"). */
export function formatServerDay(
  value: string | null | undefined,
  options: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', year: 'numeric' },
  locales: string | string[] = [],
): string {
  const date = parseServerDay(value)
  return date ? date.toLocaleDateString(locales, options) : '--'
}

/** Whole calendar days from the viewer's today to a server calendar day:
 *  0 is today, 1 tomorrow, -1 yesterday (overdue). Null when the value is not a day. */
export function serverDayOffset(value: string | null | undefined, now: Date = new Date()): number | null {
  const date = parseServerDay(value)
  if (!date) return null
  // Compare the two calendar days on a UTC scale so a daylight-saving change cannot make a day 23 or 25 hours.
  const day = Date.UTC(date.getFullYear(), date.getMonth(), date.getDate())
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())
  return Math.round((day - today) / 86_400_000)
}

/** Format an ISO date string to locale-friendly display (e.g. "Jan 5, 2026, 03:45 PM"). */
export function formatDate(d: string | null | undefined, locale?: string, timeZone?: string): string {
  if (!d) return '--'
  return parseServerDate(d).toLocaleString(locale, { timeZone, month: 'short', day: 'numeric', year: 'numeric', hour: '2-digit', minute: '2-digit' })
}

/** Format an ISO datetime string to time-only display (e.g. "3:45 PM"). */
export function formatTime(isoString: string | null | undefined, locale = 'en-US'): string {
  if (!isoString) return '\u2014'
  const d = parseServerDate(isoString)
  return d.toLocaleTimeString(locale, { hour: 'numeric', minute: '2-digit' })
}

/** Format decimal hours to "Xh Ym" display. */
export function formatHours(hours: number | null | undefined, t?: Translate): string {
  if (!hours) return '\u2014'
  const mins = Math.round(hours * 60)
  if (t && t.locale !== 'en') return durationLabel(mins, t)
  if (mins < 60) return `${mins}m`
  const hrs = Math.floor(mins / 60)
  const m = mins % 60
  return m > 0 ? `${hrs}h ${m}m` : `${hrs}h`
}

/** Format a file size given in megabytes to human-readable display. */
export function formatSize(mb: number | null | undefined): string {
  if (!mb) return '-'
  if (mb < 1) return `${Math.round(mb * 1024)} KB`
  return `${mb.toFixed(1)} MB`
}

/** Format seconds to MM:SS display (zero-padded). */
export function formatMMSS(sec: number): string {
  const m = Math.floor(sec / 60)
  const s = Math.floor(sec % 60)
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

export function offlineLabel(issue: Printer['connection_issue'], t: Translate): string {
  if (issue === 'auth') return t('printers.offline_auth')
  if (issue === 'no_free_slot') return t('printers.offline_no_free_slot')
  return t('printers.offline')
}

/** Check whether a printer is online based on its last_seen timestamp. */
export function isOnline(printer: ReportedState & { last_seen?: string | null }): boolean {
  if ((printer.display_state ?? printer.gcode_state?.trim().toLowerCase()) === 'offline') return false
  if (!printer.last_seen) return false
  // Server timestamps without a zone are UTC; preserve explicit zones.
  const timestamp = printer.last_seen.trim()
  const qualified = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(timestamp)
  const lastSeen = new Date(qualified ? timestamp : `${timestamp}Z`).getTime()
  const age = Date.now() - lastSeen
  return Number.isFinite(lastSeen) && age >= 0 && age < ONLINE_THRESHOLD_MS
}

export function nozzleLabel(side: FilamentSlot['nozzle'], t?: Translate): string {
  if (t) return side === 'right' ? t('floor.right_nozzle') : side === 'left' ? t('floor.left_nozzle') : ''
  return side === 'right' ? 'Right nozzle' : side === 'left' ? 'Left nozzle' : ''
}

// ---- AMS slot grouping ----
// Backend slot numbers: 1-16 are four-tray AMS units 0-3 (unit = (n-1)/4),
// 17-24 are single-tray AMS HT units 128-135.
export const AMS_HT_FIRST_SLOT = 17
/** Last slot number the backend assigns: AMS HT units 128-135 -> slots 17-24. */
export const AMS_LAST_SLOT = 24

export function spoolSlotNumbers(printer: { slot_count?: number; api_type?: string | null; filament_slots?: { slot_number: number }[] }, fallback = 0) {
  const configured = Array.from({ length: printer.slot_count || fallback }, (_, i) => i + 1)
  const ht = printer.api_type === 'bambu' ? (printer.filament_slots || []).map(s => s.slot_number)
    .filter(n => n >= AMS_HT_FIRST_SLOT && n <= AMS_LAST_SLOT && !configured.includes(n)) : []
  return [...configured, ...ht.sort((a, b) => a - b)]
}

export interface AmsSlotGroup { key: string; label: string }

/** Unit group of a Bambu AMS slot, or null for a slot number outside AMS numbering. */
export function amsSlotGroup(slotNumber: number, t?: Translate): AmsSlotGroup | null {
  if (!Number.isInteger(slotNumber) || slotNumber <= 0 || slotNumber > AMS_LAST_SLOT) return null
  if (slotNumber >= AMS_HT_FIRST_SLOT) {
    const index = slotNumber - AMS_HT_FIRST_SLOT + 1
    return { key: `ht-${index}`, label: `AMS HT ${index}` }
  }
  const unit = Math.floor((slotNumber - 1) / 4)
  return { key: `ams-${unit}`, label: t ? t('tags.unit', { unit }) : `AMS Unit ${unit}` }
}

// ---- Nozzle capability ----
// Mirrors backend printer_models.BAMBU_NOZZLE_COUNTS (Bambu Studio profiles'
// nozzle_diameter length): H2D, H2D Pro and H2C have two nozzles.
export const DUAL_NOZZLE_MODELS = new Set(['H2D', 'H2D PRO', 'H2C', 'O1D', 'O1E', 'O1C2'])

export function isDualNozzle(machineType: string | null | undefined): boolean {
  const normalized = (machineType || '').trim().toUpperCase().replace(/^BAMBU LAB /, '')
  return DUAL_NOZZLE_MODELS.has(normalized)
}

// Friendly names for dual-nozzle model codes (backend printer_models table).
export const DUAL_NOZZLE_NAMES: Record<string, string> = {
  'H2D': 'H2D', 'O1D': 'H2D', 'H2D PRO': 'H2D Pro', 'O1E': 'H2D Pro', 'H2C': 'H2C', 'O1C2': 'H2C',
}

/** Display name of a dual-nozzle model ("O1E" -> "H2D Pro"); input unchanged otherwise. */
export function dualNozzleModelName(machineType: string | null | undefined): string {
  const raw = (machineType || '').trim()
  return DUAL_NOZZLE_NAMES[raw.toUpperCase().replace(/^BAMBU LAB /, '')] || raw
}

export const SLOT_NOT_REPORTED = 'Not reported by the printer'

export function bambuSlotCounts(model?: string | null, machine_type?: string | null) {
  const printer = { model, machine_type }
  const rack = isP3C(printer) ? 'P3C' : isH3C(printer) ? 'H3C' : null
  return bambuModels.find(row => rack ? row.model === rack : !row.rack)!.slotCounts
}

type BambuIdentity = { serial?: string | null; api_type?: string | null; model?: string | null; machine_type?: string | null }

export function isP3CSerial(serial?: string | null): boolean {
  return !!serial?.trim().startsWith('331')
}

export function isP3C(printer: BambuIdentity): boolean {
  return (!printer.api_type || printer.api_type === 'bambu') && (isP3CSerial(printer.serial) || [printer.model, printer.machine_type].some(
    value => isP3CSerial(value) || /^(?:(?:Bambu Lab )?P3C|N11(?:-V2)?)$/i.test(value?.trim() || '')
  ))
}

/** A missing or unknown probe result cannot contradict an operator's selection. */
export function detectedBambuModel(serial: string, reported?: string | null) {
  if (isP3C({ serial, model: reported })) return 'P3C'
  const name = reported?.trim().toUpperCase().replace(/^BAMBU LAB /, '')
  return bambuModels.find(row => row.code === name || row.model.toUpperCase() === name || row.label.toUpperCase() === name)?.model
}

export function isRackPrinter(printer: BambuIdentity): boolean {
  return isP3C(printer) || isH3C(printer)
}

export function isH3C(printer: BambuIdentity): boolean {
  return !isP3C(printer) && (!printer.api_type || printer.api_type === 'bambu') && [printer.model, printer.machine_type].some(
    value => /^(?:(?:Bambu Lab )?H3C|N10)$/i.test(value?.trim() || '')
  )
}

/** Four zero-indexed wire trays per ACE; ODIN slot numbers remain one based. */
export function filamentSlotGroup(apiType: string | null | undefined, slotNumber: number): AmsSlotGroup | null {
  if (apiType === 'bambu') return amsSlotGroup(slotNumber)
  if (apiType === 'anycubic_lan' && Number.isInteger(slotNumber) && slotNumber > 0) {
    const unit = Math.floor((slotNumber - 1) / 4)
    return { key: `ace-${unit}`, label: `ACE ${unit + 1}` }
  }
  return null
}

/** What to check when a connection test fails, by printer type. */
export function connectionFailureHelp(apiType: string, t: Translate = english): string {
  if (apiType === 'bambu') return t('setupPrinter.check_that_odin_and_the_printer')
  if (apiType === 'moonraker') return t('setupPrinter.check_the_address_add_the_port')
  if (apiType === 'prusalink') return t('setupPrinter.check_the_address_and_the_prusalink')
  if (apiType === 'elegoo') return t('setupPrinter.check_the_address_and_that_the')
  return t('setupPrinter.check_the_address_and_that_the')
}

/** Machine-readable reasons from POST /printers/test-connection (`reason` on a failed test). */
export const CONNECTION_FAILURE_REASONS = ['unreachable', 'auth', 'not_this_type', 'blocked_address', 'control_disabled', 'no_free_slot', 'unknown'] as const
export type ConnectionFailureReason = typeof CONNECTION_FAILURE_REASONS[number]

function connectionAuthFix(apiType: string, t: Translate, place: 'form' | 'detail'): string {
  if (apiType === 'elegoo_cc2') return t('setupPrinter.check_the_access_code_on_the')
  if (apiType === 'bambu') return t('setupPrinter.re_enter_the_access_code_exactly')
  if (apiType === 'moonraker') return t('setupPrinter.allow_this_odin_server_in_moonraker')
  if (apiType === 'prusalink') return t('setupPrinter.re_enter_the_prusalink_api_key')
  if (apiType === 'octoprint') return place === 'detail'
    ? t('setupPrinter.create_a_new_application_key_detail')
    : t('setupPrinter.create_a_new_application_key_in')
  return t('setupPrinter.check_the_credentials_and_test_again')
}

/**
 * One plain sentence and one thing to do for a failed connection test.
 * Built only from the reason and printer type: never from the address, serial or credential.
 * "unknown" (or a server that sends no reason) keeps the server's sentence and the per-type checklist.
 * Raise3D always sends the same fixed retry message for "unknown", so we translate that text directly.
 */
export function connectionFailureMessage(reason: unknown, apiType: string, serverError?: string | null, t: Translate = english, place: 'form' | 'detail' = 'form'): string {
  if (apiType === 'raise3d') {
    if (reason === 'auth') return t('setupPrinter.raise3d_rejected')
    if (reason === 'not_this_type') return t('setupPrinter.raise3d_wrong_type')
    if (reason === 'unknown') return t('setupPrinter.raise3d_retry')
  }
  if (apiType === 'elegoo_cc2' && (reason === 'unknown' || reason === 'unreachable') && serverError) return serverError
  switch (reason) {
    case 'no_free_slot':
      return t('setupPrinter.the_printer_has_no_free_connection')
    case 'unreachable':
      return apiType === 'moonraker'
        ? t('setupPrinter.unreachable_moonraker')
        : t('setupPrinter.unreachable_printer')
    case 'auth':
      return t('setupPrinter.the_printer_answered_but_did_not', { value: connectionAuthFix(apiType, t, place) })
    case 'not_this_type':
      return t('setupPrinter.something_answered_at_that_address_but')
    case 'blocked_address':
      return t('setupPrinter.odin_does_not_connect_to_that')
    case 'control_disabled':
      return t('setupPrinter.the_printer_answered_but_it_is')
    default:
      return `${serverError || t('setupPrinter.the_connection_test_failed_and_odin')} ${connectionFailureHelp(apiType, t)}`
  }
}

/** Grams for display: one decimal under 10 g (a 0.3 g print is not "0g"), whole grams above. */
export function formatGrams(grams: number | null | undefined): string {
  if (grams == null || !Number.isFinite(grams)) return '\u2014'
  return grams < 10 ? `${Math.round(grams * 10) / 10}g` : `${Math.round(grams)}g`
}
