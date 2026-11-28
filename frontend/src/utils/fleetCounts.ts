import { hmsFaults } from './hms'
import { displayState, isOnline, type ReportedState } from './shared'
import type { Printer } from '../types'

export { displayState, stateNeedsAttention } from './shared'

export function idleAfterFailure(printer: ReportedState) {
  return printer.gcode_state?.toUpperCase() === 'FAILED' && displayState(printer) === 'ready'
}

type PrinterStatus = ReportedState & { hms_errors?: unknown }

export function needsYou(printer: PrinterStatus) {
  const reported = displayState(printer)
  return reported === 'paused' || reported === 'needs_attention' || hmsFaults(printer.hms_errors).length > 0
}

export function badgeState(printer: PrinterStatus, online: boolean) {
  const reported = displayState(printer)
  if (!online || reported === 'offline') return 'offline'
  if (needsYou(printer)) return 'needs you'
  return reported
}

export function state(printer: Printer) {
  return badgeState(printer, isOnline(printer))
}

/**
 * One definition of the fleet counts, used by the Foundry header and the sidebar summary.
 * A printer that needs you (paused, errored, runout, HMS fault) is never counted as printing.
 * Deactivated printers are left out here, so every caller counts the same fleet.
 */
export function fleetCounts(all: Printer[]) {
  const printers = all.filter(printer => printer.is_active !== false)
  let printing = 0, ready = 0, attention = 0, offline = 0
  for (const printer of printers) {
    const status = state(printer)
    if (status === 'printing') printing++
    else if (status === 'ready') ready++
    else if (status === 'needs you') attention++
    else if (status === 'offline') {
      offline++
      // A disconnected printer can still have an outstanding fault or pause.
      if (needsYou(printer)) attention++
    }
  }
  return { printing, ready, attention, offline, total: printers.length }
}
