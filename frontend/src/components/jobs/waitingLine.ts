import { format } from 'date-fns'
import { parseServerDate } from '../../utils/shared'

const WAITING_TEXT: Record<string, string> = {
  awaiting_approval: 'Waiting for approval',
  scheduled_later: 'Set to start after',
  on_hold: 'On hold until it is released',
  needs_filament_mapping: 'Needs a filament slot chosen for each colour',
  printer_offline: 'Printer is offline',
  printer_busy: 'Printer is busy',
  quiet_hours: 'Quiet hours',
  staggered_start: 'Waiting for a staggered start',
  no_printer_can_run_it: 'No printer can run this job',
  dispatch_refused: 'The last dispatch was refused',
}

function waitingUntil(value: string, prefix = ' until '): string {
  const until = parseServerDate(value)
  if (Number.isNaN(until.getTime())) return ''
  return `${prefix}${format(until, until.toDateString() === new Date().toDateString() ? 'HH:mm' : 'MMM d HH:mm')}`
}

/** One plain line saying what the job is waiting for (server-computed waiting_reason). */
export function waitingLine(reason: { code: string; detail?: string | null; until?: string | null }): string {
  const detail = reason.detail?.trim()
  // The server words the missing material or tag and the refusal; the other codes are worded here.
  if (detail && (reason.code === 'no_printer_can_run_it' || reason.code === 'dispatch_refused' || reason.code === 'staggered_start' || !WAITING_TEXT[reason.code])) {
    return detail.charAt(0).toUpperCase() + detail.slice(1)
  }
  const text = WAITING_TEXT[reason.code] ?? reason.code.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase())
  if (reason.until && reason.code === 'scheduled_later') return text + waitingUntil(reason.until, ' ')
  return reason.until && (reason.code === 'printer_busy' || reason.code === 'quiet_hours') ? text + waitingUntil(reason.until) : text
}
