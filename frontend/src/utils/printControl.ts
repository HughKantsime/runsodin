import { english } from '../i18n/translate'
import { useEffect, useReducer } from 'react'
import type { Printer, PrintControlAction } from '../types/printer'

export type ControlReceipt = {
  success?: boolean
  outcome?: 'confirmed' | 'pending'
  message?: string
  unproven?: boolean
  pending_control?: Printer['pending_control']
}

/** Preserve the raw active states used to offer pause, resume, stop and speed commands. */
export function controlActivity(printer: { gcode_state?: string | null }) {
  const word = printer.gcode_state?.trim().toUpperCase()
  if (word === 'RUNNING' || word === 'PRINTING') return 'printing'
  if (word === 'PAUSE' || word === 'PAUSED') return 'paused'
  return null
}

function actionName(action: PrintControlAction, t = english) {
  return action === 'pause' ? t('emergency.pause') : action === 'resume' ? t('emergency.resume') : t('control.stop')
}
export function activeControl(printer?: Printer) {
  const record = printer?.pending_control
  return record && Date.parse(record.deadline_at) > Date.now() ? record : null
}

export function useControlDeadlines(printers: Printer[] = []) {
  const [, refresh] = useReducer((tick: number) => tick + 1, 0)
  const now = Date.now()
  let nextDeadline = Infinity
  for (const printer of printers) {
    if (!printer.pending_control) continue
    const deadline = Date.parse(printer.pending_control.deadline_at)
    if (deadline > now) nextDeadline = Math.min(nextDeadline, deadline)
  }
  useEffect(() => {
    if (!Number.isFinite(nextDeadline)) return
    const timer = setTimeout(refresh, Math.max(0, nextDeadline - Date.now()))
    return () => clearTimeout(timer)
  }, [nextDeadline])
}

export function pendingMessage(printer?: Printer, t = english) {
  const action = activeControl(printer)?.action
  return action && t('control.pending', { action: actionName(action, t) })
}
export function controlLabel(printer: Printer | undefined, action: PrintControlAction, t = english) {
  if (!printer?.unproven_controls?.includes(action)) return actionName(action, t)
  return action === 'pause' ? t('control.pause_unproven') : action === 'resume' ? t('control.resume_unproven') : t('control.stop_unproven')
}
export function unavailableMessage(action: PrintControlAction, t = english) {
  return t('control.unavailable', { action: actionName(action, t) })
}
