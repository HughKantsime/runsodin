import { cameraState } from '../../components/printers/printerLabels'
import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../../components/ui/PageState'
import { useFoundry } from '../../hooks/themePreferences'
import { FoundryCameras } from '../../components/foundry/CameraView'
import TVDisplayLink from '../../components/printers/TVDisplayLink'
import CameraFallback from '../../components/printers/CameraFallback'
import { useState, useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Video, VideoOff, Maximize2, Minimize2, Monitor, Clock, Settings, Power, PictureInPicture2, X, GripVertical, Eye, Tv, RefreshCw, Film } from 'lucide-react'
import clsx from 'clsx'
import CameraModal from '../../components/printers/CameraModal'
import { PageHeader, Button, Card, EmptyState } from '../../components/ui'
import useCameraPicture, { cameraLabel } from '../../hooks/useCameraPicture'
import useCameraList from '../../hooks/useCameraList'
import { useCameraPip } from '../../components/printers/CameraPipProvider'
import { DialogSurface } from '../../components/ui'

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
      <div className="w-1.5 h-1.5 rounded-full bg-purple-400 animate-pulse" />
      AI
    </div>
  )
}

function CameraCard({ camera, onExpand, onPip }) {
  const { t } = useTranslation()
  const { stalled, videoRef, fallbackProps, noPicture, status, retry: handleRetry } = useCameraPicture(camera.id)

  const dotColor = !stalled && status === 'live' ? 'bg-green-500' : status === 'connecting' ? 'bg-yellow-500 animate-pulse' : 'bg-red-500'

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md overflow-hidden group" style={{ boxShadow: 'var(--brand-card-shadow)' }}>
      <div className="relative aspect-video bg-black">
        <video ref={videoRef} autoPlay playsInline muted className="w-full h-full object-contain" />
      <CameraFallback {...fallbackProps} />
        {status === 'connecting' && (
          <div className="absolute inset-0 flex items-center justify-center">
            <div className="text-[var(--brand-text-muted)] text-sm animate-pulse">{t('cameraView.connecting')}</div>
          </div>
        )}
        {(status === 'error' || status === 'disconnected') && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2">
            {noPicture ? <span className="p-2 text-center text-xs text-white">{noPicture}</span> : <VideoOff size={32} className="text-[var(--brand-text-muted)]" />}
            <button
              onClick={handleRetry}
              className="flex items-center gap-1.5 px-3 py-1 bg-[var(--brand-surface)] hover:bg-[var(--brand-surface)] rounded-lg text-xs text-[var(--brand-text-secondary)] transition-colors"
            >
              <RefreshCw size={12} /> {t('common.retry')}
            </button>
          </div>
        )}
        {/* Status overlay - bottom left */}
        {!stalled && status === 'live' && (
          <div className="absolute bottom-2 left-2 flex items-center gap-1">
            <div className="w-1.5 h-1.5 rounded-full bg-green-500" />
            <span className="text-[10px] font-mono text-white/70">{t('camera.live')}</span>
          </div>
        )}
        <div className="absolute top-2 right-2 flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity">
          <button
            onClick={() => onPip(camera)}
            className="p-1.5 backdrop-blur-sm bg-black/40 rounded-md hover:bg-black/80"
            title={t('cameraView.picture_in_picture')}
          >
            <PictureInPicture2 size={16} />
          </button>
          <Link to={`/cameras/${camera.id}`} className="p-1.5 backdrop-blur-sm bg-black/40 rounded-md hover:bg-black/80">
            <Maximize2 size={16} />
          </Link>
        </div>
      </div>
      <div className="px-2 py-1.5 flex flex-wrap gap-1 items-center justify-between [overflow-wrap:anywhere]">
        <div className="flex items-center gap-2">
          <div className={'w-2 h-2 rounded-full ' + dotColor} />
          <Link to={`/cameras/${camera.id}`} className="font-medium text-sm hover:text-[var(--brand-primary)] transition-colors">{cameraLabel(camera)}</Link>
          <AiIndicator printerId={camera.id} />
        </div>
        <span className="text-xs text-[var(--brand-text-muted)] capitalize">{stalled || cameraState(status, t)}</span>
      </div>
    </div>
  )
}

export default function Cameras() {
  return useFoundry() ? <FoundryCameraPresentation /> : <ClassicCameras />
}

function ClassicCameras({ showLink = true }: { showLink?: boolean }) {
  const { t, formatLocale } = useTranslation()
  const queryClient = useQueryClient()
  const [expandedCamera, setExpandedCamera] = useState(null)
  const [columns, setColumns] = useState(2)
  const [controlRoom, setControlRoom] = useState(false)
  const { open: openPip } = useCameraPip()
  const [currentTime, setCurrentTime] = useState(new Date())

  // Update clock every second in control room mode
  useEffect(() => {
    if (!controlRoom) return
    const interval = setInterval(() => setCurrentTime(new Date()), 1000)
    return () => clearInterval(interval)
  }, [controlRoom])

  // Keyboard shortcut: F for fullscreen control room (Shift+F also works).
  useEffect(() => {
    const handleKey = (e) => {
      if (e.defaultPrevented) return
      const target = e.target instanceof Element ? e.target : null
      if (target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])')) return
      if (e.key.toLowerCase() === 'f' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault()
        setControlRoom(prev => !prev)
      }
      if (e.key === 'Escape' && controlRoom) {
        setControlRoom(false)
      }
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [controlRoom])

  // Hide sidebar and header in control room mode via CSS class on root element
  useEffect(() => {
    if (controlRoom) {
      document.documentElement.classList.add('control-room-mode')
    } else {
      document.documentElement.classList.remove('control-room-mode')
    }
    return () => document.documentElement.classList.remove('control-room-mode')
  }, [controlRoom])

  const [filter, setFilter] = useState('')
  const [showSettings, setShowSettings] = useState(false)
  const [allPrinters, setAllPrinters] = useState([])

  // Fetch all printers (including disabled cameras) for settings panel
  useEffect(() => {
    const fetchPrinters = async () => {
      try {
        const res = await fetch(API_BASE + '/printers', { credentials: 'include' })
        if (res.ok) {
          const data = await res.json()
          setAllPrinters(data.filter(p => p.camera_url))
        }
      } catch (err: any) {
        console.error('Failed to fetch printers:', err)
      }
    }
    if (showSettings) fetchPrinters()
  }, [showSettings])

  const toggleCamera = async (printerId) => {
    try {
      const res = await fetch(API_BASE + '/cameras/' + printerId + '/toggle', {
        method: 'PATCH',
        credentials: 'include',
      })
      if (res.ok) {
        const data = await res.json()
        setAllPrinters(prev => prev.map(p =>
          p.id === printerId ? { ...p, camera_enabled: data.camera_enabled } : p
        ))
        queryClient.invalidateQueries({ queryKey: ['cameras'] })
      }
    } catch (err: any) {
      console.error('Failed to toggle camera:', err)
    }
  }

  const { data: cameras, isLoading, isError, refetch, ready } = useCameraList()

  const search = filter.trim().toLowerCase()
  const filteredCameras = (cameras || []).filter(cam =>
    !search || [cam.name, cam.nickname, cam.model].some(value => value?.toLowerCase().includes(search))
  )

  // Auto-calculate optimal columns based on camera count
  const autoColumns = Math.min(Math.ceil(Math.sqrt(filteredCameras?.length || 1)), 4)

  const gridClass = columns === 1
    ? 'grid-cols-1'
    : columns === 2
      ? 'grid-cols-1 md:grid-cols-2'
      : 'grid-cols-1 sm:grid-cols-2 lg:grid-cols-3'

  return (
    <div className="p-4 md:p-6">
      <PageHeader
        icon={Video}
        title={t('nav.cameras')}
        subtitle={t('cameraView.count_cameras_available', { count: filteredCameras.length })}
      >
        <Link to="/timelapses" className="flex items-center gap-2 text-sm"><Film size={16} />{t('nav.timelapses')}</Link>
        <input aria-label={t('cameraView.filter_cameras')}
          type="text"
          placeholder={t('cameraView.filter_cameras_2')}
          value={filter}
          onChange={e => setFilter(e.target.value)}
          className="bg-transparent border-b border-[var(--brand-card-border)] focus:border-[var(--brand-primary)] rounded-none px-2 py-1.5 text-sm w-36 md:w-40 placeholder-[var(--brand-text-muted)] focus:outline-hidden"
        />
        <div className="flex rounded-md border border-[var(--brand-card-border)] overflow-hidden">
          {[1, 2, 3].map(n => (
            <button
              key={n}
              onClick={() => setColumns(n)}
              className={clsx(
                'px-2.5 py-1 text-xs font-mono transition-colors',
                columns === n
                  ? 'bg-[var(--brand-primary)] text-white'
                  : 'text-[var(--brand-text-secondary)] hover:bg-[var(--brand-surface)]'
              )}
            >
              {n === 1 ? '1\u00d71' : n === 2 ? '2\u00d72' : '3\u00d73'}
            </button>
          ))}
        </div>
        <Button
          variant={showSettings ? 'tertiary' : 'ghost'}
          size="icon"
          icon={Settings}
          onClick={() => setShowSettings(!showSettings)}
          title={t('cameraView.camera_settings')}
        />
        <Button
          icon={Monitor}
          onClick={() => setControlRoom(true)}
          title={t('cameraView.control_room_mode_shift_f')}
        >
          <span className="hidden sm:inline">{t('cameras.control_room')}</span>
        </Button>
        {showLink && <TVDisplayLink />}
        <a
          href="/tv"
          target="_blank"
          rel="noopener noreferrer"
          className="flex items-center gap-1.5 px-3 py-1.5 bg-[var(--brand-surface)] hover:bg-[var(--brand-surface)] rounded-lg text-sm font-medium transition-colors text-[var(--brand-text-secondary)]"
          title={t('cameraView.open_tv_dashboard_in_new_tab')}
        >
          <Tv size={14} />
          <span className="hidden sm:inline">{t('dashboard.tv')}</span>
        </a>
      </PageHeader>

      {/* Camera Settings Panel */}
      {showSettings && (
        <Card className="mb-4">
          <div className="flex items-center justify-between mb-3">
            <h3 className="font-medium">{t('cameraView.camera_settings')}</h3>
            <Button variant="ghost" size="sm" onClick={() => setShowSettings(false)}>
              {t('common.close')}
            </Button>
          </div>
          <div className="space-y-2">
            {allPrinters.length === 0 && (
              <p className="text-[var(--brand-text-muted)] text-sm">{t('cameraView.no_printers_with_cameras_configured')}</p>
            )}
            {allPrinters.map(printer => (
              <div key={printer.id} className="flex items-center justify-between py-2 px-3 bg-[var(--brand-card-bg)] rounded-lg">
                <div className="flex items-center gap-3">
                  <Video size={16} className="text-[var(--brand-text-muted)]" />
                  <span className="text-sm">{printer.nickname || printer.name}</span>
                </div>
                <Button
                  variant={printer.camera_enabled !== false ? 'success' : 'secondary'}
                  size="sm"
                  icon={Power}
                  onClick={() => toggleCamera(printer.id)}
                >
                  {printer.camera_enabled !== false ? t('cameraView.enabled') : t('cameraView.disabled')}
                </Button>
              </div>
            ))}
          </div>
          <p className="text-xs text-[var(--brand-text-muted)] mt-3">
            {t('cameraView.disabled_cameras_won_t_appear_in')}
          </p>
        </Card>
      )}

      {!ready && <PageState kind="error" role="alert">{t('cameraView.camera_access_is_not_ready_refresh')}</PageState>}
      {ready && isError && <PageState kind="error" role="alert">{t('cameraView.unable_to_load_cameras')} <button onClick={() => refetch()}>{t('cameraView.retry_cameras')}</button></PageState>}
      {isLoading && (
        <PageState kind="loading" className="text-center text-[var(--brand-text-muted)] py-12 text-sm">{t('cameraView.loading_cameras')}</PageState>
      )}

      {filteredCameras.length === 0 && !isLoading && !isError && ready && (
        <EmptyState
          icon={VideoOff}
          title={t('cameras.no_cameras')}
          description={t('cameraView.add_camera_urls_in_printer_settings')}
        />
      )}

      {filteredCameras.length > 0 && (
        <div className={'grid gap-3 md:gap-4 ' + gridClass}>
          {filteredCameras.map(camera => (
            <CameraCard key={camera.id} camera={camera} onExpand={setExpandedCamera} onPip={openPip} />
          ))}
        </div>
      )}


      {expandedCamera && (
        <CameraModal printer={expandedCamera} onClose={() => setExpandedCamera(null)} />
      )}

      {/* Control Room Mode Overlay */}
      {controlRoom && (
        <DialogSurface role="dialog" aria-modal="true" aria-label={t('cameraView.control_room_camera_wall')} className="fixed inset-0 z-50 bg-black">
          {/* Top bar with clock and exit button */}
          <div className="absolute top-0 left-0 right-0 z-10 flex items-center justify-between p-3 bg-gradient-to-b from-black/80 to-transparent">
            <div className="flex items-center gap-3 text-white">
              <Monitor size={16} />
              <span className="text-sm font-semibold">{t('cameras.control_room')}</span>
              <span className="text-xs text-[var(--brand-text-muted)]">
                {t('cameraView.count_cameras', { count: filteredCameras.length })}
              </span>
            </div>
            <div className="flex items-center gap-4">
              <div className="flex items-center gap-2 text-white font-mono text-base">
                <Clock size={14} />
                {currentTime.toLocaleTimeString(formatLocale)}
              </div>
              <button onClick={() => setControlRoom(false)} className="px-3 py-1 text-xs text-[var(--brand-text-secondary)] hover:text-white transition-colors">{t('cameraView.exit_esc')}</button>
            </div>
          </div>

          {/* Camera Grid */}
          <div className="absolute inset-0 pt-16 pb-4 px-4 overflow-hidden">
            <div className={`grid gap-px h-full ${
              filteredCameras.length === 1 ? 'grid-cols-1' :
              filteredCameras.length === 2 ? 'grid-cols-2' :
              filteredCameras.length <= 4 ? 'grid-cols-2' :
              filteredCameras.length <= 6 ? 'grid-cols-3' :
              filteredCameras.length <= 9 ? 'grid-cols-3' :
              'grid-cols-4'
            }`}>
              {filteredCameras.map((camera, index) => (
                <div key={camera.id} className="relative bg-black overflow-hidden">
                  <ControlRoomCamera camera={camera} delay={index * 500} />
                  <div className="absolute top-0 left-0 right-0 z-20 p-2 pr-5 [overflow-wrap:anywhere] bg-gradient-to-b from-black/80 to-transparent">
                    <span className="text-[10px] font-mono text-white">{cameraLabel(camera)}</span>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </DialogSurface>
      )}
    </div>
  )
}

// Simplified camera component for control room (no controls, just video)
function ControlRoomCamera({ camera, delay = 0 }) {
  const { t } = useTranslation()
  const [ready, setReady] = useState(false)

  // Stagger connections so cameras don't all hit go2rtc at once
  useEffect(() => {
    if (delay === 0) { setReady(true); return }
    const timer = setTimeout(() => setReady(true), delay)
    return () => clearTimeout(timer)
  }, [delay])

  const { stalled, videoRef, fallbackProps, noPicture, status, retry } = useCameraPicture(camera.id, {
    maxRetries: 0, // infinite retries for control room
    enabled: ready,
  })

  return (
    <>
      <video ref={videoRef} autoPlay playsInline muted className="w-full h-full object-contain" />
      <CameraFallback {...fallbackProps} />
      {stalled && <span role="status" className="absolute bottom-2 left-2 bg-black/80 text-white text-xs p-1">{stalled}</span>}
      {(!ready || status === 'connecting') && (
        <div className="absolute inset-0 flex items-center justify-center">
          <div className="text-[var(--brand-text-muted)] text-sm animate-pulse">{t('cameraView.connecting')}</div>
        </div>
      )}
      {(status === 'error' || status === 'disconnected') && (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-2">
          <VideoOff size={32} className="text-[var(--brand-text-muted)]" />
          <span className="text-xs text-[var(--brand-text-muted)]">{noPicture || t('cameraView.reconnecting')}</span>
        </div>
      )}
      {!stalled && status === 'live' && (
        <div className="absolute top-2 right-2">
          <div className="w-1.5 h-1.5 bg-green-500 rounded-full" />
        </div>
      )}
    </>
  )
}

function FoundryCameraPresentation() {
  const { t } = useTranslation()
  const [tools, setTools] = useState(false)
  return <><FoundryCameras /><div className="f-planning"><TVDisplayLink /><button type="button" className="f-button" aria-expanded={tools} onClick={() => setTools(!tools)}>{t('cameraView.camera_settings_and_controls')}</button>{tools && <ClassicCameras showLink={false} />}</div></>
}
