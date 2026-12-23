import { reloadOnce } from '../../pageRecovery'
import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import PrinterNumber from '../../components/ui/PrinterNumber'
import PageState from '../../components/ui/PageState'
import { displayName } from '../../utils/displayName'
import { useState, useEffect } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { printActivity } from '../../utils/shared'

const POLL_INTERVAL = 5000

function otherState(state: string, t: Translate) {
  if (!state) return t('common.unknown')
  if (t.locale === 'en') return state
  switch (state.trim().toUpperCase()) {
    case 'ATTENTION': return t('display.attention')
    case 'OFFLINE': return t('printers.offline')
    case 'ERROR': return t('common.error')
    case 'FAILED': return t('jobs.failed')
    case 'RUNOUT': return t('failureReason.filament_runout')
    case 'STOPPING': return t('display.stopping')
    case 'STOPPED': return t('display.stop')
    case 'BUSY': return t('badge.busy')
    case 'STANDBY': return t('display.standby')
    case 'READY': return t('badge.ready')
    case 'IDLE': return t('printers.idle')
    case 'COMPLETE': case 'FINISH': case 'FINISHED': return t('display.complete')
    case 'CANCELLED': return t('jobs.cancelled')
    case 'UNKNOWN': return t('common.unknown')
    default: return state
  }
}

function formatETA(minutes: number, t: Translate) {
  if (!minutes || minutes <= 0) return '--'
  const h = Math.floor(minutes / 60)
  const m = Math.round(minutes % 60)
  return h > 0 ? t('detail.hours', { hours: h, minutes: m }) : t('detail.minutes', { minutes: m })
}

function TempGauge({ label, current, target }) {
  if (current == null) return null
  return (
    <div className="flex items-center justify-between text-sm">
      <span className="text-gray-400">{label}</span>
      <span className="font-mono text-white">
        {Math.round(current)}°C
        {target != null && target > 0 && (
          <span className="text-gray-500"> / {Math.round(target)}°C</span>
        )}
      </span>
    </div>
  )
}

export default function Overlay() {
  const { t } = useTranslation()
  const { printerId } = useParams()
  const [searchParams] = useSearchParams()
  const showCamera = searchParams.get('camera') !== 'false'
  // The camera stream needs the scoped camera token carried by the copied
  // overlay URL; without it the overlay shows status only.
  const cameraToken = searchParams.get('token') || ''
  const theme = searchParams.get('theme') || 'dark'
  const isDark = theme !== 'light'

  const [data, setData] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    let active = true
    let loaded = false

    const poll = async () => {
      try {
        const res = await fetch(`/api/overlay/${printerId}`)
        if (!res.ok) throw new Error(`${res.status}`)
        const json = await res.json()
        if (active) { loaded = true; setData(json); setError(null) }
      } catch (err: any) {
        if (!active) return
        setError(err.message)
        if (loaded) reloadOnce('/overlay/:printerId')
      }
    }

    poll()
    const id = setInterval(poll, POLL_INTERVAL)
    return () => { active = false; clearInterval(id) }
  }, [printerId])

  const bg = isDark ? 'bg-black text-white' : 'bg-white text-gray-900'
  const panelBg = isDark ? 'bg-gray-900/80' : 'bg-gray-100'
  const border = isDark ? 'border-gray-800' : 'border-gray-300'
  const mutedText = isDark ? 'text-gray-400' : 'text-gray-500'
  const barBg = isDark ? 'bg-gray-800' : 'bg-gray-300'

  if (error && !data) {
    return (
      <div className={`h-screen flex items-center justify-center ${bg}`}>
        <p className={mutedText}>{t('display.missing')}</p>
      </div>
    )
  }

  if (!data) {
    return (
      <PageState kind="loading" className={`h-screen flex items-center justify-center ${bg}`}>
        <p className={mutedText}>{t('common.loading')}</p>
      </PageState>
    )
  }

  const progress = data.print_progress ?? 0
  const activity = printActivity(data.gcode_state)
  const isPrinting = activity !== null
  const statusLabel = activity === 'printing' ? t('printers.printing')
    : activity === 'paused' ? t('printers.paused')
    : data.gcode_state === 'FINISH' ? t('display.complete')
    : data.gcode_state === 'IDLE' ? t('printers.idle')
    : otherState(data.gcode_state, t)

  const statusColor = activity === 'printing' ? 'text-[var(--status-completed)]'
    : activity === 'paused' ? 'text-yellow-400'
    : data.gcode_state === 'FINISH' ? 'text-[var(--status-printing)]'
    : mutedText

  const cameraUrl = data.camera_url && cameraToken
    ? `${data.camera_url}?token=${encodeURIComponent(cameraToken)}`
    : null
  const showCameraPanel = showCamera && cameraUrl

  return (
    <div className={`h-screen w-screen flex overflow-hidden ${bg}`}>
      {/* Camera panel */}
      {showCameraPanel && (
        <div className="flex-[7] relative bg-black flex items-center justify-center">
          <img
            src={cameraUrl}
            alt={t('cameraView.camera_stream')}
            className="w-full h-full object-contain"
            onError={(e) => { e.currentTarget.style.display = 'none' }}
          />
        </div>
      )}

      {/* Status panel */}
      <div className={`${showCameraPanel ? 'flex-[3]' : 'flex-1 max-w-xl mx-auto'} flex flex-col p-4 gap-4 overflow-y-auto border-l ${border} ${panelBg}`}>
        {/* Printer name + status */}
        <div>
          <h1 data-testid="overlay-printer-name" className="text-lg font-semibold truncate">{data.printer_name}</h1>
          {data.model && <p className={`text-xs ${mutedText}`}>{data.model}</p>}
          <p data-testid="overlay-status" className={`text-sm font-medium mt-1 ${statusColor}`}>{statusLabel}</p>
        </div>

        {/* Job info + progress */}
        {isPrinting && (
          <div className={`rounded-md p-3 ${isDark ? 'bg-gray-800' : 'bg-white'}`}>
            {data.job_name && (
              <p data-testid="overlay-job-name" className="text-sm font-medium truncate mb-2">{displayName(data, t('common.unnamed_print'))}</p>
            )}

            {/* Progress bar */}
            <div className={`h-3 rounded-full overflow-hidden ${barBg}`} role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-label={t('floor.progress')} aria-valuenow={Math.round(Math.min(progress, 100))}>
              <div
                className="h-full rounded-full bg-[var(--status-completed)] transition-all duration-500"
                style={{ width: `${Math.min(progress, 100)}%` }}
              />
            </div>
            <div className="flex justify-between mt-1 text-xs">
              <span data-testid="overlay-progress" className={`font-mono ${mutedText}`}>{Math.round(progress)}%</span>
              <span className={`font-mono ${mutedText}`}>{t('display.eta', { time: formatETA(data.time_remaining_min, t) })}</span>
            </div>

            {/* Layer info */}
            {data.total_layers != null && data.total_layers > 0 && (
              <PrinterNumber as="p" className={`text-xs mt-2 ${mutedText}`}>
                {t('display.layer', { current: data.current_layer ?? 0, total: data.total_layers })}
              </PrinterNumber>
            )}
          </div>
        )}

        {/* Temps */}
        <div className={`rounded-md p-3 space-y-2 ${isDark ? 'bg-gray-800' : 'bg-white'}`}>
          <TempGauge label={t('printers.nozzle_temp')} current={data.nozzle_temp} target={data.nozzle_target_temp} />
          <TempGauge label={t('printers.bed_temp')} current={data.bed_temp} target={data.bed_target_temp} />
        </div>

        {/* Branding watermark */}
        <div className={`mt-auto text-center text-[10px] ${mutedText} select-none`}>
          {t('login.powered')}
        </div>
      </div>
    </div>
  )
}
