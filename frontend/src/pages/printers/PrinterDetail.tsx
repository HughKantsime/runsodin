import { requestMessage } from '../../i18n/requestError'
import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import PrintTimeComparison from '../../components/printers/PrintTimeComparison'
import LivePrintValues, { useTelemetryAge } from '../../components/printers/LivePrintValues'
import { controlActivity } from '../../utils/printControl'
import { PrintControls } from '../../components/printers/PrintControls'
import PlateCleared from '../../components/printers/PlateCleared'
import { FilamentSlotsPanel } from '../../components/printers/PrinterPanels'
import { optInApplies, supportLevelOfPrinter } from '../../utils/supportLevels'
import { useState } from 'react'
import { canDo, getCurrentUser } from '../../permissions'
import SkipObjectsDialog from '../../components/printers/SkipObjectsDialog'
import PrintFailureControl from '../../components/jobs/PrintFailureControl'
import ActiveHms from '../../components/printers/ActiveHms'
import PrinterDetectionLink from '../../components/printers/PrinterDetectionLink'
import PrinterNumber from '../../components/ui/PrinterNumber'
import { useFoundry } from '../../hooks/themePreferences'
import { PrinterStatusBadge } from '../../components/ui/StatusBadge'
import { PrinterDetailOverview } from '../../components/foundry/PrinterSurfaces'
import { displayName } from '../../utils/displayName'
import { PrinterCircuit } from '../../components/admin/PowerCircuits'
import AvailableHours from '../../components/printers/AvailableHours'
import MaintenanceBanner from '../../components/printers/MaintenanceBanner'
import PlannedMaintenance from '../../components/printers/PlannedMaintenance'
import PrinterMaintenanceHistory from '../../components/printers/PrinterMaintenanceHistory'
import InstalledNozzles from '../../components/printers/InstalledNozzles'
import PlugEnergyLine from '../../components/printers/PlugEnergyLine'
import PowerBlockerCard from '../../components/printers/PowerBlockerCard'
import AmsDryingControls from '../../components/printers/AmsDryingControls'
import TraySettings from '../../components/printers/TraySettings'
import PauseCause from '../../components/printers/PauseCause'
import { SupportLevelBadge, ExperimentalOptIn } from '../../components/printers/SupportLevel'
import { IdleS1StartNext } from '../../components/printers/StartNextPanel'
import { useParams, useNavigate, useLocation } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, Printer, Thermometer, Clock, Wifi, WifiOff, Activity } from 'lucide-react'
import { printers, printerTelemetry, printJobs } from '../../api'
import { connectionFailureMessage, durationLabel, isActivePrintState, isRackPrinter, isH3C, isP3C, isOnline, parseServerDate } from '../../utils/shared'
import { PageHeader, Card, StatCard, StatusBadge, Button } from '../../components/ui'


function formatDuration(seconds: number, t: Translate) {
  if (!seconds || seconds <= 0) return '--'
  return durationLabel(Math.floor(seconds / 60), t)
}

function formatEta(minutes: number, age: string, t: Translate) {
  if (minutes == null || minutes < 0) return '--' + age
  const rounded = Math.round(minutes)
  const time = rounded >= 60 ? t('detail.hours', { hours: Math.floor(rounded / 60), minutes: rounded % 60 })
    : t('detail.minutes', { minutes: rounded })
  return t('detail.remaining', { time, age })
}


export default function PrinterDetail() {
  const { t, formatLocale } = useTranslation()
  const foundry = useFoundry()
  const { id } = useParams()
  const navigate = useNavigate()
  const [skipOpen, setSkipOpen] = useState(false)

  const { data: printer, isLoading, error } = useQuery({
    queryKey: ['printer', id],
    queryFn: () => printers.get(id),
    refetchInterval: 5000,
  })

  const { data: telemetry } = useQuery({
    queryKey: ['printer-telemetry', id],
    queryFn: () => printerTelemetry.get(id, 1),
    refetchInterval: 10000,
    enabled: !!printer,
  })

  const { data: recentJobs } = useQuery({
    queryKey: ['printer-jobs', id],
    queryFn: () => printJobs.list({ printer_id: id, limit: 10 }),
    refetchInterval: 15000,
    enabled: !!printer,
  })

  const age = useTelemetryAge(printer?.telemetry_at)
  if (isLoading) {
    return (
      <div className="p-4 md:p-6">
        <div className="flex items-center gap-3 mb-6">
          <div className="h-8 w-8 bg-[var(--brand-input-bg)] rounded-md animate-pulse" />
          <div className="h-6 w-48 bg-[var(--brand-input-bg)] rounded-md animate-pulse" />
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          {[1, 2, 3].map(i => (
            <div key={i} className="h-24 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md animate-pulse" />
          ))}
        </div>
      </div>
    )
  }

  if (error || !printer) {
    return (
      <div className="p-4 md:p-6">
        <Button variant="ghost" size="sm" icon={ArrowLeft} onClick={() => navigate('/printers')}>
          {t('detail.back')}
        </Button>
        <Card className="mt-4 text-center py-12">
          <p className="text-sm" style={{ color: 'var(--brand-text-secondary)' }}>
            {error ? t('detail.failed', { error: requestMessage(error, t) ?? '' }) : t('detail.missing')}
          </p>
        </Card>
      </div>
    )
  }

  const rack = isRackPrinter(printer)
  const online = isOnline(printer)
  const connectionHelp = !online && printer.connection_issue && (
    <p className="col-span-full text-sm">{connectionFailureMessage(printer.connection_issue, printer.api_type ?? 'bambu', null, t)}</p>
  )
  const activePrint = isActivePrintState(printer)
  // Only a running job has a name; an idle printer shows no Current Job block.
  const reportedJob = printer.current_job || printer.job_name
  const currentJobName = printer.current_print_display_name || reportedJob
    ? displayName({ display_name: printer.current_print_display_name, job_name: reportedJob }, t('common.unnamed_print')) : null
  const nozzleTemp = printer.nozzle_temp ?? printer.temperatures?.nozzle ?? null
  const bedTemp = printer.bed_temp ?? printer.temperatures?.bed ?? null
  const etaMinutes = printer.mc_remaining_time
  const jobList = Array.isArray(recentJobs) ? recentJobs : recentJobs?.items || []

  return (
    <div className="p-4 md:p-6 max-w-6xl mx-auto [overflow-wrap:anywhere]">
      {/* Back button */}
      <div className="mb-4">
        <Button variant="ghost" size="sm" icon={ArrowLeft} onClick={() => navigate('/printers')}>
          {t('detail.back')}
        </Button>
      </div>

      {/* Header */}
      <PageHeader icon={Printer} title={printer.name} helpLabel={t('detail.help_title')} subtitle={`${printer.type || t('common.printer')} ${printer.ip ? '@ ' + printer.ip : ''}`}>
        <SupportLevelBadge printer={printer} />
        {foundry ? <PrinterStatusBadge localized printer={printer} /> : <StatusBadge localized status={online ? (currentJobName ? 'printing' : 'active') : 'error'} />}
      </PageHeader>
      {foundry && connectionHelp}

      {printer.real_print_times && <PrintTimeComparison {...printer.real_print_times} />}
      {!foundry && <PlateCleared printer={printer} />}
      <ExperimentalOptIn printer={printer} />
      {isH3C(printer) && !printer.unidentified_rack && printer.support_source && <p className="text-sm">{printer.support_source}</p>}
      <PauseCause printer={printer} />
      {!foundry && <ActiveHms printer={printer} />}
      <PrinterDetectionLink printer={printer} />
      {!isP3C(printer) && !printer.unidentified_rack && printer.api_type === 'bambu' && <TraySettings key={`${printer.id}-${rack}`} printerId={printer.id} rack={rack} printer={printer} />}
      {foundry && <PrinterDetailOverview printer={printer} />}
      {(!foundry || rack) && <div className="mb-6"><FilamentSlotsPanel printer={printer} rackDetail={rack} /></div>}
      <AmsDryingControls key={printer.id} printer={printer} />
      {!printer.unidentified_rack && online && controlActivity(printer) && printer.api_type === 'bambu'
        && canDo('printers.edit') && ['operator', 'admin'].includes(getCurrentUser()?.role || '') && (
        <div className="mb-4"><Button variant="secondary" className="min-h-11" onClick={() => setSkipOpen(true)}>{t('skip.title')}</Button></div>
      )}
      {skipOpen && <SkipObjectsDialog key={printer.id} printerId={printer.id} onClose={() => setSkipOpen(false)} />}

      {!foundry && connectionHelp && <div className="mb-3">{connectionHelp}</div>}
      <DetailPresentation foundry={foundry}>
      {/* Stats row */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 md:gap-4 mb-6">
        <StatCard
          label={t('common.status')}
          value={online ? t('printers.online') : t('printers.offline')}
          icon={online ? Wifi : WifiOff}
          color={online ? 'green' : 'red'}
        />
        <StatCard
          label={t('detail.nozzle')}
          value={nozzleTemp != null ? `${Math.round(nozzleTemp)}\u00B0C` : '--'}
          icon={Thermometer}
          color={nozzleTemp > 200 ? 'amber' : 'blue'}
        />
        <StatCard
          label={t('detail.bed')}
          value={bedTemp != null ? `${Math.round(bedTemp)}\u00B0C` : '--'}
          icon={Thermometer}
          color={bedTemp > 50 ? 'amber' : 'blue'}
        />
        <StatCard
          label={t('detail.eta')}
          value={activePrint && etaMinutes != null ? <span className={age ? 'text-[var(--brand-text-muted)]' : undefined}>{formatEta(etaMinutes, age, t)}</span> : '--'}
          icon={Clock}
          color="purple"
        />
      </div>

      <MaintenanceBanner printerId={Number(id)} editable />
      <PlannedMaintenance printer={printer} />
      <PrinterMaintenanceHistory key={printer.id} printerId={printer.id} />
      <PrinterCircuit printerId={Number(id)} />
      <AvailableHours key={`hours-${id}`} printerId={Number(id)} />
      {printer.plug_type === 'mqtt' && <PlugEnergyLine printerId={Number(id)} />}
      <PowerBlockerCard key={id} printerId={Number(id)} />

      {/* Current Job */}
      <Card className="mb-6">
        <h2 className="text-sm font-medium mb-3" style={{ color: 'var(--brand-text-muted)' }}>
          {t('detail.current')}
        </h2>
        {activePrint ? (
          <div>
            {currentJobName && <p className="mb-2 text-sm font-medium">{currentJobName}</p>}
            {!foundry && <LivePrintValues printer={printer} />}
          </div>
        ) : (
          <p className="text-sm" style={{ color: 'var(--brand-text-muted)' }}>
            {t('detail.inactive')}
          </p>
        )}
        {!foundry && controlActivity(printer) && <PrintControls printer={printer} inline />}
      </Card>

      </DetailPresentation>
      <ExperimentalFeatures printer={printer} foundry={foundry} />
      {!rack && <InstalledNozzles nozzles={printer.installed_nozzles} />}

      {/* Telemetry */}
      {telemetry && Array.isArray(telemetry) && telemetry.length > 0 && (
        <Card className="mb-6">
          <h2 className="text-sm font-medium mb-3" style={{ color: 'var(--brand-text-muted)' }}>
            {t('detail.telemetry')}
          </h2>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
            {telemetry.slice(-1).map((point, i) => (
              <div key={i} className="space-y-1">
                {point.nozzle_temp != null && (
                  <div className="flex flex-wrap gap-1 justify-between">
                    <span style={{ color: 'var(--brand-text-muted)' }}>{t('printers.nozzle_temp')}</span>
                    <span className="font-mono" style={{ color: 'var(--brand-text-primary)' }}>{Math.round(point.nozzle_temp)}°C</span>
                  </div>
                )}
                {point.bed_temp != null && (
                  <div className="flex flex-wrap gap-1 justify-between">
                    <span style={{ color: 'var(--brand-text-muted)' }}>{t('printers.bed_temp')}</span>
                    <span className="font-mono" style={{ color: 'var(--brand-text-primary)' }}>{Math.round(point.bed_temp)}°C</span>
                  </div>
                )}
                {point.fan_speed != null && (
                  <div className="flex flex-wrap gap-1 justify-between">
                    <span style={{ color: 'var(--brand-text-muted)' }}>{t('detail.fan')}</span>
                    <PrinterNumber as="span" style={{ color: 'var(--brand-text-primary)' }}>{point.fan_speed}%</PrinterNumber>
                  </div>
                )}
                {point.speed != null && (
                  <div className="flex flex-wrap gap-1 justify-between">
                    <span style={{ color: 'var(--brand-text-muted)' }}>{t('detail.speed')}</span>
                    <PrinterNumber as="span" style={{ color: 'var(--brand-text-primary)' }}>{point.speed}%</PrinterNumber>
                  </div>
                )}
              </div>
            ))}
          </div>
        </Card>
      )}

      <IdleS1StartNext printer={printer} />

      {/* Printer Info */}
      <Card className="mb-6">
        <h2 className="text-sm font-medium mb-3" style={{ color: 'var(--brand-text-muted)' }}>
          {t('detail.info')}
        </h2>
        <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-8 gap-y-2 text-sm">
          {printer.name && (
            <>
              <dt style={{ color: 'var(--brand-text-muted)' }}>{t('common.name')}</dt>
              <dd style={{ color: 'var(--brand-text-primary)' }}>{printer.name}</dd>
            </>
          )}
          {printer.type && (
            <>
              <dt style={{ color: 'var(--brand-text-muted)' }}>{t('common.type')}</dt>
              <dd style={{ color: 'var(--brand-text-primary)' }}>{printer.type}</dd>
            </>
          )}
          {printer.ip && (
            <>
              <dt style={{ color: 'var(--brand-text-muted)' }}>{t('detail.ip')}</dt>
              <dd className="font-mono" style={{ color: 'var(--brand-text-primary)' }}>{printer.ip}</dd>
            </>
          )}
          {printer.model && (
            <>
              <dt style={{ color: 'var(--brand-text-muted)' }}>{t('printers.model')}</dt>
              <dd style={{ color: 'var(--brand-text-primary)' }}>{printer.model}</dd>
            </>
          )}
          {printer.serial && (
            <>
              <dt style={{ color: 'var(--brand-text-muted)' }}>{t('detail.serial')}</dt>
              <dd className="font-mono" style={{ color: 'var(--brand-text-primary)' }}>{printer.serial}</dd>
            </>
          )}
          {printer.firmware_version && (
            <>
              <dt style={{ color: 'var(--brand-text-muted)' }}>{t('detail.firmware')}</dt>
              <dd className="min-w-0 [overflow-wrap:anywhere]" style={{ color: 'var(--brand-text-primary)' }}>
                {printer.firmware_since ? t('detail.firmware_since', {
                  version: printer.firmware_version,
                  date: parseServerDate(printer.firmware_since).toLocaleDateString(formatLocale, { month: 'short', day: 'numeric', year: 'numeric' }),
                }) : printer.firmware_version}
                {printer.firmware_update && <div>{t('detail.firmware_update', { version: printer.firmware_update })}</div>}
              </dd>
            </>
          )}
        </dl>
      </Card>

      {/* Recent Job History */}
      <Card>
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-sm font-medium" style={{ color: 'var(--brand-text-muted)' }}>
            {t('detail.recent')}
          </h2>
          <Activity size={16} style={{ color: 'var(--brand-text-muted)' }} />
        </div>
        {jobList.length > 0 ? (
          <div className="space-y-2">
            {jobList.slice(0, 10).map(job => (
              <div
                key={job.id}
                className="flex flex-wrap gap-2 items-center justify-between py-2 border-b border-[var(--brand-card-border)] last:border-0"
              >
                <div className="flex-1 min-w-0">
                  <p className="text-sm truncate" style={{ color: 'var(--brand-text-primary)' }}>
                    {job.display_name || job.job_name || job.file_name || job.name || t('common.untitled')}
                  </p>
                  <p className="text-xs" style={{ color: 'var(--brand-text-muted)' }}>
                    {job.started_at ? parseServerDate(job.started_at).toLocaleDateString(formatLocale) : ''}
                    {job.duration ? ` \u2022 ${formatDuration(job.duration, t)}` : ''}
                  </p>
                </div>
                <PrintFailureControl outcomeAnswer={job.outcome_answer} outcomeAllowed={job.outcome_answer_allowed} canCorrect={job.failure_correction_allowed} printId={job.id} status={job.status} endedAt={job.ended_at} correction={job.failure_correction} />
                <StatusBadge localized status={job.status || 'pending'} size="sm" kind="job" />
              </div>
            ))}
          </div>
        ) : (
          <p className="text-sm py-4 text-center" style={{ color: 'var(--brand-text-muted)' }}>
            {t('detail.empty')}
          </p>
        )}
      </Card>
    </div>
  )
}

function DetailPresentation({ foundry, children }) {
  const { t } = useTranslation()
  const { hash } = useLocation()
  return foundry ? <details className="f-management" open={hash === '#dispatch-recovery' || undefined}><summary>{t('detail.recovery')}</summary>{children}</details> : <>{children}</>
}


function ExperimentalFeatures({ printer, foundry }) {
  const { t } = useTranslation()
  const { hash } = useLocation()
  if (supportLevelOfPrinter(printer) !== 'supported' || !optInApplies(printer.api_type)) return null
  const id = `experimental-opt-in-${printer.id}`
  return <details id={id} className={foundry ? 'f-management' : 'mb-6 border border-[var(--brand-card-border)] rounded-md text-[var(--brand-text-primary)]'} open={hash === `#${id}` || undefined}>
    <summary className={foundry ? undefined : 'p-4 cursor-pointer text-sm'}>{t('detail.experimental')}</summary>
    <ExperimentalOptIn printer={printer} capabilities />
  </details>
}
