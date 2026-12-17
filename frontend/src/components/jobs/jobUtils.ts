import { english, type Translate } from '../../i18n/translate'
import type { JobStatus } from '../../types'

interface StatusOption {
  value: JobStatus | '' | 'history' | 'all'
  label: string
}

interface PriorityOption {
  value: number
  label: string
}

export const statusOptions: StatusOption[] = [
  { value: '', label: 'Active' },
  { value: 'history', label: 'History' },
  { value: 'all', label: 'All Status' },
  { value: 'pending', label: 'Pending' },
  { value: 'scheduled', label: 'Scheduled' },
  { value: 'printing', label: 'Printing' },
  { value: 'paused', label: 'Paused' },
  { value: 'completed', label: 'Completed' },
  { value: 'failed', label: 'Failed' },
  { value: 'cancelled', label: 'Cancelled' },
]

export const localizedPriorities = (t = english): PriorityOption[] => [
  { value: 1, label: t('jobAction.1_highest') },
  { value: 2, label: t('jobAction.2_high') },
  { value: 3, label: t('jobAction.3_normal') },
  { value: 4, label: t('jobAction.4_low') },
  { value: 5, label: t('jobAction.5_lowest') },
]

export const priorityOptions = localizedPriorities()

export function jobStatusLabel(status: string, t = english) {
  if (t.locale === 'en') return status
  const labels: Record<string, string> = {
    submitted: t('jobs.submitted'), rejected: t('jobs.rejected'), approved: t('jobs.approved'),
    pending: t('jobs.pending'), scheduled: t('jobs.scheduled'), printing: t('printers.printing'),
    paused: t('printers.paused'), completed: t('jobs.completed'), failed: t('jobs.failed'),
    cancelled: t('jobs.cancelled'), queued: t('badge.queued'), running: t('printers.printing'),
  }
  return Object.prototype.hasOwnProperty.call(labels, status) ? labels[status] : status
}

export function bulkActionLabel(value: string, t: Translate) {
  switch (value) {
    case 'cancel': return t('jobAction.bulk_cancel')
    case 'set_priority': return t('jobAction.bulk_set_priority')
    case 'delete': return t('jobAction.bulk_delete')
    case 'hold': return t('jobAction.bulk_hold')
    case 'unhold': return t('jobAction.bulk_unhold')
    case 'reschedule': return t('jobAction.bulk_reschedule')
    default: return value
  }
}

export function recipeStateLabel(value: string, t: Translate) {
  switch (value) {
    case 'Recipe ambiguous': return t('summary.ambiguous')
    case 'No qualified recipe': return t('summary.no_recipe')
    default: return value
  }
}

export function maintenanceStateLabel(value: string, t: Translate) {
  switch (value) {
    case 'warn': return t('summary.warn')
    case 'hold': return t('summary.hold')
    default: return value
  }
}

export function healthLabel(value: string, t: Translate) {
  switch (value) {
    case 'history incomplete': return t('summary.incomplete')
    case 'attention required': return t('summary.attention')
    case 'none': return t('summary.none')
    default: return value
  }
}

export function timelineEventLabel(value: string, t: Translate) {
  switch (value) {
    case 'dispatch_uploading': return t('jobEvent.dispatch_uploading')
    case 'dispatch_starting': return t('jobEvent.dispatch_starting')
    case 'dispatch_dispatched': return t('jobEvent.dispatch_dispatched')
    case 'dispatch_failed': return t('jobEvent.dispatch_failed')
    case 'gate_refused': return t('jobEvent.gate_refused')
    case 'started': return t('jobEvent.started')
    case 'paused': return t('jobEvent.paused')
    case 'resumed': return t('jobEvent.resumed')
    case 'runout': return t('jobEvent.runout')
    case 'hms': return t('jobEvent.hms')
    case 'completed': return t('jobEvent.completed')
    case 'failed': return t('jobEvent.failed')
    case 'cancelled': return t('jobEvent.cancelled')
    case 'inspection_recorded': return t('jobEvent.inspection_recorded')
    case 'summary_sent': return t('jobEvent.summary_sent')
    case 'bed_clear_confirmed': return t('jobEvent.bed_clear_confirmed')
    default: return value
  }
}

export const failureReasons = (t = english) => [
  { value: 'spaghetti', label: t('failureReason.spaghetti_detached') },
  { value: 'adhesion', label: t('failureReason.bed_adhesion_failure') },
  { value: 'clog', label: t('failureReason.nozzle_clog') },
  { value: 'layer_shift', label: t('failureReason.layer_shift') },
  { value: 'stringing', label: t('failureReason.excessive_stringing') },
  { value: 'warping', label: t('failureReason.warping_curling') },
  { value: 'filament_runout', label: t('failureReason.filament_runout') },
  { value: 'filament_tangle', label: t('failureReason.filament_tangle') },
  { value: 'power_loss', label: t('failureReason.power_loss') },
  { value: 'firmware_error', label: t('failureReason.firmware_hms_error') },
  { value: 'user_cancelled', label: t('failureReason.user_cancelled') },
  { value: 'other', label: t('failure.misc') },
]

export function failureLabel(reason: string, t = english) {
  return t.locale === 'en' ? reason : failureReasons(t).find(option => option.value === reason)?.label ?? reason
}

export const statusOrder: Record<string, number> = { printing: 0, paused: 1, scheduled: 2, pending: 3, failed: 4, cancelled: 5, completed: 6 }

// The queue: everything still waiting for, or on, a printer.
export const ACTIVE_STATUSES = ['submitted', 'rejected', 'pending', 'scheduled', 'printing', 'paused'] as const
export const HISTORY_STATUSES = ['completed', 'failed', 'cancelled'] as const

/** Statuses to request for a status-filter value (null = every status). '' and unknown values mean Active. */
export function statusesFor(filter: string): string[] | null {
  if (filter === 'all') return null
  if (filter === 'history') return [...HISTORY_STATUSES]
  if (!filter || !statusOptions.some(option => option.value === filter)) return [...ACTIVE_STATUSES]
  return [filter]
}

/** Queue order for the active views; newest end first for anything that includes finished jobs. */
export function orderFor(filter: string): 'queue' | 'recent' {
  const statuses = statusesFor(filter)
  return statuses && statuses.every(status => (ACTIVE_STATUSES as readonly string[]).includes(status)) ? 'queue' : 'recent'
}

type QueueOrdered = { queue_position?: number | null; priority?: number | null; created_at?: string | null; id?: number }

// Mirrors GET /api/jobs, the scheduler and dispatch: priority (1 = highest)
// first, then the drag-and-drop queue_position within a priority (unplaced
// jobs after placed ones), then age, then id.
export function queueCompare(a: QueueOrdered, b: QueueOrdered): number {
  const pr = (a.priority ?? 99) - (b.priority ?? 99)
  if (pr) return pr
  const pa = a.queue_position ?? null, pb = b.queue_position ?? null
  if (pa !== pb) {
    if (pa === null) return 1
    if (pb === null) return -1
    return pa - pb
  }
  const ta = a.created_at ? Date.parse(a.created_at) : 0, tb = b.created_at ? Date.parse(b.created_at) : 0
  if (ta !== tb) return ta - tb
  return (a.id ?? 0) - (b.id ?? 0)
}
