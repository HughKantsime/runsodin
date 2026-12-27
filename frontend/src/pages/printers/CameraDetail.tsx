import clsx from 'clsx'
import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../../components/ui/PageState'
import { useFoundry } from '../../hooks/themePreferences'
import { FoundryCameras } from '../../components/foundry/CameraView'
import CameraFallback from '../../components/printers/CameraFallback'
import { useState, useEffect, useRef } from 'react'
import { useParams, useNavigate, Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, Maximize2, Minimize2, VideoOff, Eye, RefreshCw, Camera } from 'lucide-react'
import toast from 'react-hot-toast'
import { printers } from '../../api'
import { isOnline } from '../../utils/shared'
import { PrinterInfoPanel, FilamentSlotsPanel, ActiveJobPanel } from '../../components/printers/PrinterPanels'
import useCameraPicture, { cameraLabel } from '../../hooks/useCameraPicture'
import TimelapseStatusLine from '../../components/printers/TimelapseStatusLine'

const API_BASE = '/api'

function AiIndicator({ printerId }) {
  const { t } = useTranslation()
  const { data } = useQuery({
    queryKey: ['vision-settings', printerId],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/printers/${printerId}/vision`, { headers: { 'Content-Type': 'application/json' }, credentials: 'include' })
      if (!res.ok) return null
      return res.json()
    },
    refetchInterval: 60000,
    retry: false,
  })
  if (!data || !data.enabled) return null
  return (
    <div className="flex items-center gap-1 px-1.5 py-0.5 bg-purple-900/30 rounded-sm text-[10px] text-purple-300 font-medium" title={t('cameraView.vigil_ai_active')}>
      <Eye size={10} />
      <div className="w-1.5 h-1.5 rounded-full bg-purple-400" />
      AI
    </div>
  )
}

function WebRTCPlayer({ cameraId, className }) {
  const { t } = useTranslation()
  const { stalled, videoRef, fallbackProps, noPicture, status, retry: handleRetry } = useCameraPicture(cameraId)

  const handleSnapshot = () => {
    const video = videoRef.current
    if (!video || !video.videoWidth) return
    const canvas = document.createElement('canvas')
    canvas.width = video.videoWidth
    canvas.height = video.videoHeight
    canvas.getContext('2d').drawImage(video, 0, 0)
    const link = document.createElement('a')
    link.download = `camera-${cameraId}-${Date.now()}.png`
    link.href = canvas.toDataURL('image/png')
    link.click()
    toast.success(t('cameraView.snapshot_saved'))
  }

  return (
    <div className={`relative bg-black group ${className || ''}`}>
      <video ref={videoRef} autoPlay playsInline muted className="w-full h-full object-contain" />
      <CameraFallback {...fallbackProps} />
      {stalled && <span role="status" className="absolute top-3 left-3 bg-black/80 text-white text-xs p-1">{stalled}</span>}
      {status === 'connecting' && (
        <div className="absolute inset-0 flex items-center justify-center">
          <div className="text-[var(--brand-text-muted)] text-sm animate-pulse">{t('cameraView.connecting')}</div>
        </div>
      )}
      {(status === 'error' || status === 'disconnected') && (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-2">
          {noPicture ? <span className="p-2 text-center text-xs text-white">{noPicture}</span> : <VideoOff size={48} className="text-[var(--brand-text-muted)]" />}
          <button
            onClick={handleRetry}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-[var(--brand-card-bg)] hover:bg-[var(--brand-surface)] rounded-lg text-sm text-[var(--brand-text-secondary)] transition-colors"
          >
            <RefreshCw size={14} /> {t('cameraView.reconnect')}
          </button>
        </div>
      )}
      {!stalled && status === 'live' && (
        <div className="absolute top-3 left-3 flex items-center gap-1.5">
          <div className="w-1.5 h-1.5 bg-[var(--status-completed)] rounded-full" />
          <span className="text-[10px] font-mono text-white/70">{t('camera.live')}</span>
        </div>
      )}
      {status === 'live' && (
        <div className={clsx('absolute top-3 right-3', !stalled && 'opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity')}>
          <button
            onClick={handleSnapshot}
            className="p-1.5 backdrop-blur-sm bg-black/40 rounded-md hover:bg-black/80 transition-colors text-white/70 hover:text-white"
            title={t('cameraView.take_snapshot')}
          >
            <Camera size={16} />
          </button>
        </div>
      )}
    </div>
  )
}

export default function CameraDetail() {
  return useFoundry() ? <FoundryCameraPresentation /> : <ClassicCameraDetail />
}

function ClassicCameraDetail() {
  const { t } = useTranslation()
  const { id } = useParams()
  const navigate = useNavigate()
  const containerRef = useRef(null)
  const [isFullscreen, setIsFullscreen] = useState(false)
  const printerId = parseInt(id)

  const { data: printerList, isLoading, isError, refetch } = useQuery({
    queryKey: ['printers', 'active'],
    queryFn: () => printers.list(true),
    refetchInterval: 15000,
  })

  const printer = printerList?.find(p => p.id === printerId)

  // Fullscreen toggle
  const toggleFullscreen = async () => {
    if (!containerRef.current) return
    try {
      if (!document.fullscreenElement) {
        await containerRef.current.requestFullscreen()
      } else {
        await document.exitFullscreen()
      }
    } catch {
      toast.error(t('cameraView.fullscreen_unavailable'))
    }
  }

  useEffect(() => {
    const handler = () => setIsFullscreen(!!document.fullscreenElement)
    document.addEventListener('fullscreenchange', handler)
    return () => document.removeEventListener('fullscreenchange', handler)
  }, [])

  if (isError) {
    return <PageState kind="error" role="alert" className="p-4 md:p-6 space-y-3">
      <p>{t('cameraView.printer_data_unavailable')}</p>
      <button onClick={() => refetch()} className="underline">{t('cameraView.retry_printer_data')}</button>
      <Link to="/cameras" className="block underline">{t('cameraView.back_to_cameras')}</Link>
    </PageState>
  }

  if (isLoading) {
    return (
      <PageState kind="loading" role="status" className="flex items-center justify-center py-12 text-[var(--brand-text-muted)] gap-2">
        <RefreshCw size={16} className="animate-spin" />{t('common.loading')}
      </PageState>
    )
  }

  if (!printer) {
    return (
      <div className="p-4 md:p-6">
        <Link to="/cameras" className="flex items-center gap-2 text-[var(--brand-text-secondary)] hover:text-[var(--brand-text-primary)] transition-colors mb-4">
          <ArrowLeft size={18} /> {t('cameraView.back_to_cameras')}
        </Link>
        <div className="text-center py-12 text-[var(--brand-text-muted)]">
          <VideoOff size={40} className="mx-auto mb-4 text-[var(--brand-text-muted)]" />
          <p>{t('cameraView.printer_not_found')}</p>
        </div>
      </div>
    )
  }

  const online = isOnline(printer)

  return (
    <div className="p-4 md:p-6">
      {/* Header */}
      <div className="flex flex-wrap gap-2 items-center justify-between mb-4">
        <div className="flex items-center gap-3">
          <Link to="/cameras" className="flex items-center gap-1.5 text-xs text-[var(--brand-text-secondary)] hover:text-[var(--brand-text-primary)] transition-colors">
            <ArrowLeft size={16} /> {t('nav.cameras')}
          </Link>
          <span className="text-[var(--brand-text-muted)]">/</span>
          <h1 className="text-lg font-semibold text-[var(--brand-text-primary)] [overflow-wrap:anywhere]">{cameraLabel(printer)}</h1>
        </div>
        <div className="flex items-center gap-2">
          <AiIndicator printerId={printerId} />
          <div className="flex items-center gap-1.5">
            <div className={`w-1.5 h-1.5 rounded-full ${online ? 'bg-[var(--status-completed)]' : 'bg-[var(--brand-text-muted)]'}`} />
            <span className={`text-xs ${online ? 'text-[var(--status-completed)]' : 'text-[var(--brand-text-muted)]'}`}>{online ? t('printers.online') : t('printers.offline')}</span>
          </div>
          <button
            onClick={toggleFullscreen}
            className="p-1.5 bg-[var(--brand-card-bg)] hover:bg-[var(--brand-surface)] rounded-lg transition-colors text-[var(--brand-text-secondary)] hover:text-white"
            title={t('cameraView.toggle_fullscreen')}
          >
            {isFullscreen ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
          </button>
        </div>
      </div>

      {/* Main content */}
      <div className="flex flex-col md:flex-row gap-4">
        {/* Camera stream */}
        <div className="flex-[7] min-w-0" ref={containerRef}>
          {isFullscreen && <p className="bg-black text-white px-2">{cameraLabel(printer)}</p>}
          <WebRTCPlayer cameraId={printerId} className="aspect-video rounded-none overflow-hidden border-b border-[var(--brand-card-border)]" />
          <TimelapseStatusLine printerId={printerId} />
        </div>

        {/* Data panels */}
        <div className="flex-[3] min-w-0 space-y-3">
          <PrinterInfoPanel printer={printer} />
          <FilamentSlotsPanel printer={printer} />
          <ActiveJobPanel printer={printer} />
        </div>
      </div>
    </div>
  )
}

function FoundryCameraPresentation() {
  const { t } = useTranslation()
  const [tools, setTools] = useState(false)
  return <><FoundryCameras /><div className="f-planning"><button type="button" className="f-button" aria-expanded={tools} onClick={() => setTools(!tools)}>{t('cameraView.camera_tools_and_details')}</button>{tools && <ClassicCameraDetail />}</div></>
}
