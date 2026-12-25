import { useTranslation } from '../../contexts/I18nContext'
import { english } from '../../i18n/translate'
import { badgeState } from '../../utils/fleetCounts'
import { isOnline, offlineLabel, type ReportedState } from '../../utils/shared'
import clsx from 'clsx'
import type { ReactNode } from 'react'
import type { Printer } from '../../types/printer'
import { useFoundry } from '../../hooks/themePreferences'

interface StatusStyle {
  dot: string
  text: string
  bg: string
}

interface StatusBadgeProps {
  localized?: boolean
  status: string
  /** Optional pre-formatted display label (used where a domain owns exact wording, e.g. order status). */
  label?: string
  wrap?: boolean
  /** Preserve the exact pre-Foundry printer presentation in Classic. */
  classic?: ReactNode
  rawLabel?: string
  testId?: string
  size?: 'sm' | 'md'
  variant?: 'inline' | 'badge'
  /** 'job' labels finished jobs Completed / Failed / Cancelled in Foundry (printers keep Ready / Needs you). */
  kind?: 'job' | 'order'
}

const statusStyles: Record<string, StatusStyle> = {
  pending:    { dot: 'bg-[var(--status-pending)]',    text: 'text-[var(--status-pending)]',    bg: 'bg-[var(--status-pending)]' },
  queued:     { dot: 'bg-[var(--status-pending)]',    text: 'text-[var(--status-pending)]',    bg: 'bg-[var(--status-pending)]' },
  scheduled:  { dot: 'bg-[var(--status-scheduled)]',  text: 'text-[var(--status-scheduled)]',  bg: 'bg-[var(--status-scheduled)]' },
  printing:   { dot: 'bg-[var(--status-printing)]',   text: 'text-[var(--status-printing)]',   bg: 'bg-[var(--status-printing)]' },
  running:    { dot: 'bg-[var(--status-printing)]',   text: 'text-[var(--status-printing)]',   bg: 'bg-[var(--status-printing)]' },
  paused:     { dot: 'bg-[var(--status-warning)]',    text: 'text-[var(--status-warning)]',    bg: 'bg-[var(--status-warning)]' },
  completed:  { dot: 'bg-[var(--status-completed)]',  text: 'text-[var(--status-completed)]',  bg: 'bg-[var(--status-completed)]' },
  done:       { dot: 'bg-[var(--status-completed)]',  text: 'text-[var(--status-completed)]',  bg: 'bg-[var(--status-completed)]' },
  failed:     { dot: 'bg-[var(--status-failed)]',     text: 'text-[var(--status-failed)]',     bg: 'bg-[var(--status-failed)]' },
  error:      { dot: 'bg-[var(--status-failed)]',     text: 'text-[var(--status-failed)]',     bg: 'bg-[var(--status-failed)]' },
  cancelled:  { dot: 'bg-[var(--status-pending)]',    text: 'text-[var(--status-pending)]',    bg: 'bg-[var(--status-pending)]' },
  rejected:   { dot: 'bg-[var(--status-failed)]',     text: 'text-[var(--status-failed)]',     bg: 'bg-[var(--status-failed)]' },
  approved:   { dot: 'bg-[var(--status-completed)]',  text: 'text-[var(--status-completed)]',  bg: 'bg-[var(--status-completed)]' },
}

const defaultStyle: StatusStyle = { dot: 'bg-[var(--status-pending)]', text: 'text-[var(--status-pending)]', bg: 'bg-[var(--status-pending)]' }

const orderTones: Record<string, { classic: StatusStyle; foundry: string }> = {
  inprogress: { classic: statusStyles.printing, foundry: 'printing' },
  partial: { classic: statusStyles.paused, foundry: 'waitingOnYou' },
  fulfilled: { classic: statusStyles.completed, foundry: 'ready' },
  // Classic keeps shipped green, as the order detail has always shown it; grey would read as pending.
  shipped: { classic: statusStyles.completed, foundry: 'neutral' },
}

function normalizeStatus(status: string): string {
  return (status || 'pending').toLowerCase().replace(/[-_\s]/g, '')
}

const foundryStates: Record<string, [string, string]> = {
  printing: ['printing', 'Printing'], running: ['printing', 'Printing'], preparing: ['printing', 'Printing'],
  ready: ['ready', 'Ready'], idle: ['ready', 'Ready'], online: ['ready', 'Ready'],
  completed: ['ready', 'Ready'], complete: ['ready', 'Ready'], finish: ['ready', 'Ready'], done: ['ready', 'Ready'], approved: ['ready', 'Ready'],
  needsyou: ['needsYou', 'Needs you'], paused: ['needsYou', 'Needs you'], pause: ['needsYou', 'Needs you'],
  failed: ['needsYou', 'Needs you'], failedprint: ['needsYou', 'Needs you'], error: ['needsYou', 'Needs you'], rejected: ['needsYou', 'Needs you'],
  attention: ['needsYou', 'Needs you'],
  offline: ['neutral', 'Offline'], unknown: ['neutral', 'Unknown'], busy: ['neutral', 'Busy'],
  cancelled: ['neutral', 'Cancelled'], canceled: ['neutral', 'Cancelled'],
  queued: ['queued', 'Queued'], scheduled: ['queued', 'Queued'], pending: ['queued', 'Queued'],
  waitingonyou: ['waitingOnYou', 'Waiting on you'], waiting: ['waitingOnYou', 'Waiting on you'],
  awaitingapproval: ['waitingOnYou', 'Waiting on you'], awaitingclearance: ['waitingOnYou', 'Waiting on you'],
}

/** Finished-job labels. Same colour categories as above, honest words. */
const jobFinishedStates: Record<string, [string, string]> = {
  completed: ['ready', 'Completed'], complete: ['ready', 'Completed'], done: ['ready', 'Completed'],
  failed: ['needsYou', 'Failed'],
  cancelled: ['neutral', 'Cancelled'], canceled: ['neutral', 'Cancelled'],
}

type BadgePrinter = ReportedState & Pick<Printer, 'connection_issue'> & { hms_errors?: unknown }

function firmwareLabel(printer: BadgePrinter) {
  const raw = printer.gcode_state?.trim()
  return raw && raw.toUpperCase() !== 'UNKNOWN' ? raw : undefined
}

export function printerBadgeStatus(printer: BadgePrinter, online: boolean) {
  const status = badgeState(printer, online)
  return status === 'unknown' ? firmwareLabel(printer) ?? 'unknown' : status
}

export function PrinterStatusBadge({ printer, classic, testId, localized }: Pick<StatusBadgeProps, 'classic' | 'testId' | 'localized'> & { printer: BadgePrinter & { last_seen?: string | null } }) {
  const { t } = useTranslation()
  const status = badgeState(printer, isOnline(printer))
  const label = status === 'offline' && printer.connection_issue ? offlineLabel(printer.connection_issue, localized ? t : english) : undefined
  return <StatusBadge localized={localized} label={label} wrap={!!label} status={status} rawLabel={status === 'unknown' ? firmwareLabel(printer) : undefined} classic={classic} testId={testId} />
}

export default function StatusBadge({ status, label: explicitLabel, wrap, size = 'sm', variant = 'inline', classic, testId, kind, rawLabel, localized }: StatusBadgeProps) {
  const { t, locale } = useTranslation()
  function translated(label: string) {
    if (!localized || locale === 'en') return label
    const labels: Record<string, string> = {
      ready: t('badge.ready'), printing: t('printers.printing'), paused: t('printers.paused'),
      'needs you': t('floor.needs'), offline: t('printers.offline'), unknown: t('common.unknown'),
      active: t('badge.active'), error: t('common.error'), approved: t('jobs.approved'),
      running: t('printers.printing'), done: t('jobs.completed'), idle: t('printers.idle'),
      busy: t('badge.busy'), queued: t('badge.queued'), 'waiting on you': t('badge.waiting'),
      submitted: t('jobs.submitted'), rejected: t('jobs.rejected'), pending: t('jobs.pending'),
      scheduled: t('jobs.scheduled'), completed: t('jobs.completed'), failed: t('jobs.failed'), cancelled: t('jobs.cancelled'),
    }
    return labels[label.toLowerCase()] ?? label
  }
  const foundry = useFoundry()
  const orderTone = kind === 'order' ? orderTones[normalizeStatus(status)] : undefined
  if (kind === 'order' && !orderTone && classic !== undefined) return <>{classic}</>
  if (foundry) {
    const key = normalizeStatus(status || 'unknown')
    const [category, label] = (kind === 'job' && jobFinishedStates[key]) || foundryStates[key] || ['neutral', status.trim() || 'Unknown']
    return <span className={clsx('foundry-status', wrap && '!whitespace-normal')} data-status={orderTone?.foundry ?? category} data-testid={testId}>{explicitLabel ?? rawLabel ?? translated(label)}</span>
  }
  if (classic !== undefined) return <>{classic}</>

  const key = normalizeStatus(status)
  const style = orderTone?.classic ?? statusStyles[key] ?? defaultStyle
  const label = explicitLabel ?? translated((status || 'pending').replace(/[-_]/g, ' '))
  const isPrinting = key === 'printing' || key === 'running'

  if (variant === 'badge') {
    return (
      <span className={clsx(
        'inline-flex items-center gap-1.5 rounded-sm px-2 py-0.5',
        style.bg + '/8',
        style.text,
        size === 'sm' ? 'text-xs' : 'text-sm'
      )}>
        <span className={clsx('w-1.5 h-1.5 rounded-full shrink-0', style.dot, isPrinting && 'animate-pulse')} />
        <span className={clsx(!explicitLabel && 'capitalize', 'font-medium')}>{label}</span>
      </span>
    )
  }

  return (
    <span className={clsx(
      'inline-flex items-center gap-1.5',
      style.text,
      size === 'sm' ? 'text-xs' : 'text-sm'
    )}>
      <span className={clsx('w-1.5 h-1.5 rounded-full shrink-0', style.dot, isPrinting && 'animate-pulse')} />
      <span className={clsx(!explicitLabel && 'capitalize', 'font-medium')}>{label}</span>
    </span>
  )
}
