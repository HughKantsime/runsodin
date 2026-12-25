import { failureLabel, jobStatusLabel } from './jobUtils'
import { useTranslation } from '../../contexts/I18nContext'
import { useMoney } from '../../contexts/DisplayCurrency'
import { useFoundry } from '../../hooks/themePreferences'
import ControlledPart from '../shared/ControlledPart'
import PrinterNumber from '../ui/PrinterNumber'
import { displayName } from '../../utils/displayName'
import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Clock, Star, Layers, Thermometer, AlertTriangle } from 'lucide-react'
import { format, differenceInMinutes } from 'date-fns'
import clsx from 'clsx'
import { jobs, printJobs } from '../../api'
import { canDo } from '../../permissions'
import type { Printer, TimelineSlot } from '../../types'
import { TimelineMove, movableStatus } from './TimelineMove'
import JobTimeline from './JobTimeline'
import PieceSerials from './PieceSerials'
import { useLicense } from '../../LicenseContext'
import { serialSequences } from '../../api/serialSequences'
import JobAmsMapping from './JobAmsMapping'
import JobCost from './JobCost'
import JobNameMatch from './JobNameMatch'
import FilePrintRecord from './FilePrintRecord'
import ManualRun from './ManualRun'
import JobNoStart from './JobNoStart'
import { durationLabel, parseServerDay } from '../../utils/shared'
import { formatExpectedFinish } from '../../utils/attendedHours'

function parseUTC(dateStr) {
  if (!dateStr) return null
  if (!dateStr.endsWith('Z') && !dateStr.includes('+')) {
    dateStr = dateStr + 'Z'
  }
  return new Date(dateStr)
}

const statusColors = {
  pending: 'bg-status-pending',
  scheduled: 'bg-status-scheduled',
  printing: 'bg-status-printing',
  completed: 'bg-status-completed',
  failed: 'bg-status-failed',
}

type DetailProps = { block: Partial<TimelineSlot>; attendedEnabled?: boolean; printers?: Printer[]; onMoved?: () => void }

export default function BlockDetail({ block, attendedEnabled = false, printers, onMoved }: DetailProps) {
  const { t } = useTranslation()
  if (block.job_id) return <ScheduledJobDetail key={block.job_id} block={block} printers={printers} onMoved={onMoved} attendedEnabled={attendedEnabled} />
  if (block.mqtt_job_id) return <MqttJobDetail block={block} />
  return <p className="text-[var(--brand-text-muted)] text-sm">{t('planner.no_details_available')}</p>
}

function ScheduledJobDetail({ block, attendedEnabled, printers = [], onMoved }: DetailProps) {
  const { t } = useTranslation()
  const money = useMoney()
  const foundry = useFoundry()
  const { data: job, isLoading } = useQuery({
    queryKey: ['job', block.job_id],
    queryFn: () => jobs.get(block.job_id),
    enabled: !!block.job_id,
    refetchInterval: 5000,
  })

  const { hasFeature } = useLicense()
  const showSerials = job?.status === 'completed' && hasFeature('traceability') && canDo('jobs.traceability')
  const pieces = useQuery({
    queryKey: ['job-serials', job?.id, job?.actual_end],
    queryFn: () => serialSequences.job(job.id),
    enabled: showSerials,
  })
  if (isLoading) return <p className="text-[var(--brand-text-muted)] text-sm">{t('common.loading')}</p>
  if (!job) return <p className="text-[var(--brand-text-muted)] text-sm">{t('planner.job_not_found')}</p>

  const finishLine = attendedEnabled ? formatExpectedFinish(job, t) : null
  // A linked bar shows the print itself. Keep the original plan under Schedule.
  const start = parseUTC(block.mqtt_job_id != null ? job.scheduled_start : block.start)
  const end = parseUTC(block.mqtt_job_id != null ? job.scheduled_end : block.end)
  const durationMin = start && end ? differenceInMinutes(end, start) : null

  return (
    <div className="space-y-3">
      {/* Status + name */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
        <div className="flex items-center justify-between mb-2">
          <span className="text-[var(--brand-text-primary)] font-medium">{displayName(job.display_name || job.item_name ? job : block, t('common.unnamed_print'))}</span>
          <span className={clsx('px-2 py-0.5 rounded text-xs font-medium capitalize', foundry && job.hold ? 'bg-amber-900/30 text-amber-300' : statusColors[job.status] || 'bg-[var(--brand-card-border)]')}>{foundry && job.hold ? t('planner.waits_for_you_held') : jobStatusLabel(job.status, t)}</span>
        </div>
        <p className="text-[var(--brand-text-secondary)] text-sm">{t('planner.printer', { printer_name: block.printer_name })}</p>
      </div>

      {onMoved && block.printer_id != null && block.start && !block.is_setup && movableStatus(job.status) && canDo('timeline.move') && (
        <TimelineMove jobId={job.id} printerId={block.printer_id} start={block.start}
          printers={printers.filter(p => job.move_printer_ids?.includes(p.id))} onMoved={onMoved} />
      )}
      {job.name_match && <JobNameMatch match={job.name_match} />}
      <FilePrintRecord record={job.file_print_record} showPrinter={job.printer_id === block.printer_id} />
      {job.hold && ['pending', 'scheduled'].includes(job.status)
        ? <p className="text-sm">{t('waiting.hold')}</p>
        : <ManualRun job={job} printerName={block.printer_name} />}
      <ControlledPart kind="jobs" id={job.id} />
      <JobNoStart key={job.id} job={job} inTimeline />
      <JobAmsMapping job={job} />
      <JobTimeline jobId={block.job_id} />
      {showSerials && pieces.data && <PieceSerials values={pieces.data.serials} groups={[pieces.data]} />}
      {showSerials && pieces.error && <p role="alert">{pieces.error.message}</p>}
      {/* Color swatches */}
      {block.colors?.length > 0 && (
        <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
          <h4 className="text-[var(--brand-text-secondary)] text-xs uppercase tracking-wide mb-2">{t('jobs.colors')}</h4>
          <div className="flex gap-2 flex-wrap">
            {block.colors.map((c, i) => (
              <div key={i} className="w-6 h-6 rounded-full border border-[var(--brand-card-border)]" style={{ backgroundColor: c }} title={c} />
            ))}
          </div>
        </div>
      )}

      {/* Schedule & Duration */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
        <h4 className="text-[var(--brand-text-secondary)] text-xs uppercase tracking-wide mb-2">{t('planner.schedule')}</h4>
        <div className="space-y-1.5 text-sm">
          <Row icon={<Clock size={14} />} label={t('jobTime.start')} value={start ? format(start, 'MMM d, HH:mm') : '—'} />
          <Row icon={<Clock size={14} />} label={t('jobTime.end')} value={end ? format(end, 'MMM d, HH:mm') : '—'} />
          <Row label={t('jobs.duration')} value={durationMin == null ? '—' : durationLabel(durationMin, t)} />
          {finishLine && (
            <Row
              label={t('planner.attendance')}
              value={<span data-testid="job-detail-finish-line" className={job.finish_attended === false ? 'text-amber-400' : ''}>{finishLine}</span>}
            />
          )}
          {job.deadline_state === 'late' && (
            <Row label={t('planner.deadline')} value={<span data-testid="job-detail-deadline" className="text-red-400 font-medium">{t('planner.late_finishes_after_due_date')}</span>} />
          )}
          {job.deadline_state === 'tight' && (
            <Row label={t('planner.deadline')} value={<span data-testid="job-detail-deadline" className="text-amber-400 font-medium">{t('planner.tight_close_to_due_date')}</span>} />
          )}
        </div>
      </div>

      {/* Print time: slicer estimate alongside the actual (monitor/operator) times */}
      {(job.duration_hours != null || job.actual_start || job.actual_end) && (() => {
        const actualMin = job.actual_start && job.actual_end
          ? differenceInMinutes(parseUTC(job.actual_end), parseUTC(job.actual_start)) : null
        return (
          <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
            <h4 className="text-[var(--brand-text-secondary)] text-xs uppercase tracking-wide mb-2">{t('upload.time')}</h4>
            <div className="space-y-1.5 text-sm">
              {job.duration_hours != null && (
                <Row label={t('planner.estimated')} value={durationLabel(Math.round(job.duration_hours * 60), t)} />
              )}
              {job.actual_start && (
                <Row icon={<Clock size={14} />} label={t('planner.actual_start')} value={format(parseUTC(job.actual_start), 'MMM d, HH:mm')} />
              )}
              {job.actual_end && (
                <Row icon={<Clock size={14} />} label={t('planner.actual_end')} value={format(parseUTC(job.actual_end), 'MMM d, HH:mm')} />
              )}
              {actualMin != null && actualMin >= 0 && (
                <Row label={t('jobs.actual_duration')} value={durationLabel(actualMin, t)} />
              )}
            </div>
          </div>
        )
      })()}

      {/* Job details */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
        <h4 className="text-[var(--brand-text-secondary)] text-xs uppercase tracking-wide mb-2">{t('planner.details')}</h4>
        <div className="space-y-1.5 text-sm">
          {job.priority != null && (
            <Row icon={<Star size={14} />} label={t('jobForm.priority')} value={job.priority} />
          )}
          {job.filament_type && (
            <Row icon={<Layers size={14} />} label={t('slot.filament')} value={job.filament_type} />
          )}
          {parseServerDay(job.due_date) && (
            <Row label={t('planner.due')} value={format(parseServerDay(job.due_date), 'MMM d, yyyy')} />
          )}
          {job.match_score != null && (
            <Row label={t('planner.match_score')} value={`${Math.round(job.match_score * 100)}%`} />
          )}
        </div>
      </div>

      {/* Cost / Price */}
      {(job.estimated_cost != null || job.suggested_price != null) && (
        <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
          <h4 className="text-[var(--brand-text-secondary)] text-xs uppercase tracking-wide mb-2">{t('planner.pricing')}</h4>
          <div className="space-y-1.5 text-sm">
            {job.estimated_cost != null && <Row label={t('planner.est_cost')} value={money(Number(job.estimated_cost))} />}
            {job.suggested_price != null && <Row label={t('planner.sugg_price')} value={money(Number(job.suggested_price))} />}
          </div>
        </div>
      )}

      <JobCost jobId={job.id} status={job.status} />

      {/* Failure info */}
      {job.status === 'failed' && (job.fail_reason || job.fail_notes) && (
        <div className="bg-red-900/30 rounded-md border border-red-800/50 p-4">
          <h4 className="text-red-400 text-xs uppercase tracking-wide mb-2 flex items-center gap-1.5">
            <AlertTriangle size={14} /> {t('planner.failure')}
          </h4>
          <div className="space-y-1.5 text-sm">
            {job.fail_reason && <Row label={t('common.reason')} value={failureLabel(job.fail_reason, t)} />}
            {job.fail_notes && <p className="text-[var(--brand-text-secondary)] mt-1">{job.fail_notes}</p>}
          </div>
        </div>
      )}

      {/* Notes */}
      {job.notes && (
        <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
          <h4 className="text-[var(--brand-text-secondary)] text-xs uppercase tracking-wide mb-2">{t('common.notes')}</h4>
          <p className="text-[var(--brand-text-secondary)] text-sm">{job.notes}</p>
        </div>
      )}
    </div>
  )
}

function MqttJobDetail({ block }) {
  const { t } = useTranslation()
  const { data: pj, isLoading } = useQuery({
    queryKey: ['printJob', block.mqtt_job_id],
    queryFn: () => printJobs.get(block.mqtt_job_id),
    enabled: !!block.mqtt_job_id,
  })

  if (isLoading) return <p className="text-[var(--brand-text-muted)] text-sm">{t('common.loading')}</p>
  if (!pj) return <p className="text-[var(--brand-text-muted)] text-sm">{t('planner.print_job_not_found')}</p>

  const progress = pj.progress ?? pj.percent_complete ?? 0

  return (
    <div className="space-y-3">
      {/* Name + status */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
        <div className="flex items-center justify-between mb-2">
          <span className="text-[var(--brand-text-primary)] font-medium">{displayName(pj.display_name || pj.filename || pj.job_name ? pj : block, t('common.unnamed_print'))}</span>
          <span className={clsx('px-2 py-0.5 rounded text-xs font-medium capitalize', statusColors[pj.status] || 'bg-[var(--brand-card-border)]')}>{jobStatusLabel(pj.status, t)}</span>
        </div>
        <p className="text-[var(--brand-text-secondary)] text-sm">{t('planner.printer', { printer_name: pj.printer_name ?? block.printer_name })}</p>
      </div>

      {/* Progress */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
        <h4 className="text-[var(--brand-text-secondary)] text-xs uppercase tracking-wide mb-2">{t('printers.progress')}</h4>
        <div className="w-full bg-[var(--brand-input-bg)] rounded-full h-2.5 mb-2" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-label={t('planner.job_progress')} aria-valuenow={Math.round(Math.min(Number(progress) || 0, 100))}>
          <div
            className="bg-[var(--brand-primary)] h-2.5 rounded-full transition-all"
            style={{ width: `${Math.min(Number(progress), 100)}%` }}
          />
        </div>
        <PrinterNumber as="span" className="text-[var(--brand-text-secondary)] text-sm">{Math.round(Number(progress))}%</PrinterNumber>
      </div>

      {/* Details */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
        <h4 className="text-[var(--brand-text-secondary)] text-xs uppercase tracking-wide mb-2">{t('planner.details')}</h4>
        <div className="space-y-1.5 text-sm">
          {pj.current_layer != null && pj.total_layers != null && (
            <Row icon={<Layers size={14} />} label={t('planner.layer')} value={`${pj.current_layer} / ${pj.total_layers}`} />
          )}
          {pj.remaining_time != null && (
            <Row icon={<Clock size={14} />} label={t('printers.remaining')} value={durationLabel(Math.floor(Number(pj.remaining_time) / 60), t)} />
          )}
          {pj.total_duration != null && (
            <Row icon={<Clock size={14} />} label={t('planner.total_duration')} value={durationLabel(Math.floor(Number(pj.total_duration) / 60), t)} />
          )}
        </div>
      </div>

      {/* Temperatures */}
      {(pj.bed_temp_target != null || pj.nozzle_temp_target != null) && (
        <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
          <h4 className="text-[var(--brand-text-secondary)] text-xs uppercase tracking-wide mb-2">{t('planner.temperatures')}</h4>
          <div className="space-y-1.5 text-sm">
            {pj.bed_temp_target != null && (
              <Row icon={<Thermometer size={14} />} label={t('planner.bed_target')} value={`${pj.bed_temp_target}\u00B0C`} />
            )}
            {pj.nozzle_temp_target != null && (
              <Row icon={<Thermometer size={14} />} label={t('planner.nozzle_target')} value={`${pj.nozzle_temp_target}\u00B0C`} />
            )}
          </div>
        </div>
      )}

      {/* Error */}
      {pj.error_code && (
        <div className="bg-red-900/30 rounded-md border border-red-800/50 p-4">
          <h4 className="text-red-400 text-xs uppercase tracking-wide mb-2 flex items-center gap-1.5">
            <AlertTriangle size={14} /> {t('common.error')}
          </h4>
          <p className="text-[var(--brand-text-secondary)] text-sm">{pj.error_code}</p>
        </div>
      )}
    </div>
  )
}

function Row({ icon, label, value }: { icon?: ReactNode; label: ReactNode; value: ReactNode }) {
  return (
    <div className="flex items-center justify-between">
      <span className="text-[var(--brand-text-secondary)] flex items-center gap-1.5">
        {icon}{label}
      </span>
      <span className="text-[var(--brand-text-primary)]">{value}</span>
    </div>
  )
}
