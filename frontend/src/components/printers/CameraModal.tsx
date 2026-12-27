import { cameraState } from './printerLabels'
import { useTranslation } from '../../contexts/I18nContext'
import PrinterNumber from '../ui/PrinterNumber'
import { displayName } from '../../utils/displayName'
import CameraFallback from './CameraFallback'
import { useState, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { X, Maximize2, Minimize2, Monitor, Thermometer, RefreshCw, Video } from 'lucide-react'
import { printers as printersApi } from '../../api'
import { PrinterInfoPanel, ActiveJobPanel, FilamentSlotsPanel } from './PrinterPanels'
import { Modal } from '../ui'
import useCameraPicture, { cameraLabel } from '../../hooks/useCameraPicture'
import { isActivePrintState } from '../../utils/shared'

// TODO: type this properly — runtime printer shape has extra MQTT fields
interface PrinterLike {
  id: number
  name: string
  gcode_state: string | null
  nozzle_temp: number | null
  bed_temp: number | null
  mc_percent?: number
  current_print_display_name?: string
  gcode_file?: string
  layer_num?: number
  total_layer_num?: number
  [key: string]: any
}

interface CameraModalProps {
  printer: PrinterLike | null
  onClose: () => void
}

type ViewSize = 'small' | 'large' | 'fullscreen'

export default function CameraModal({ printer, onClose }: CameraModalProps) {
  const { t } = useTranslation()
  const { stalled, videoRef, fallbackProps, noPicture, status, retry: startWebRTC } = useCameraPicture(printer?.id, { enabled: !!printer })
  const [size, setSize] = useState<ViewSize>('small')

  // Fetch fresh telemetry so the prop doesn't go stale
  const { data: freshPrinter } = useQuery({
    queryKey: ['printers', 'active'],
    queryFn: () => printersApi.list(true),
    refetchInterval: 15000,
    enabled: !!printer,
    select: (list: any[]) => list?.find((p: any) => p.id === printer?.id),
  })

  const p = freshPrinter || printer

  // Custom escape handler for small and fullscreen modes only
  // (Modal handles escape for the large mode)
  useEffect(() => {
    if (size === 'large') return // Modal handles this
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (size === 'fullscreen') setSize('large')
        else onClose()
      }
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [size, onClose])

  if (!printer) return null

  const dotColor = !stalled && status === 'live'
    ? 'bg-[var(--status-completed)]'
    : status === 'connecting'
      ? 'bg-amber-500'
      : 'bg-red-500'

  const isPrinting = isActivePrintState(p)
  const nozTemp = p.nozzle_temp != null ? Math.round(p.nozzle_temp) : null
  const bedTemp = p.bed_temp != null ? Math.round(p.bed_temp) : null

  const videoSection = (
    <div className={size === 'fullscreen' ? 'flex-1 flex flex-col min-w-0' : 'flex flex-col'}>
      <div className={size === 'fullscreen' ? 'flex-1 relative bg-black' : 'relative aspect-video bg-black rounded-t-xl overflow-hidden'}>
        <video
          ref={videoRef}
          autoPlay
          playsInline
          muted
          aria-label={t('cameraView.live_camera_feed_for_name', { name: cameraLabel(p) })}
          className="w-full h-full object-contain"
        />
      <CameraFallback {...fallbackProps} />
        {status === 'connecting' && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2">
            <Video size={32} className="text-[var(--brand-text-muted)] animate-pulse" />
            <div className="text-[var(--brand-text-secondary)] text-sm animate-pulse">{t('cameraView.connecting')}</div>
          </div>
        )}
        {(status === 'error' || status === 'disconnected') && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2">
            <div className="text-red-400 text-sm">{noPicture || t('cameraView.connection_lost')}</div>
            <button
              onClick={startWebRTC}
              className="flex items-center gap-1.5 px-3 py-1.5 bg-[var(--brand-card-bg)] hover:bg-[var(--brand-surface)] rounded-lg text-sm text-[var(--brand-text-secondary)] transition-colors"
            >
              <RefreshCw size={14} /> {t('cameraView.reconnect')}
            </button>
          </div>
        )}
        {/* Controls overlay - top right */}
        <div className="absolute top-2 right-2 flex items-center gap-1">
          {size === 'small' && (
            <button
              onClick={() => setSize('large')}
              className="p-1.5 bg-black/40 backdrop-blur-sm rounded-md hover:bg-black/80 transition-colors"
              aria-label={t('cameraView.expand_camera_view')}
            >
              <Maximize2 size={14} />
            </button>
          )}
          {size === 'large' && (
            <>
              <button
                onClick={() => setSize('small')}
                className="p-1.5 bg-black/40 backdrop-blur-sm rounded-md hover:bg-black/80 transition-colors"
                aria-label={t('cameraView.minimize_camera_view')}
              >
                <Minimize2 size={14} />
              </button>
              <button
                onClick={() => setSize('fullscreen')}
                className="p-1.5 bg-black/40 backdrop-blur-sm rounded-md hover:bg-black/80 transition-colors"
                aria-label={t('cameraView.enter_fullscreen')}
              >
                <Monitor size={14} />
              </button>
            </>
          )}
          {size === 'fullscreen' && (
            <button
              onClick={() => setSize('large')}
              className="p-1.5 bg-black/40 backdrop-blur-sm rounded-md hover:bg-black/80 transition-colors"
              aria-label={t('cameraView.exit_fullscreen')}
            >
              <Minimize2 size={14} />
            </button>
          )}
          <button
            onClick={onClose}
            className="p-1.5 bg-black/40 backdrop-blur-sm rounded-md hover:bg-black/80 transition-colors"
            aria-label={t('cameraView.close_camera')}
          >
            <X size={14} />
          </button>
        </div>
      </div>
      {/* Status bar */}
      <div className={'flex flex-wrap items-center justify-between gap-1 [overflow-wrap:anywhere] px-3 py-2 ' + (size === 'fullscreen' ? 'bg-black/90' : 'border-t border-[var(--brand-card-border)]')}>
        <div className="flex items-center gap-2">
          <div className={'w-1.5 h-1.5 rounded-full ' + dotColor} />
          <span className="font-medium text-sm">{cameraLabel(p)}</span>
        </div>
        <span className="text-xs text-[var(--brand-text-muted)] capitalize">{stalled || cameraState(status, t)}</span>
      </div>
      {/* Large mode: compact info bar — only visible when printing */}
      {size === 'large' && isPrinting && (
        <div className="flex items-center gap-4 px-3 py-2 border-t border-[var(--brand-card-border)] text-xs text-[var(--brand-text-secondary)] overflow-x-auto">
          <span className="text-[var(--brand-text-secondary)] font-medium truncate max-w-[200px]">{displayName({ display_name: p.current_print_display_name, filename: p.gcode_file }, t('common.unnamed_print'))}</span>
          <PrinterNumber as="span" className="text-[var(--status-completed)] font-bold">{p.mc_percent || 0}%</PrinterNumber>
          {nozTemp != null && (
            <PrinterNumber as="span" className="flex items-center gap-1 whitespace-nowrap">
              <Thermometer size={11} /> {nozTemp}°C
            </PrinterNumber>
          )}
          {bedTemp != null && (
            <PrinterNumber as="span" className="flex items-center gap-1 whitespace-nowrap">
              {t('cameraView.bed_bedtemp_c', { bedTemp })}
            </PrinterNumber>
          )}
          {p.layer_num && p.total_layer_num && (
            <PrinterNumber as="span" className="whitespace-nowrap">{t('cameraView.l_layer_num_total_layer_num', { layer_num: p.layer_num, total_layer_num: p.total_layer_num })}</PrinterNumber>
          )}
        </div>
      )}
    </div>
  )

  // Small PIP mode
  if (size === 'small') {
    return (
      <div className="fixed bottom-4 right-4 z-50" aria-label={t('cameraView.camera_feed_for_name', { name: cameraLabel(p) })}>
        <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] shadow-xl w-96 max-w-[calc(100vw-2rem)] flex flex-col">
          {videoSection}
        </div>
      </div>
    )
  }

  // Fullscreen mode
  if (size === 'fullscreen') {
    return (
      <div className="fixed inset-0 z-[60] bg-black" role="dialog" aria-modal="true" aria-label={t('cameraView.camera_feed_for_name', { name: cameraLabel(p) })}>
        <div className="w-full h-full flex flex-row">
          {videoSection}
          <div className="w-80 bg-[var(--brand-card-bg)] border-l border-[var(--brand-card-border)] p-3 overflow-y-auto space-y-3 [&>*+*]:border-t [&>*+*]:border-[var(--brand-card-border)] [&>*+*]:pt-3">
            <PrinterInfoPanel printer={p} />
            <ActiveJobPanel printer={p} />
            <FilamentSlotsPanel printer={p} />
          </div>
        </div>
      </div>
    )
  }

  // Large modal mode — use shared Modal component
  return (
    <Modal
      isOpen={true}
      onClose={onClose}
      size="xl"
      mobileSheet={false}
      ownHeader
      className="!p-0 !max-w-5xl"
    >
      {videoSection}
    </Modal>
  )
}
