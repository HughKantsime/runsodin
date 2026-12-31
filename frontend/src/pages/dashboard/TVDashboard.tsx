import type { DisplayClient, DisplayRead } from '../../api/display'
import { useTranslation } from '../../contexts/I18nContext'
import ActiveHms from '../../components/printers/ActiveHms'
import { useFoundry } from '../../hooks/themePreferences'
import { classicPrinterState, printerStateDot, printerStateLabel } from '../../utils/classicPrinterState'
import { hmsFaults } from '../../utils/hms'
import PageState from '../../components/ui/PageState'
import { displayName } from '../../utils/displayName'
import CameraFallback from '../../components/printers/CameraFallback'
import React, { useState, useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { VideoOff, X, AlertTriangle, ChevronLeft, ChevronRight, Loader2 } from 'lucide-react'
import { useBranding } from '../../BrandingContext'
import { printers as printersApi, alerts as alertsApi } from '../../api'
import { isOnline, isActivePrintState } from '../../utils/shared'
import useCameraPicture, { cameraLabel } from '../../hooks/useCameraPicture'

const CARDS_PER_PAGE = 12

function TVCameraStream({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { videoRef, fallbackProps, noPicture, status, stalled } = useCameraPicture(cameraId)

  return (
    <div className="relative w-full h-full bg-black">
      <video ref={videoRef} autoPlay playsInline muted className="w-full h-full object-contain" />
      <CameraFallback {...fallbackProps} />
      {status === 'connecting' && (
        <div className="absolute inset-0 flex items-center justify-center">
          <div className="text-[var(--brand-text-muted)] text-xs animate-pulse">{t('cameraView.connecting')}</div>
        </div>
      )}
      {status === 'error' && (
        <div className="absolute inset-0 flex items-center justify-center">
          {noPicture ? <span className="p-2 text-center text-xs text-white">{noPicture}</span> : <VideoOff size={24} className="text-[var(--brand-text-muted)]" />}
        </div>
      )}
      {stalled && <span role="status" className="absolute top-1.5 left-1.5 bg-black/80 text-white text-xs p-1">{stalled}</span>}
      {!stalled && status === 'live' && (
        <div className="absolute top-1.5 right-1.5">
          <div className="w-1.5 h-1.5 bg-[var(--status-completed)] rounded-full animate-pulse" />
        </div>
      )}
    </div>
  )
}

function TVPrinterCard({ printer, display }: { printer: any; display?: DisplayClient }) {
  const { t } = useTranslation()
  const foundry = useFoundry()
  const isPrinting = isActivePrintState(printer)
  const fault = hmsFaults(printer.hms_errors)[0]
  const hasCamera = (!display || display.cameras) && printer.camera_url && printer.camera_enabled !== false
  const progress = printer.mc_percent || 0
  const remaining = printer.mc_remaining_time
  // displayName never returns empty; show a job line only when the printer reports one.
  const jobName = printer.current_print_display_name || printer.gcode_file
    ? displayName({ display_name: printer.current_print_display_name, filename: printer.gcode_file }, t('common.unnamed_print')) : null

  const formatTime = (minutes) => {
    if (!minutes) return ''
    if (minutes < 60) return t('detail.minutes', { minutes: Math.round(minutes) })
    return t('detail.hours', { hours: Math.floor(minutes / 60), minutes: Math.round(minutes % 60) })
  }

  const state = foundry
    ? fault ? 'error' : isPrinting ? 'printing' : isOnline(printer) ? 'idle' : 'offline'
    : classicPrinterState(printer)

  return (
    <div
      data-testid="tv-printer-card"
      data-printer-id={printer.id}
      data-printer-name={printer.name}
      className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] overflow-hidden flex flex-col"
    >
      {/* Camera thumbnail */}
      {hasCamera && display ? (
        <div className="relative aspect-video">
          <CameraFallback cameraId={printer.id} active displayId={display.id} />
        </div>
      ) : hasCamera ? (
        <div className="aspect-video">
          <TVCameraStream cameraId={printer.id} />
        </div>
      ) : (
        <div className="aspect-video bg-[var(--brand-content-bg)] flex items-center justify-center">
          <VideoOff size={32} className="text-[var(--brand-text-muted)]" />
        </div>
      )}

      {/* Printer info */}
      <div className="p-3 flex-1 flex flex-col">
        <div className="flex items-center justify-between mb-2">
          <h3 className="font-display font-bold text-lg [overflow-wrap:anywhere]">{hasCamera ? cameraLabel(printer) : printer.nickname || printer.name}</h3>
          <div className="flex items-center gap-1.5 shrink-0">
            <div className={`w-2.5 h-2.5 rounded-full ${printerStateDot[state]}`} />
            <span data-testid="tv-printer-status" className={state === 'paused' ? 'text-sm text-[var(--status-warning)]' : 'text-sm text-[var(--brand-text-secondary)]'}>{printerStateLabel(state, t)}</span>
          </div>
        </div>

        <ActiveHms printer={printer} noticesOnly />
        {isPrinting && (
          <div className="mt-auto">
            {jobName && <p data-testid="tv-printer-job" className="text-sm text-[var(--brand-text-secondary)] truncate mb-2">{jobName}</p>}
            <div className="flex items-center justify-between mb-1.5">
              <span data-testid="tv-printer-progress" className="text-2xl font-bold font-mono text-[var(--status-completed)] tabular-nums">{progress}%</span>
              {remaining && <span className="text-sm text-[var(--brand-text-muted)]">{t('display.eta', { time: formatTime(remaining) })}</span>}
            </div>
            <div className="w-full bg-[var(--brand-input-bg)] rounded-full h-3" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-label={t('floor.progress')} aria-valuenow={Math.round(Math.min(Number(progress) || 0, 100))}>
              <div className="bg-[var(--status-completed)] h-3 rounded-full transition-all duration-500" style={{ width: `${progress}%` }} />
            </div>
          </div>
        )}

        {fault && (!isPrinting || state === 'paused') && (
          <div className="mt-auto flex items-center gap-2 text-[var(--status-failed)] text-sm">
            <AlertTriangle size={14} />
            <span className="truncate">{fault.code || t('common.error')}</span>
          </div>
        )}
      </div>
    </div>
  )
}

async function displayData<T>(display: DisplayClient, path: DisplayRead): Promise<T> {
  const result = await display.request(path)
  if (!result.ok) throw new Error()
  return result.json()
}

export default function TVDashboard({ display }: { display?: DisplayClient }) {
  const { t, formatLocale } = useTranslation()
  const navigate = useNavigate()
  const branding = useBranding()
  const foundry = useFoundry()
  const [currentTime, setCurrentTime] = useState(new Date())
  const [page, setPage] = useState(0)

  // Clock
  useEffect(() => {
    const interval = setInterval(() => setCurrentTime(new Date()), 1000)
    return () => clearInterval(interval)
  }, [])

  // Escape to exit
  useEffect(() => {
    if (display) return
    const handleKey = (e) => {
      if (e.key === 'Escape') navigate('/')
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [navigate, display])

  const autoPageTimerRef = useRef(null)

  // Data
  const { data: printerList, isLoading: printersLoading, isError: printersError, refetch: retryPrinters } = useQuery({
    queryKey: ['printers', 'active'],
    queryFn: (): ReturnType<typeof printersApi.list> => display
      ? displayData(display, '/printers?active_only=true') : printersApi.list(true),
    refetchInterval: 15000,
  })

  const { data: alertSummary, isError: alertsError, isLoading: alertsLoading } = useQuery({
    queryKey: ['alert-summary-tv'],
    queryFn: (): ReturnType<typeof alertsApi.summary> => display
      ? displayData(display, '/alerts/summary') : alertsApi.summary(),
    refetchInterval: 60000,
  })

  const allPrinters = printerList || []
  const totalPages = Math.max(1, Math.ceil(allPrinters.length / CARDS_PER_PAGE))
  let printingCount = 0
  let pausedCount = 0
  let errorCount = 0
  for (const printer of allPrinters) {
    if (foundry) {
      if (isActivePrintState(printer)) printingCount++
      if (hmsFaults(printer.hms_errors).length) errorCount++
    } else {
      const state = classicPrinterState(printer)
      if (state === 'printing') printingCount++
      if (state === 'paused') pausedCount++
      if (state === 'error') errorCount++
    }
  }
  const unreadAlerts = alertSummary?.total ?? 0

  // Reset and restart auto-pagination timer
  const resetAutoPage = React.useCallback(() => {
    if (autoPageTimerRef.current) clearInterval(autoPageTimerRef.current)
    if (totalPages <= 1) return
    autoPageTimerRef.current = setInterval(() => {
      setPage(p => (p + 1) % totalPages)
    }, 30000)
  }, [totalPages])

  // Auto-pagination
  useEffect(() => {
    resetAutoPage()
    return () => { if (autoPageTimerRef.current) clearInterval(autoPageTimerRef.current) }
  }, [resetAutoPage])

  // Reset page if it's out of bounds
  useEffect(() => {
    if (page >= totalPages) setPage(0)
  }, [page, totalPages])

  const visiblePrinters = allPrinters.slice(page * CARDS_PER_PAGE, (page + 1) * CARDS_PER_PAGE)

  return (
    <div className="fixed inset-0 bg-[var(--brand-content-bg)] flex flex-col">
      {/* Header */}
      <div className="flex items-center justify-between px-6 py-3 border-b border-[var(--brand-card-border)] shrink-0">
        <div className={foundry ? 'flex items-center gap-6' : 'flex items-center gap-6 min-w-0'}>
          <h1 className="font-display font-bold text-xl" style={{ color: 'var(--brand-accent, #6d8af0)' }}>
            {branding.app_name || 'O.D.I.N.'}
          </h1>
          {/* Classic adds a Paused count: on a phone the counts go under each other instead of pushing the clock off the page. */}
          <div className={foundry ? 'flex items-center gap-4 text-sm' : 'flex flex-wrap items-center gap-x-4 gap-y-0.5 text-sm min-w-0'}>
            {!printersLoading && !printersError && <span className="text-[var(--status-completed)] font-medium">{t('display.printing', { printing: printingCount, total: allPrinters.length })}</span>}
            {!printersError && pausedCount > 0 && <span className="text-[var(--status-warning)] font-medium">{t('display.paused', { count: pausedCount })}</span>}
            {!printersError && errorCount > 0 && <span className="text-[var(--status-failed)] font-medium">{t('display.errors', { count: errorCount })}</span>}
          </div>
        </div>
        <div className={foundry ? 'flex items-center gap-6' : 'flex items-center gap-6 shrink-0'}>
          <div className="text-right">
            <div className="font-mono text-xl text-[var(--brand-text-primary)] tabular-nums">
              {currentTime.toLocaleTimeString(formatLocale, { hour: '2-digit', minute: '2-digit' })}
            </div>
            <div className="text-xs text-[var(--brand-text-muted)]">
              {currentTime.toLocaleDateString(formatLocale, { weekday: 'short', month: 'short', day: 'numeric' })}
            </div>
          </div>
          {!display && <button
            onClick={() => navigate('/')}
            className="p-1.5 text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)] transition-colors rounded-md"
            title={t('display.exit')}
          >
            <X size={18} />
          </button>}
        </div>
      </div>

      {/* Printer grid */}
      <div className="flex-1 overflow-hidden p-4">
        {printersError ? (
          <PageState kind="error" role="alert" className="flex flex-col items-center justify-center gap-3 h-full">
            <p>{t('cameraView.printer_data_unavailable')}</p>
            <button onClick={() => retryPrinters()} className="underline">{t('cameraView.retry_printer_data')}</button>
          </PageState>
        ) : printersLoading ? (
          <PageState kind="loading" role="status" className="flex items-center justify-center gap-2 h-full">
            <span>{t('display.printers')}</span>
            <Loader2 size={32} className="animate-spin text-[var(--brand-text-muted)]" />
          </PageState>
        ) : (
          <div className="grid gap-3 h-full" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))' }}>
            {visiblePrinters.map(printer => (
              <TVPrinterCard key={printer.id} printer={printer} display={display} />
            ))}
          </div>
        )}
      </div>

      {/* Stats bar */}
      <div className="flex items-center justify-between px-6 py-2.5 border-t border-[var(--brand-card-border)] shrink-0 text-sm">
        <div className="flex items-center gap-6 text-[var(--brand-text-secondary)]">
          {alertsError && <span>{t('display.unavailable')}</span>}
          {alertsLoading && <span>{t('display.loading')}</span>}
          {!alertsError && !alertsLoading && unreadAlerts > 0 && (
            <span className="text-amber-400">{t('display.alerts', { count: unreadAlerts })}</span>
          )}
          {!alertsError && !alertsLoading && unreadAlerts === 0 && <span className="text-[var(--brand-text-muted)]">{t('display.none')}</span>}
        </div>
        <div className="flex items-center gap-3">
          {totalPages > 1 && (
            <div className="flex items-center gap-2">
              <button onClick={() => { setPage(p => (p - 1 + totalPages) % totalPages); resetAutoPage() }} aria-label={t('display.prev')} className="p-1 text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)]">
                <ChevronLeft size={16} aria-hidden="true" />
              </button>
              <div className="flex items-center gap-1">
                {Array.from({ length: totalPages }).map((_, i) => (
                  <div
                    key={i}
                    className={`w-1.5 h-1.5 rounded-full transition-colors ${i === page ? 'bg-[var(--brand-primary)]' : 'bg-[var(--brand-input-bg)]'}`}
                  />
                ))}
              </div>
              <button onClick={() => { setPage(p => (p + 1) % totalPages); resetAutoPage() }} aria-label={t('display.next')} className="p-1 text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)]">
                <ChevronRight size={16} aria-hidden="true" />
              </button>
            </div>
          )}
          <span className="text-[10px] text-[var(--brand-text-muted)]">{t('login.powered')}</span>
        </div>
      </div>
    </div>
  )
}
