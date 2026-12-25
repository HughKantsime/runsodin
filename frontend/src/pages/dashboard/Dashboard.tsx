import ActiveHms from '../../components/printers/ActiveHms'
import { hmsFaults } from '../../utils/hms'
import { displayState } from '../../utils/fleetCounts'
import PrinterNumber from '../../components/ui/PrinterNumber'
import { useFoundry } from '../../hooks/themePreferences'
import UnaccountedFilament from '../../components/foundry/UnaccountedFilament'
import Floor from '../../components/foundry/Floor'
import { useFleet } from '../../components/foundry/data'
import { PrinterStatusBadge } from '../../components/ui/StatusBadge'
import { displayName } from '../../utils/displayName'
import { useTranslation } from '../../contexts/I18nContext'
import { useLicense } from '../../LicenseContext'
import useCameraList from '../../hooks/useCameraList'
import { useState, useRef, useEffect, useCallback } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  Play,
  Clock,
  CheckCircle,
  AlertCircle,
  XCircle,
  Activity,
  Video,
  AlertTriangle,
  Lightbulb,
  Wrench,
  Monitor,
  Loader2,
  LayoutDashboard,
} from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import clsx from 'clsx'
import toast from 'react-hot-toast'
import CameraModal from '../../components/printers/CameraModal'
import SpoolRing from '../../components/ui/SpoolRing'
import { controlActivity } from '../../utils/printControl'
import { stageLabel } from '../../utils/printStage'
import { PrintControls } from '../../components/printers/PrintControls'
import LivePrintValues, { showPrinterReadings } from '../../components/printers/LivePrintValues'
import PrintProgress from '../../components/printers/PrintProgress'
import { StatCard, Button, PageHeader, EmptyState, ProgressBar } from '../../components/ui'
import SectionErrorBoundary from './SectionErrorBoundary'
import SystemNoticesBanner from '../../components/admin/SystemNoticesBanner'
import GettingStartedChecklist from '../../components/shared/GettingStartedChecklist'
import PrintNextCard from '../../components/orders/PrintNextCard'

import { stats, jobs, printers, printJobs, alerts as alertsApi, maintenance, fetchAPI } from '../../api'
import { browserTimeZone, farmDayNote } from '../../utils/farmTime'
import { canDo } from '../../permissions'
import { getShortName, slotFullName, formatHours, formatTime, formatDuration, isOnline, isActivePrintState } from '../../utils/shared'

export function PrinterCard({ printer, hasCamera, onCameraClick, activeJob, onClick }: { printer: any; hasCamera: boolean; onCameraClick: (id: number) => void; activeJob?: any; onClick: () => void }) {
  const { t } = useTranslation()
  const foundry = useFoundry()
  const slots = printer.filament_slots || []
  const LOW_SPOOL_THRESHOLD = 100
  const lowSpools = slots.filter(s => s.remaining_weight && s.remaining_weight < LOW_SPOOL_THRESHOLD)
  const hasLowSpool = lowSpools.length > 0

  // Live telemetry
  const online = isOnline(printer)
  const bedTemp = printer.bed_temp != null ? Math.round(printer.bed_temp) : null
  const nozTemp = printer.nozzle_temp != null ? Math.round(printer.nozzle_temp) : null
  const bedTarget = printer.bed_target_temp != null ? Math.round(printer.bed_target_temp) : null
  const nozTarget = printer.nozzle_target_temp != null ? Math.round(printer.nozzle_target_temp) : null
  const isHeating = (bedTarget && bedTarget > 0) || (nozTarget && nozTarget > 0)
  const stage = printer.print_stage && printer.print_stage !== 'Idle' ? printer.print_stage : null
  
  const inlineControls = controlActivity(printer) && <PrintControls printer={printer} inline />
  const isPrinting = online && isActivePrintState(printer)
  const hasError = hmsFaults(printer.hms_errors).length > 0 || (online && displayState(printer) === 'needs_attention')
  const statusColor = hasError ? 'bg-red-500' : isPrinting ? 'bg-[var(--status-completed)]' : online ? 'bg-yellow-500' : 'bg-[var(--brand-text-muted)]'
  const statusLabel = hasError ? t('common.error') : isPrinting ? t('jobs.printing') : online ? t('printers.idle') : t('printers.offline')

  return (
    <div
      className={clsx("dashboard-printer-card bg-[var(--brand-card-bg)] rounded-md border overflow-hidden h-fit cursor-pointer hover:border-[var(--brand-card-border)] transition-colors", hasLowSpool ? "border-amber-600/50" : "border-[var(--brand-card-border)]")}
      onClick={event => { if (!(event.target as Element).closest('button, a')) onClick() }}
    >
      <div className="p-3 md:p-4">
        <div className="flex items-center justify-between mb-3">
          <h3 className="font-display font-semibold text-base md:text-lg truncate mr-2">{printer.nickname || printer.name}</h3>
          <div className="flex items-center gap-2 shrink-0">
            <PrinterStatusBadge localized printer={printer} classic={
              <span className="flex items-center gap-1.5 text-[10px] md:text-xs font-medium">
              <span className={clsx('w-1.5 h-1.5 rounded-full', statusColor)} />
              <span className={hasError ? 'text-[var(--status-failed)]' : isPrinting ? 'text-[var(--status-completed)]' : online ? 'text-yellow-400' : 'text-[var(--brand-text-muted)]'}>{statusLabel}</span>
            </span>
            } />
            {hasCamera && (
              <button onClick={(e) => { e.stopPropagation(); onCameraClick(printer) }} className="p-1 hover:bg-[var(--brand-input-bg)] rounded-md transition-colors" aria-label={t('card.camera')}>
                <Video size={14} className="text-[var(--brand-text-secondary)]" />
              </button>
            )}
          </div>
        </div>
        <ActiveHms printer={printer} noticesOnly />
        {isActivePrintState(printer) ? (
          <div className="mb-3 bg-[var(--brand-input-bg)] rounded-md p-3">
            <div className="flex items-center justify-between mb-2">
              <div className="flex items-center gap-2 min-w-0">
                <Activity size={14} className="text-[var(--brand-primary)] animate-pulse shrink-0" />
                <span className="text-sm font-medium truncate">{displayName(activeJob || { display_name: printer.current_print_display_name, filename: printer.gcode_file }, t('common.unnamed_print'))}</span>
              </div>
            </div>
            {activeJob?.awaiting_confirmation ? <p role="status">{t('floor.confirmation')}</p> : showPrinterReadings(printer, activeJob) ? <LivePrintValues printer={printer} layers /> : <>
            <PrintProgress percent={activeJob.progress_percent} remainingMinutes={activeJob.remaining_minutes} />
            <div className="printer-number flex justify-between text-xs text-[var(--brand-text-muted)]">
              <span>
                {activeJob.current_layer && activeJob.total_layers 
                  ? t('live.layer', { current: activeJob.current_layer, total: activeJob.total_layers, age: '' })
                  : activeJob.total_layers 
                    ? t('dashboard.layers', { count: activeJob.total_layers })
                    : ''}
              </span>

            </div>
            </>}
            {inlineControls}
            {activeJob?.recording_note && <p className="text-xs">{activeJob.recording_note}</p>}
          </div>
        ) : inlineControls}

        <div className="grid grid-cols-4 gap-1.5 md:gap-2">
          {slots.map((slot, idx) => (
            <div key={idx} className="bg-[var(--brand-input-bg)] rounded-md p-1 text-center min-w-0 flex flex-col items-center gap-1 overflow-hidden">
              <SpoolRing
                color={slot.color_hex ? `#${slot.color_hex}` : '#888'}
                material=""
                level={slot.remaining != null ? slot.remaining : 100}
                empty={!slot.color_hex && !slot.material_type && !slot.type}
                bare
                size={20}
              />
              <span title={slotFullName(slot, t('slot.empty'))} className="text-[10px] leading-tight tracking-tight text-[var(--brand-text-muted)] line-clamp-2 [overflow-wrap:anywhere] w-full min-w-0">{slot.catalogue_name || getShortName(slot, t('slot.empty'))}</span>
              {slot.reported_by_printer === false && <span className="text-xs [overflow-wrap:anywhere]">{t('slot.missing')}</span>}
            </div>
          ))}
        </div>
      </div>
      {/* Bottom status bar */}
      <div className="px-3 md:px-4 py-2 md:py-3 bg-[var(--brand-content-bg)] border-t border-[var(--brand-card-border)]">
        <div className="flex items-center justify-between text-xs">
        <div className="flex items-center gap-2">
          {!foundry && <div className="flex items-center gap-1.5">
            <div className={`w-1.5 h-1.5 rounded-full ${statusColor}`}></div>
            <span className={hasError ? "text-[var(--status-failed)]" : online ? "text-[var(--status-completed)]" : "text-[var(--brand-text-muted)]"}>{statusLabel}</span>
          </div>}
          {printer.lights_on != null && (
            <button
              onClick={(e) => {
                e.stopPropagation()
                printers.toggleLights(printer.id)
                  .then(() => toast.success(printer.lights_on ? t('dashboard.lights_off') : t('dashboard.lights_on')))
                  .catch(() => toast.error(t('dashboard.light_error')))
              }}
              className={`p-0.5 rounded-md transition-colors ${printer.lights_on ? 'text-yellow-400 hover:text-yellow-300' : 'text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)]'}`}
              aria-label={printer.lights_on ? t('card.light_off') : t('card.light_on')}
            >
              <Lightbulb size={14} />
            </button>
          )}
        </div>
        <div className="printer-number flex items-center gap-3 text-[var(--brand-text-secondary)]">
          {nozTemp != null && (
            <PrinterNumber as="span" className={isHeating ? "text-orange-400" : ""} title={t('card.nozzle', { temp: nozTarget > 0 ? `${nozTemp}°/${nozTarget}` : nozTemp })}>
              {t('printers.nozzle_temp')} {nozTemp}°{nozTarget > 0 ? `/${nozTarget}°` : ''}
            </PrinterNumber>
          )}
          {bedTemp != null && (
            <PrinterNumber as="span" className={bedTarget > 0 ? "text-orange-400" : ""} title={t('card.bed', { temp: bedTarget > 0 ? `${bedTemp}°/${bedTarget}` : bedTemp })}>
              {t('printers.bed_temp')} {bedTemp}°{bedTarget > 0 ? `/${bedTarget}°` : ''}
            </PrinterNumber>
          )}
          {stage && (
            <span className="text-[var(--brand-primary)]">{stageLabel(stage, t)}</span>
          )}
        </div>
        </div>
      </div>
    </div>
  )
}
function JobQueueItem({ job, onStart, onComplete, onCancel }) {
  const { t } = useTranslation()
  const statusColors = {
    pending: 'border-status-pending',
    scheduled: 'border-status-scheduled',
    printing: 'border-status-printing',
    completed: 'border-status-completed',
    failed: 'border-status-failed',
  }

  return (
    <div className={clsx('bg-[var(--brand-card-bg)] rounded-md p-3 md:p-4 border-l-4 border border-[var(--brand-card-border)]', statusColors[job.status])}>
      <div className="flex items-center justify-between">
        <div className="min-w-0 mr-2">
          <h4 className="font-medium truncate">{displayName(job, t('common.unnamed_print'))}</h4>
          <p className="text-sm text-[var(--brand-text-muted)] [overflow-wrap:anywhere]">{job.printer?.name || t('jobs.unassigned')} • {formatHours(job.duration_hours)}</p>
        </div>
        <div className="flex items-center gap-1.5 md:gap-2 shrink-0">
          {job.status === 'scheduled' && (
            <span className="px-2 py-1 rounded-md text-xs font-medium bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)]">{t('badge.scheduled')}</span>
          )}
          {canDo('jobs.complete') && job.status === 'printing' && (
            <button onClick={() => onComplete(job.id)} className="p-1.5 md:p-2 bg-green-600 hover:bg-green-500 rounded-md transition-colors" aria-label={t('dashboard.complete')}>
              <CheckCircle size={14} className="md:w-4 md:h-4" />
            </button>
          )}
          {canDo('jobs.cancel') && (job.status === 'scheduled' || job.status === 'pending') && (
            <button onClick={() => onCancel(job.id)} className="p-1.5 md:p-2 bg-[var(--brand-input-bg)] hover:bg-red-600 rounded-md transition-colors" aria-label={t('jobs.cancel')}>
              <XCircle size={14} className="md:w-4 md:h-4" />
            </button>
          )}
          <div className={clsx('status-dot', job.status)} />
        </div>
      </div>
      {job.colors_list?.length > 0 && (
        <div className="flex gap-1 mt-2">
          {job.colors_list.map((color, i) => (
            <div key={i} className="w-4 h-4 md:w-5 md:h-5 rounded-full border border-[var(--brand-card-border)]" style={{ backgroundColor: color }} role="img" aria-label={t('dashboard.color', { color })} />
          ))}
        </div>
      )}
    </div>
  )
}

function MqttPrintItem({ job }) {
  const { t, formatLocale } = useTranslation()
  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md p-3 md:p-4 border-l-4 border border-[var(--brand-card-border)] border-l-[var(--brand-primary)]">
      <div className="flex items-center justify-between">
        <div className="min-w-0 mr-2">
          <h4 className="font-medium flex items-center gap-2 truncate">
            <Activity size={14} className="text-[var(--brand-primary)] animate-pulse shrink-0" />
            <span className="truncate">{displayName(job, t('common.unnamed_print'))}</span>
          </h4>
          <p className="text-sm text-[var(--brand-text-muted)] break-words">{job.printer_name} • {t('dashboard.started', { time: formatTime(job.started_at, formatLocale) })}</p>
        </div>
        <div className="text-right min-w-0 [overflow-wrap:anywhere]">
          <p className="text-lg font-bold font-mono text-[var(--brand-primary)]">{job.awaiting_confirmation ? t('dashboard.confirmation') : `${job.progress_percent || 0}%`}</p>
        </div>
      </div>
    </div>
  )
}

function PrintHistoryItem({ job }) {
  const { t, formatLocale } = useTranslation()
  const statusColors = {
    running: "border-yellow-500",
    completed: "border-[var(--brand-card-border)]",
    failed: "border-red-500",
    cancelled: "border-[var(--brand-card-border)]",
  }

  return (
    <div className={clsx('bg-[var(--brand-card-bg)] rounded-md p-3 md:p-4 border-l-4 border border-[var(--brand-card-border)]', statusColors[job.status] || 'border-l-[var(--brand-card-border)]')}>
      <div className="flex items-center justify-between">
        <div className="min-w-0 mr-2">
          <h4 className="font-medium truncate">{displayName(job, t('common.unnamed_print'))}</h4>
          <p className="text-sm text-[var(--brand-text-muted)] break-words">{job.printer_name} • {formatTime(job.started_at, formatLocale)}</p>
        </div>
        <div className="text-right min-w-0 [overflow-wrap:anywhere]">
          <div className="font-medium text-[var(--brand-primary)]">{formatDuration(job.duration_minutes)}</div>
          {job.recording_note && <p className="text-xs">{job.recording_note}</p>}
          {job.total_layers && <PrinterNumber as="p" className="text-xs text-[var(--brand-text-muted)]">{t('dashboard.layers', { count: job.total_layers })}</PrinterNumber>}
        </div>
      </div>
    </div>
  )
}


function AlertsWidget() {
  const { t } = useTranslation()
  const { data: summary } = useQuery({
    queryKey: ['alert-summary'],
    queryFn: alertsApi.currentSummary,
    refetchInterval: 60000,
  })

  if (!summary || summary.total === 0) return null

  const items = [
    { key: 'print_failed', count: summary.print_failed, icon: <XCircle size={14} className="text-[var(--status-failed)]" />, label: t('dashboard.failed', { count: summary.print_failed }) },
    { key: 'spool_low', count: summary.spool_low, icon: <AlertCircle size={14} className="text-amber-400" />, label: t('dashboard.low', { count: summary.spool_low }) },
    { key: 'maintenance_overdue', count: summary.maintenance_overdue, icon: <Wrench size={14} className="text-amber-400" />, label: t('dashboard.maintenance', { count: summary.maintenance_overdue }) },
  ].filter(i => i.count > 0)

  return (
    <div className="mb-6 md:mb-8 rounded-md border border-amber-600/30 bg-amber-950/20 p-4">
      <div className="flex flex-wrap gap-2 items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <AlertTriangle size={16} className="text-amber-400" />
          <span className="text-sm font-semibold text-amber-300">{t('alerts.current')}</span>
        </div>
        <Link
          to="/alerts"
          className="text-xs text-amber-400 hover:text-amber-300 transition-colors"
        >
          {t('dashboard.alert_history')}
        </Link>
      </div>
      <div className="space-y-1.5">
        {items.map(item => (
          <Link
            key={item.key}
            to={`/alerts?filter=current&alert_type=${item.key}`}
            className="flex items-center gap-2 w-full text-left hover:bg-amber-900/20 rounded-md px-2 py-1.5 transition-colors"
          >
            <span className="shrink-0">{item.icon}</span>
            <span className="text-sm text-amber-200">
              {item.label}
            </span>
          </Link>
        ))}
      </div>
    </div>
  )
}


function MaintenanceWidget() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { data: maintData } = useQuery({
    queryKey: ['maintenance-status'],
    queryFn: maintenance.getStatus,
    refetchInterval: 60000,
  })

  if (!maintData) return null

  // Find tasks that are overdue or approaching (>75% progress)
  const needsAttention = []
  maintData.forEach(printer => {
    printer.tasks?.forEach(task => {
      if (task.status === 'overdue' || task.progress_percent >= 75) {
        needsAttention.push({
          printerId: printer.printer_id,
          printerName: printer.printer_name,
          taskName: task.task_name,
          status: task.status,
          progress: task.progress_percent,
          detail: task.due_detail,
          hoursSince: task.hours_since_service,
          daysSince: task.days_since_service,
        })
      }
    })
  })

  if (needsAttention.length === 0) return null

  return (
    <div>
      <h2 className="font-semibold text-sm text-[var(--brand-text-primary)] mb-4 flex items-center gap-2">
        <Wrench size={18} className="text-purple-400" />
        {t('alerts.maintenance_due')}
      </h2>
      <div className="space-y-2">
        {needsAttention.slice(0, 6).map((item, i) => {
          const isOverdue = item.status === 'overdue'
          return (
            <div key={i} className={`bg-[var(--brand-card-bg)] rounded-md border p-3 cursor-pointer hover:border-[var(--brand-card-border)] transition-colors ${isOverdue ? 'border-red-800' : 'border-[var(--brand-card-border)]'}`} onClick={() => navigate('/maintenance')}>
              <div className="flex items-center justify-between mb-1">
                <span className="text-sm font-medium truncate">{item.printerName}</span>
                {isOverdue && <span className="text-xs bg-red-900/50 text-[var(--status-failed)] px-1.5 py-0.5 rounded-md font-medium">{t('dashboard.overdue')}</span>}
              </div>
              <div className="text-xs text-[var(--brand-text-secondary)] mb-2">{item.taskName}</div>
              <ProgressBar value={Math.min(item.progress, 100)} color={isOverdue ? 'red' : item.progress >= 90 ? 'yellow' : 'blue'} size="sm" />
              <div className="text-xs text-[var(--brand-text-muted)] mt-1">
                {item.detail ?? (item.hoursSince > 0
                  ? t('dashboard.service_hours', { count: item.daysSince, days: item.daysSince, hours: item.hoursSince.toFixed(0) })
                  : t('dashboard.service', { count: item.daysSince, days: item.daysSince }))}
              </div>
            </div>
          )
        })}
        {needsAttention.length > 6 && (
          <div className="text-xs text-[var(--brand-text-muted)] text-center py-1">{t('dashboard.more', { count: needsAttention.length - 6 })}</div>
        )}
      </div>
    </div>
  )
}

export default function Dashboard() {
  return useFoundry() ? <Floor /> : <ClassicDashboard />
}

function ClassicDashboard() {
  const { t } = useTranslation()
  const { hasFeature } = useLicense()
  const navigate = useNavigate()
  const queryClient = useQueryClient()

  const [cameraTarget, setCameraTarget] = useState(null)
  const { data: activeCameras } = useCameraList()
  const cameraIds = new Set((activeCameras || []).map(c => c.id))

  const { data: statsData, isLoading: statsLoading } = useQuery({ queryKey: ['stats'], queryFn: () => stats.get() })
  // "Completed today" is the farm's day (Settings > General); say so when this viewer's day differs.
  const { data: farmConfig } = useQuery({ queryKey: ['config'], queryFn: () => fetchAPI<any>('/config'), staleTime: 300000 })
  const farmDay = farmDayNote(farmConfig?.farm_timezone_effective?.zone, browserTimeZone(), new Date(), t)
  const { data: dashAlertSummary } = useQuery({ queryKey: ['dash-alert-summary'], queryFn: alertsApi.summary, refetchInterval: 60000 })
  const { data: printersData, isLoading: printersLoading } = useFleet()
  const { data: activeJobs, isLoading: jobsLoading } = useQuery({ queryKey: ['jobs', 'active'], queryFn: () => jobs.list() })
  const { data: allPrintJobs } = useQuery({ queryKey: ['print-jobs'], queryFn: () => printJobs.list({ limit: 20 }), refetchInterval: 30000 })

  // Split MQTT jobs into running vs completed
  const runningMqttJobs = allPrintJobs?.filter(j => j.status === 'running') || []
  const completedMqttJobs = allPrintJobs?.filter(j => j.status !== 'running') || []

  const jobMutErr = (message: (error: string) => string) => (err: Error) =>
    toast.error(message(err?.message || t('common.unknown_error')))

  const startJob = useMutation({
    mutationFn: jobs.start,
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['jobs'] }); queryClient.invalidateQueries({ queryKey: ['stats'] }) },
    onError: jobMutErr(error => t('dashboard.start_error', { error })),
  })

  const completeJob = useMutation({
    mutationFn: jobs.complete,
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['jobs'] }); queryClient.invalidateQueries({ queryKey: ['stats'] }) },
    onError: jobMutErr(error => t('dashboard.complete_error', { error })),
  })

  const cancelJob = useMutation({
    mutationFn: jobs.cancel,
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['jobs'] }); queryClient.invalidateQueries({ queryKey: ['stats'] }) },
    onError: jobMutErr(error => t('dashboard.cancel_error', { error })),
  })

  // Calculate currently printing count (scheduled jobs + MQTT running)
  const currentlyPrinting = statsData?.jobs?.printing || 0

  // --- Task B: Change highlighting for stat cards ---
  const statValues = {
    printing: currentlyPrinting,
    scheduled: statsData?.jobs?.scheduled || 0,
    pending: statsData?.jobs?.pending || 0,
    completed_today: statsData?.jobs?.completed_today || 0,
    active_alerts: dashAlertSummary?.total || 0,
    maintenance_due: dashAlertSummary?.maintenance_overdue || 0,
  }

  const prevStatsRef = useRef(null)
  const [highlightedKeys, setHighlightedKeys] = useState(new Set<string>())
  const highlightTimerRef = useRef(null)

  const computeChangedKeys = useCallback((prev, current) => {
    if (!prev) return new Set<string>()
    const changed = new Set<string>()
    for (const key of Object.keys(current)) {
      if (prev[key] !== current[key]) {
        changed.add(key)
      }
    }
    return changed
  }, [])

  useEffect(() => {
    const changed = computeChangedKeys(prevStatsRef.current, statValues)
    prevStatsRef.current = { ...statValues }

    if (changed.size > 0) {
      setHighlightedKeys(changed)
      if (highlightTimerRef.current) {
        clearTimeout(highlightTimerRef.current)
      }
      highlightTimerRef.current = setTimeout(() => {
        setHighlightedKeys(new Set())
      }, 1500)
    }

    return () => {
      if (highlightTimerRef.current) {
        clearTimeout(highlightTimerRef.current)
      }
    }
  }, [
    statValues.printing,
    statValues.scheduled,
    statValues.pending,
    statValues.completed_today,
    statValues.active_alerts,
    statValues.maintenance_due,
    computeChangedKeys,
  ])

  const highlightClass = (key) =>
    clsx(highlightedKeys.has(key) && 'ring-2 ring-[var(--brand-primary)]/50 transition-all duration-1000')

  const isLoading = statsLoading || printersLoading || jobsLoading

  if (isLoading) {
    return (
      <div className="p-4 md:p-6 flex items-center justify-center min-h-[50vh]">
        <Loader2 size={24} className="animate-spin text-[var(--brand-text-muted)]" />
      </div>
    )
  }

  return (
    <div className="p-4 md:p-6">
      <SystemNoticesBanner />
      <PageHeader icon={LayoutDashboard} title={t('dashboard.title')} subtitle={t('dashboard.overview')}>
        {farmConfig?.attended_hours?.enabled && hasFeature('visit_list') && <Button variant="secondary" onClick={() => navigate('/visit')}>{t('window.visit')}</Button>}
        <Button variant="secondary" size="md" icon={Monitor} onClick={() => navigate('/tv')}>
          {t('dashboard.tv')}
        </Button>
      </PageHeader>

      <SectionErrorBoundary>
        <GettingStartedChecklist />
      </SectionErrorBoundary>

      <SectionErrorBoundary>
        <AlertsWidget />
      </SectionErrorBoundary>

      <SectionErrorBoundary>
        <PrintNextCard />
        <UnaccountedFilament />
      </SectionErrorBoundary>

      <SectionErrorBoundary>
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-2 md:gap-3 mb-6 md:mb-8">
          <StatCard label={t('dashboard.active_prints')} value={currentlyPrinting} icon={Play} color="green" onClick={() => navigate('/jobs?status=printing')} className={highlightClass('printing')} />
          <StatCard label={t('jobs.scheduled')} value={statValues.scheduled} icon={Clock} color="blue" onClick={() => navigate('/timeline')} className={highlightClass('scheduled')} />
          <StatCard label={t('jobs.pending')} value={statValues.pending} icon={AlertCircle} color="amber" onClick={() => navigate('/jobs?status=pending')} className={highlightClass('pending')} />
          <StatCard label={t('dashboard.completed_today') + (farmDay ? ` (${farmDay})` : '')} value={statValues.completed_today} icon={CheckCircle} color="default" className={highlightClass('completed_today')} />
          <Link to="/alerts?filter=dashboard" className="min-w-0 [overflow-wrap:anywhere]">
            <StatCard label={t('dashboard.alerts')} value={statValues.active_alerts} icon={AlertTriangle} color="red" className={clsx('h-full', highlightClass('active_alerts'))} />
          </Link>
          <StatCard label={t('alerts.maintenance_due')} value={statValues.maintenance_due} icon={Activity} color="purple" onClick={() => navigate('/maintenance')} className={highlightClass('maintenance_due')} />
        </div>
      </SectionErrorBoundary>

      <div className="space-y-6 md:space-y-8">
        {/* Printers — full width */}
        <SectionErrorBoundary>
          <div>
            <h2 className="font-semibold text-sm text-[var(--brand-text-primary)] mb-4">{t('printers.title')}</h2>
            <div data-capture="fleet-grid" className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
              {printersData?.map((printer) => (
                <PrinterCard
                  key={printer.id}
                  printer={printer}
                  hasCamera={cameraIds.has(printer.id)}
                  onCameraClick={setCameraTarget}
                  activeJob={runningMqttJobs.find(j => j.printer_id === printer.id)}
                  onClick={() => navigate('/printers')}
                />
              ))}
              {(!printersData || printersData.length === 0) && (
                <div className="col-span-full bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)]">
                  <EmptyState title={t('dashboard.empty')} description={t('dashboard.begin')}>
                    {canDo('printers.add') && <Button onClick={() => navigate('/printers')}>{t('dashboard.add')}</Button>}
                  </EmptyState>
                </div>
              )}
            </div>
          </div>
        </SectionErrorBoundary>

        {/* Scheduled Jobs — full width */}
        <SectionErrorBoundary>
          <div>
            <div className="flex items-center justify-between mb-4">
              <h2 className="font-semibold text-sm text-[var(--brand-text-primary)]">{t('dashboard.scheduled')}</h2>
              {activeJobs?.filter(j => ['scheduled', 'pending'].includes(j.status)).length > 12 && (
                <a href="/jobs" className="text-xs text-[var(--brand-primary)] hover:text-[var(--brand-primary)] transition-colors">{t('dashboard.view')}</a>
              )}
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
              {activeJobs?.filter(j => ['scheduled', 'pending'].includes(j.status))
                .slice(0, 12)
                .map((job) => (
                  <JobQueueItem
                    key={job.id}
                    job={job}
                    onStart={(id) => startJob.mutate(id)}
                    onComplete={(id) => completeJob.mutate(id)}
                    onCancel={(id) => cancelJob.mutate(id)}
                  />
                ))}
            </div>
            {(!activeJobs || activeJobs.filter(j => ['scheduled', 'pending'].includes(j.status)).length === 0) && (
              <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)]">
                <EmptyState title={t('dashboard.none')} />
              </div>
            )}
          </div>
        </SectionErrorBoundary>

        {/* Recent Prints — full width */}
        <SectionErrorBoundary>
          <div>
            <h2 className="font-semibold text-sm text-[var(--brand-text-primary)] mb-4">{t('dashboard.recent')}</h2>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
              {completedMqttJobs.slice(0, 12).map((job) => <PrintHistoryItem key={job.id} job={job} />)}
            </div>
            {completedMqttJobs.length === 0 && (
              <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)]">
                <EmptyState title={t('dashboard.no_history')} />
              </div>
            )}
          </div>
        </SectionErrorBoundary>

        {/* Maintenance */}
        <SectionErrorBoundary>
          <MaintenanceWidget />
        </SectionErrorBoundary>
      </div>

      {cameraTarget && <CameraModal printer={cameraTarget} onClose={() => setCameraTarget(null)} />}
    </div>
  )
}
