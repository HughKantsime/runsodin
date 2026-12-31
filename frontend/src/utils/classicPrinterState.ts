import type { Translate } from '../i18n/translate'
import { hmsFaults } from './hms'
import { displayState, isOnline, type ReportedState } from './shared'

type Report = ReportedState & { last_seen?: string | null; hms_errors?: unknown }

export function classicPrinterState(printer: Report, fallback: 'idle' | 'online' | 'active' = 'idle') {
  const state = displayState(printer)
  if (!isOnline(printer) || state === 'offline') return 'offline'
  if (state === 'needs_attention') return 'error'
  // A fault can explain a pause without replacing the printer's state.
  if (state === 'paused') return 'paused'
  if (hmsFaults(printer.hms_errors).length) return 'error'
  return state === 'printing' ? 'printing' : fallback
}

export function printerStateLabel(state: ReturnType<typeof classicPrinterState>, t: Translate) {
  switch (state) {
    case 'offline': return t('printers.offline')
    case 'error': return t('common.error')
    case 'paused': return t('printers.paused')
    case 'printing': return t('printers.printing')
    case 'idle': return t('printers.idle')
    case 'online': return t('printers.online')
    case 'active': return t('badge.active')
  }
}

export const printerStateDot = {
  offline: 'bg-[var(--brand-text-muted)]',
  error: 'bg-red-500',
  paused: 'bg-[var(--status-warning)]',
  printing: 'bg-[var(--status-completed)]',
  idle: 'bg-yellow-500',
  online: 'bg-[var(--status-completed)]',
  active: 'bg-[var(--status-completed)]',
}

export const printerStateText = {
  offline: 'text-[var(--brand-text-muted)]',
  error: 'text-[var(--status-failed)]',
  paused: 'text-[var(--status-warning)]',
  printing: 'text-[var(--status-completed)]',
  idle: 'text-yellow-400',
  online: 'text-[var(--status-completed)]',
  active: 'text-[var(--status-completed)]',
}
