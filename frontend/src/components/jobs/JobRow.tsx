import { failureLabel, jobStatusLabel } from './jobUtils'
import { useTranslation } from '../../contexts/I18nContext'
import { waitingLine } from './waitingLine'
import StopPrintLink from './StopPrintLink'
import ManualRun from './ManualRun'
import { useState, type ComponentType, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import OutcomeCorrection from './OutcomeCorrection'
import JobCost from './JobCost'
import JobNameMatch from './JobNameMatch'
import JobNoStart from './JobNoStart'
import FilamentCheckPanel from './FilamentCheckPanel'
import CheckTarget from '../ui/CheckTarget'
import { displayName } from '../../utils/displayName'
import PageState from '../ui/PageState'
import { type LucideProps, CheckCircle, XCircle, Trash2, AlertTriangle, Calendar, Pencil, GripVertical, ShoppingCart, MessageSquare, RefreshCw, Send, Loader2, ChevronUp, ChevronDown } from 'lucide-react'
import { format } from 'date-fns'
import clsx from 'clsx'
import { resolveColor } from '../../utils/colorMap'
import { canAccessPage, canDo, getCurrentUser } from '../../permissions'
import { useLicense } from '../../LicenseContext'
import { formatHours, formatServerDay, parseServerDate, serverDayOffset } from '../../utils/shared'
import { formatExpectedFinish } from '../../utils/attendedHours'
import { Button, StatusBadge } from '../ui'

// Lucide forwards the title attribute to the SVG.
const DragGrip: ComponentType<LucideProps & { title: string }> = GripVertical

function scheduledTime(value: string, locale?: string) {
  const date = parseServerDate(value)
  return locale ? date.toLocaleString(locale, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : format(date, 'MMM d HH:mm')
}

// A due date is a calendar day, not a moment: count whole days from the viewer's own today.
const TERMINAL_STATUSES = ['completed', 'cancelled', 'failed']
function isOverdue(job: { due_date?: string | null; status?: string }) {
  const days = serverDayOffset(job.due_date)
  return days !== null && days < 0 && !TERMINAL_STATUSES.includes(job.status || '')
}

// Shared by the table row and the phone card. A button appears only where an existing action fixes the wait.
function JobWaitingReason({ job, onAction }: { job: any; onAction: (...args: any[]) => void }) {
  const { t, formatLocale } = useTranslation()
  const reason = job.waiting_reason
  if (!reason?.code || !['submitted', 'pending', 'scheduled'].includes(job.status)) return null
  const fix = reason.code === 'needs_filament_mapping' && canDo('jobs.edit')
    ? { label: t('jobs.choose_slots'), run: () => onAction('edit', job.id) }
    : (reason.code === 'printer_offline' || reason.code === 'printer_busy') && reason.printer_id != null
      ? { label: t('jobs.open_printer'), printer: true, run: () => onAction('openPrinter', reason.printer_id) }
      : null
  return (
    <div data-testid="job-waiting-reason" className="text-xs text-[var(--brand-text-secondary)]">
      <span role="status">{waitingLine(reason, t, formatLocale)}</span>
      {fix && <button type="button" data-job-action={fix.printer ? 'open-printer' : undefined} onClick={fix.run} className="ml-2 min-h-11 min-w-11 lg:min-h-6 underline text-[var(--brand-primary)]">{fix.label}</button>}
    </div>
  )
}

function DueDateBadge({ dueDate }: { dueDate: string | null }) {
  const { t, formatLocale } = useTranslation()
  const daysUntil = serverDayOffset(dueDate)
  if (daysUntil === null) return null

  let color = 'text-[var(--brand-text-secondary)]'
  if (daysUntil < 0) color = 'text-red-400'
  else if (daysUntil <= 1) color = 'text-orange-400'
  else if (daysUntil <= 3) color = 'text-yellow-400'

  const days = Math.abs(daysUntil)
  const label = daysUntil < 0
    ? t('jobs.overdue', { count: days, days })
    : daysUntil === 0 ? t('jobs.today')
    : daysUntil === 1 ? t('jobs.tomorrow')
    : t('jobs.days', { count: days, days })

  return (
    <span className={`inline-flex items-center gap-1 text-xs ${color}`} title={t('jobs.due', { date: formatServerDay(dueDate, undefined, formatLocale) })}>
      <Calendar size={10} />
      {label}
    </span>
  )
}

function JobOrder({ id, label }: { id: number | null; label: string }) {
  const { t } = useTranslation()
  const { hasFeature, loading } = useLicense()
  // The translated phrase already includes the order number prefix.
  const text = t('jobs.order', { id: label.replace(/^#/, '') })
  return (
    <div className="text-xs text-[var(--brand-primary)] flex items-center gap-1 [overflow-wrap:anywhere]">
      <ShoppingCart size={10} className="shrink-0" />
      {id != null && !loading && hasFeature('orders') && canAccessPage('orders')
        ? <Link className="underline" to={`/orders?order=${id}`}>{text}</Link>
        : text}
    </div>
  )
}

// Shared by the table row and the phone card so both render the same content and rules.
function JobItemDetails({ job, onAction, nameClassName = 'font-medium text-sm' }: { job: any; onAction: (...args: any[]) => void; nameClassName?: string }) {
  const { t, formatLocale } = useTranslation()
  const [beforeLink, afterLink] = t('jobs.unresolved').split('{link}')
  return (
    <>
      <div className={nameClassName}>{displayName(job, t('common.unnamed_print'))}</div>
      {job.name_match && <JobNameMatch match={job.name_match} />}
      <div className="text-xs font-mono text-[var(--brand-text-muted)]">{t('jobs.id', { id: job.id })}</div>
      {job.printer_has_dispatch_claim && getCurrentUser()?.role === 'admin' && (
        <p className="text-xs text-[var(--brand-text-secondary)]">{beforeLink}<a className="underline" href={`/printers/${job.printer_id}#dispatch-recovery`}>{t('jobs.recovery')}</a>{afterLink}</p>
      )}
      <JobNoStart key={job.id} job={job} />
      {job.experimental_dispatch_disabled_reason && canDo('jobs.start') && (
        <p className="text-xs text-[var(--brand-text-secondary)]">{job.experimental_dispatch_disabled_reason}</p>
      )}
      <JobWaitingReason job={job} onAction={onAction} />
      {(job.quantity == null || job.hold == null || job.is_locked == null) && (
        <div className="text-xs text-[var(--brand-text-muted)]">
          {[job.quantity == null && t('jobs.quantity'), job.hold == null && t('jobs.hold_unknown'), job.is_locked == null && t('jobs.lock_unknown')].filter(Boolean).join(' · ')}
        </div>
      )}
      {job.order_label != null && <JobOrder id={job.order_id} label={job.order_label} />}
      {job.rejected_reason && (
        <div className="text-xs text-red-400 flex items-center gap-1 truncate max-w-xs">
          <MessageSquare size={10} />
          {job.rejected_reason}
        </div>
      )}
      {job.notes && <div className="text-xs text-[var(--brand-text-muted)] truncate max-w-xs">{job.notes}</div>}
      {(() => {
        const finishLine = formatExpectedFinish(job, t, formatLocale)
        return finishLine ? (
          <div data-testid="job-finish-line" className={clsx('text-xs', job.finish_attended === false ? 'text-amber-400' : 'text-[var(--brand-text-secondary)]')}>
            {finishLine}
          </div>
        ) : null
      })()}
      <div className="flex flex-wrap items-center gap-2">
        {job.due_date && <DueDateBadge dueDate={job.due_date} />}
        {job.deadline_state === 'late' && (
          <span data-testid="job-deadline-badge" className="px-1.5 py-0.5 rounded text-xs font-medium bg-red-900/50 text-red-300">
            {t('jobs.late')}
          </span>
        )}
        {job.deadline_state === 'tight' && (
          <span data-testid="job-deadline-badge" className="px-1.5 py-0.5 rounded text-xs font-medium bg-amber-900/50 text-amber-300">
            {t('jobs.tight')}
          </span>
        )}
      </div>
      <JobCost jobId={job.id} status={job.status} compact />
      {job.fail_reason && (
        <div className="text-xs text-red-400 truncate max-w-xs">
          <AlertTriangle size={10} className="shrink-0" /> {t.locale === 'en' ? job.fail_reason.replace(/_/g, ' ') : failureLabel(job.fail_reason, t)}{job.fail_notes ? `: ${job.fail_notes}` : ''}
        </div>
      )}
    </>
  )
}

function PriorityBadge({ priority }: { priority: number }) {
  return (
    <span data-job-priority={priority} className={clsx(
      'px-2 py-0.5 rounded-md text-xs font-medium',
      priority <= 2 ? 'bg-red-900/50 text-red-400' :
      priority >= 4 ? 'bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)]' :
      'bg-amber-900/50 text-amber-400'
    )}>
      P{priority}
    </span>
  )
}

// The pre-dispatch filament check, offered on a scheduled job that has a printer (table row and phone card alike).
function FilamentToggle({ job, open, onToggle }: { job: any; open: boolean; onToggle: () => void }) {
  const { t } = useTranslation()
  if (job.status !== 'scheduled' || job.printer_id == null) return null
  return (
    <button type="button" aria-expanded={open} onClick={onToggle}
      className="block min-h-11 min-w-11 lg:min-h-6 text-xs underline text-[var(--brand-text-muted)]">
      {open ? t('jobs.hide_filament') : t('jobs.filament')}
    </button>
  )
}

function JobPrinterInfo({ job, pinnedPrinterName, filament }: { job: any; pinnedPrinterName?: string; filament?: ReactNode }) {
  const { t } = useTranslation()
  const pinIssues: Record<string, string> = {
    pinned_printer_inactive: t('jobs.pin_inactive'),
    pinned_printer_missing: t('jobs.pin_missing'),
    pinned_printer_deleted: t('jobs.pin_deleted'),
    pinned_printer_inaccessible: t('jobs.pin_org'),
    pinned_target_invalid: t('jobs.pin_invalid'),
  }
  return (
    <>
      {job.printer?.name || '—'}
      {filament}
      {job.pinned_printer_id != null && (
        <div className="text-xs text-[var(--brand-text-muted)]" title={t('jobs.only')}>
          {/* Same printer already named above: say only that it is pinned, not its name twice. */}
          {pinnedPrinterName && pinnedPrinterName === job.printer?.name ? t('jobs.pinned') : t('jobs.pinned_name', { name: pinnedPrinterName || t('jobs.printer_id', { id: job.pinned_printer_id }) })}
        </div>
      )}
      {job.pinned_printer_issue && (
        <div className="text-xs text-red-400" role="status">{pinIssues[job.pinned_printer_issue] ?? t('jobs.pin_unavailable')}</div>
      )}
    </>
  )
}

function RowAction(props: React.ComponentProps<typeof Button>) {
  return <Button variant="ghost" size="sm" title={props['aria-label']} {...props}>
    <span className="hidden lg:inline">{props['aria-label']}</span>
  </Button>
}

function JobActions({ job, onAction, isDispatching, dispatchFenced, correctionPrincipal, className = 'flex flex-wrap items-center gap-1' }: { job: any; onAction: (...args: any[]) => void; isDispatching?: boolean; dispatchFenced?: boolean; correctionPrincipal?: any; className?: string }) {
  const { t } = useTranslation()
  const canCancel = canDo('jobs.cancel') && ['pending', 'submitted', 'scheduled'].includes(job.status)
  const canDelete = canDo('jobs.delete') && ['pending', 'scheduled', 'failed'].includes(job.status)
  const manualSend = job.experimental_manual_dispatch === true
  const dispatchLabel = manualSend ? t('jobs.experimental') : t('jobs.dispatch')
  const disabledReason = job.experimental_dispatch_disabled_reason
  const dispatchTitle = manualSend ? disabledReason || t('jobs.protocol')
    : t('jobs.ftp', { printer: job.printer?.name || t('jobs.printer') })
  return (
    <div className={clsx(className, "max-lg:[&_button]:min-h-11 max-lg:[&_button]:min-w-11")}>
      {job.status === 'submitted' && canDo('jobs.approve') && (
        <>
          <RowAction icon={CheckCircle} onClick={() => onAction('approve', job.id)} className="text-green-400 hover:bg-green-900/50" aria-label={t('jobs.approve')} />
          <RowAction icon={XCircle} onClick={() => onAction('reject', job.id)} className="text-red-400 hover:bg-red-900/50" aria-label={t('jobs.reject')} />
        </>
      )}
      {job.status === 'rejected' && job.submitted_by != null && getCurrentUser()?.id === job.submitted_by && canDo('jobs.resubmit') && (
        <RowAction icon={RefreshCw} onClick={() => onAction('resubmit', job.id)} className="text-amber-400 hover:bg-amber-900/50" aria-label={t('jobs.resubmit')} />
      )}
      <ManualRun job={job} holdExplained={job.waiting_reason?.code === 'on_hold'} />
      {!job.hold && (job.status === 'scheduled' || (manualSend && job.status === 'pending')) && job.printer_id && !job.dispatch_unavailable && canDo('jobs.start') && (
        <Button
          variant="ghost"
          size="sm"
          icon={isDispatching ? Loader2 : Send}
          loading={isDispatching}
          onClick={() => !isDispatching && onAction('dispatch', job.id, displayName(job, t('common.unnamed_print')), job.printer?.name)}
          data-dispatching={isDispatching ? "true" : undefined}
          className="job-dispatch text-[var(--status-completed)] [.light_&]:text-[color-mix(in_srgb,var(--status-completed),black_45%)] hover:bg-[var(--brand-surface)]"
          title={dispatchFenced ? t('jobs.verify') : isDispatching ? t('jobs.sending') : dispatchTitle}
          aria-label={dispatchFenced ? t('jobs.verify_short') : isDispatching ? t('jobs.sending') : manualSend ? dispatchLabel : t('jobs.send')}
          disabled={isDispatching || dispatchFenced || !!disabledReason}
        >{dispatchLabel}</Button>
      )}
      {job.status === 'printing' && canDo('jobs.complete') && (
        <RowAction icon={AlertTriangle} onClick={() => onAction('markFailed', job.id, displayName(job, t('common.unnamed_print')))} className="text-red-400 hover:bg-red-900/50" aria-label={t('jobs.fail')} />
      )}
      {(canDo('jobs.edit') && ['pending', 'scheduled', 'submitted'].includes(job.status) ||
        job.status === 'rejected' && correctionPrincipal?.role === 'viewer' && Number.isInteger(correctionPrincipal.id) && correctionPrincipal.id > 0 && correctionPrincipal.id === job.submitted_by && Number.isInteger(correctionPrincipal.group_id) && correctionPrincipal.group_id > 0 && correctionPrincipal.group_id === job.charged_to_org_id) && (
        <RowAction icon={Pencil} onClick={() => onAction('edit', job.id)} className="text-[var(--brand-text-secondary)] hover:text-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/10" aria-label={t('jobs.edit')} />
      )}
      <StopPrintLink job={job} />
      {job.status === 'failed' && (
        <RowAction icon={AlertTriangle} onClick={() => onAction('failReason', job.id, displayName(job, t('common.unnamed_print')), job.fail_reason, job.fail_notes)} className="text-amber-400 hover:bg-amber-900/50" aria-label={job.fail_reason ? t('jobs.edit_reason') : t('jobs.add_reason')} />
      )}
      {canDo('jobs.create') && ['pending', 'scheduled', 'completed', 'failed'].includes(job.status) && (
        <RowAction icon={RefreshCw} onClick={() => onAction('repeat', job.id)} className="text-[var(--brand-text-secondary)] hover:text-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/10" aria-label={t('jobs.again')} />
      )}
      {(canCancel || canDelete) && (
        <div className="flex flex-wrap gap-1 border-l border-[var(--brand-card-border)] pl-2 ml-1">
          {canCancel && <RowAction icon={XCircle} onClick={() => onAction('cancel', job.id)} className="text-red-400 hover:bg-red-900/50" aria-label={t('jobs.cancel')} />}
          {canDelete && <RowAction icon={Trash2} onClick={() => onAction('delete', job.id)} className="text-[var(--brand-text-muted)] hover:text-red-400 hover:bg-red-900/50" aria-label={t('jobs.delete')} />}
        </div>
      )}
    </div>
  )
}

// Phone layout (< 640 px): one stacked card per job. Order: name (wraps by words),
// status, printer, priority/time, then the same row actions.
function JobCard({ job, onAction, isSelected, onToggleSelect, isDispatching, dispatchFenced, correctionPrincipal, pinnedPrinterName, highlight, onMove }: { job: any; onAction: (...args: any[]) => void; isSelected: boolean; onToggleSelect: (id: number) => void; isDispatching?: boolean; dispatchFenced?: boolean; correctionPrincipal?: any; pinnedPrinterName?: string; highlight?: boolean; onMove?: (jobId: number, direction: -1 | 1) => void }) {
  const { t, formatLocale } = useTranslation()
  const overdue = isOverdue(job)
  const [showFilament, setShowFilament] = useState(false)
  return (
    <li data-testid="job-card" data-job-id={job.id} className={clsx(
      'px-3 py-3 border-b border-[var(--brand-card-border)] last:border-b-0',
      highlight && 'ring-2 ring-inset ring-[var(--brand-primary)]',
      overdue && 'bg-red-950/30 border-l-2 border-l-red-500'
    )}>
      <div className="flex items-start gap-2">
        <CheckTarget touch><input type="checkbox" checked={isSelected} onChange={() => onToggleSelect(job.id)} className="h-6 w-6 mt-0.5 shrink-0 rounded border-[var(--brand-text-muted)]" aria-label={t('jobs.select', { name: displayName(job, t('common.unnamed_print')) })} /></CheckTarget>
        <div className="min-w-0 flex-1">
          <JobItemDetails job={job} onAction={onAction} nameClassName="font-medium text-sm break-words" />
        </div>
        {job.queue_position != null && ['pending', 'scheduled'].includes(job.status) && (
          <span className="text-xs font-mono text-[var(--brand-text-muted)] shrink-0" title={t('jobs.position')}>#{job.queue_position + 1}</span>
        )}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <StatusBadge localized label={t.locale === 'en' ? undefined : jobStatusLabel(job.status, t)} status={job.status} kind="job" />
        {job.hold === true && !['completed', 'failed', 'cancelled', 'rejected'].includes(job.status) && (
          <span className="job-held px-2 py-0.5 rounded-md text-xs font-medium bg-amber-900/50 text-amber-400" title={t('jobs.hold_help')}>{t('jobs.held')}</span>
        )}
        <OutcomeCorrection key={`${job.id}:${job.status}`} jobId={job.id} status={job.status} blocked={job.outcome_correction_blocked} />
      </div>
      <div className="mt-2 text-sm">
        <span className="text-xs text-[var(--brand-text-muted)] mr-1">{t('common.printer')}</span>
        <JobPrinterInfo job={job} pinnedPrinterName={pinnedPrinterName}
          filament={<FilamentToggle job={job} open={showFilament} onToggle={() => setShowFilament(v => !v)} />} />
      </div>
      {showFilament && job.printer_id != null && (
        <div className="mt-2"><FilamentCheckPanel jobId={job.id} printerId={job.printer_id} /></div>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-[var(--brand-text-secondary)]">
        <PriorityBadge priority={job.priority} />
        <span className="font-mono">{formatHours(job.duration_hours)}</span>
        {job.scheduled_start && <span className="font-mono text-xs">{scheduledTime(job.scheduled_start, formatLocale)}</span>}
      </div>
      <JobActions job={job} onAction={onAction} isDispatching={isDispatching} dispatchFenced={dispatchFenced} correctionPrincipal={correctionPrincipal}
        className="mt-2 flex flex-wrap items-center gap-1 [&_button]:min-h-11 [&_button]:min-w-11" />
      {/* The table reorders by drag, which touch screens do not have: the card moves a job one place. */}
      {onMove && (job.status === 'pending' || job.status === 'scheduled') && (
        <div className="mt-1 flex items-center gap-1 [&_button]:min-h-11 [&_button]:min-w-11">
          <Button variant="ghost" size="icon" icon={ChevronUp} onClick={() => onMove(job.id, -1)} className="text-[var(--brand-text-secondary)]" aria-label={t('jobs.up', { name: displayName(job, t('common.unnamed_print')) })} />
          <Button variant="ghost" size="icon" icon={ChevronDown} onClick={() => onMove(job.id, 1)} className="text-[var(--brand-text-secondary)]" aria-label={t('jobs.down', { name: displayName(job, t('common.unnamed_print')) })} />
        </div>
      )}
    </li>
  )
}

export function JobCardList({ jobs, isLoading, emptyText, selectedIds, onToggleSelect, onSelectAll, allSelected, onAction, dispatchFencedIds, dispatchingId, correctionPrincipal, printers, extraJob, highlightId, onMove }: {
  jobs: any[]; isLoading: boolean; emptyText: string; selectedIds: Set<number>; onToggleSelect: (id: number) => void; onSelectAll: () => void; allSelected: boolean
  onAction: (...args: any[]) => void; dispatchFencedIds?: Set<number>; dispatchingId?: number | null; correctionPrincipal?: any; printers: any[]
  // A job opened by link that is not in the loaded list is shown first, like the table's extra row.
  extraJob?: any; highlightId?: number | null; onMove?: (jobId: number, direction: -1 | 1) => void
}) {
  const { t } = useTranslation()
  const extra = extraJob ? (
    <ul aria-label={t('jobs.linked')}>
      <JobCard key={`deep-${extraJob.id}`} job={extraJob} highlight onAction={onAction} isSelected={selectedIds.has(extraJob.id)} onToggleSelect={onToggleSelect} correctionPrincipal={correctionPrincipal}
        dispatchFenced={dispatchFencedIds?.has(extraJob.id)} isDispatching={dispatchingId === extraJob.id}
        pinnedPrinterName={extraJob.pinned_printer_id != null ? printers.find(p => p.id === extraJob.pinned_printer_id)?.name : undefined} />
    </ul>
  ) : null
  if (isLoading) {
    return <>{extra}<PageState kind="loading" className="flex items-center justify-center gap-2 px-4 py-8 text-center text-[var(--brand-text-muted)] text-sm"><RefreshCw size={14} className="animate-spin" />{t('common.loading')}</PageState></>
  }
  if (jobs.length === 0) {
    return <>{extra}<div className="px-4 py-8 text-center text-[var(--brand-text-muted)] text-sm">{emptyText}</div></>
  }
  return (
    <div>
      {extra}
      <div className="flex items-center gap-2 px-3 py-2 bg-[var(--brand-content-bg)] border-b border-[var(--brand-card-border)] text-xs text-[var(--brand-text-secondary)]">
        <CheckTarget touch><input type="checkbox" checked={allSelected} onChange={onSelectAll} className="h-6 w-6 shrink-0 rounded border-[var(--brand-text-muted)]" aria-label={t('jobs.select_all')} /></CheckTarget>
        <span>{t('common.select_all')}</span>
      </div>
      <ul aria-label={t('jobs.list')}>
        {jobs.map(job => (
          <JobCard key={job.id} job={job} highlight={highlightId === job.id} onMove={onMove} onAction={onAction} isSelected={selectedIds.has(job.id)} onToggleSelect={onToggleSelect}
            correctionPrincipal={correctionPrincipal} dispatchFenced={dispatchFencedIds?.has(job.id)} isDispatching={dispatchingId === job.id}
            pinnedPrinterName={job.pinned_printer_id != null ? printers.find(p => p.id === job.pinned_printer_id)?.name : undefined} />
        ))}
      </ul>
    </div>
  )
}

export default function JobRow({ job, onAction, dragProps, isSelected, onToggleSelect, isDispatching, dispatchFenced, correctionPrincipal, pinnedPrinterName, highlight }: { job: any; onAction: (...args: any[]) => void; dragProps?: any; isSelected: boolean; onToggleSelect: (id: number) => void; isDispatching?: boolean; dispatchFenced?: boolean; correctionPrincipal?: any; pinnedPrinterName?: string; highlight?: boolean }) {
  const { t, formatLocale } = useTranslation()
  const [showFilament, setShowFilament] = useState(false)
  return (
    <>
    <tr className={clsx(
          'border-b border-[var(--brand-card-border)] hover:bg-[var(--brand-input-bg)]/50 even:bg-[var(--brand-content-bg)]/40',
          highlight && 'ring-2 ring-inset ring-[var(--brand-primary)]',
          isOverdue(job) && 'bg-red-950/30 border-l-2 border-l-red-500'
        )}
        data-job-id={job.id}
        {...(dragProps || {})}>
      <td className="px-2 py-3 w-10">
        <div className="flex items-center gap-1">
          {dragProps && (
            <DragGrip size={14} className="text-[var(--brand-text-muted)] shrink-0 cursor-grab" title={t('jobs.drag')} />
          )}
          <CheckTarget><input type="checkbox" checked={isSelected} onChange={() => onToggleSelect(job.id)} className="h-6 w-6 shrink-0 rounded border-[var(--brand-text-muted)]" aria-label={t('jobs.select', { name: displayName(job, t('common.unnamed_print')) })} /></CheckTarget>
          {job.queue_position != null && ['pending', 'scheduled'].includes(job.status) && (
            <span className="text-xs font-mono whitespace-nowrap text-[var(--brand-text-muted)]" title={t('jobs.position')}>{t('jobs.queue', { position: job.queue_position + 1 })}</span>
          )}
        </div>
      </td>
      <td className="px-3 md:px-4 py-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <StatusBadge localized label={t.locale === 'en' ? undefined : jobStatusLabel(job.status, t)} status={job.status} kind="job" />
          {job.hold === true && !['completed', 'failed', 'cancelled', 'rejected'].includes(job.status) && (
            <span className="job-held px-2 py-0.5 rounded-md text-xs font-medium bg-amber-900/50 text-amber-400" title={t('jobs.hold_help')}>{t('jobs.held')}</span>
          )}
          <OutcomeCorrection key={`${job.id}:${job.status}`} jobId={job.id} status={job.status} blocked={job.outcome_correction_blocked} />
        </div>
      </td>
      <td className="px-3 md:px-4 py-3">
        <JobItemDetails job={job} onAction={onAction} />
        {/* Below wide screens the priority has no column of its own: it sits under the name. */}
        <div className="xl:hidden text-xs text-[var(--brand-text-muted)]" aria-hidden="true">{t('jobs.priority', { priority: job.priority })}</div>
      </td>
      <td className="px-3 md:px-4 py-3 hidden xl:table-cell">
        <PriorityBadge priority={job.priority} />
      </td>
      <td className="px-3 md:px-4 py-3 text-sm">
        <JobPrinterInfo job={job} pinnedPrinterName={pinnedPrinterName}
          filament={<FilamentToggle job={job} open={showFilament} onToggle={() => setShowFilament(v => !v)} />} />
      </td>
      <td className="px-3 md:px-4 py-3 hidden xl:table-cell">
        {job.colors_list?.length > 0 ? (
          <div className="flex gap-1 flex-wrap">
            {job.colors_list.map((color, i) => (
              <span key={i} className="w-5 h-5 rounded-full border border-[var(--brand-card-border)] flex items-center justify-center" style={{ backgroundColor: resolveColor(color) || "#333" }} title={color}>{!resolveColor(color) && <span className="text-[10px] text-[var(--brand-text-secondary)]">?</span>}</span>
            ))}
          </div>
        ) : '—'}
      </td>
      <td className="px-3 md:px-4 py-3 text-sm text-[var(--brand-text-secondary)] hidden md:table-cell">
        <span className="font-mono">{formatHours(job.duration_hours)}</span>
        {job.actual_start && job.actual_end && (() => {
          const actualH = (parseServerDate(job.actual_end).getTime() - parseServerDate(job.actual_start).getTime()) / 3600000
          return (
            <span className="block text-xs text-[var(--brand-text-muted)] font-mono" title={t('jobs.actual_duration')}>
              {t('jobs.actual', { time: formatHours(actualH) })}
            </span>
          )
        })()}
      </td>
      <td className="px-3 md:px-4 py-3 text-sm text-[var(--brand-text-secondary)] hidden lg:table-cell">
        <span className="font-mono">{job.scheduled_start ? scheduledTime(job.scheduled_start, formatLocale) : '—'}</span>
      </td>
      <td className="px-3 md:px-4 py-3 min-w-[9.5rem]">
        <JobActions job={job} onAction={onAction} isDispatching={isDispatching} dispatchFenced={dispatchFenced} correctionPrincipal={correctionPrincipal}
          className="flex flex-wrap items-center gap-1 max-w-[8.5rem] lg:max-w-none" />
      </td>
    </tr>
    {showFilament && job.printer_id != null && (
      <tr className="border-b border-[var(--brand-card-border)]">
        <td colSpan={9} className="px-3 md:px-4 pb-3">
          <FilamentCheckPanel jobId={job.id} printerId={job.printer_id} />
        </td>
      </tr>
    )}
    </>
  )
}
