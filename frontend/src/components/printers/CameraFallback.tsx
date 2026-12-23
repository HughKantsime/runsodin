import { usePictureAge } from '../../hooks/useCameraPicture'
import { useTranslation } from '../../contexts/I18nContext'
import { useCallback, useEffect, useRef, useState } from 'react'

/** Same-origin cookies and camera RBAC protect both fallback transports. */
export type FallbackState = { transport: 'mjpeg' | 'snapshot'; live: boolean; failed: boolean }
export default function CameraFallback({ cameraId, displayId, active, onState, hideUnavailable = false }: { cameraId: number; displayId?: number; active: boolean; hideUnavailable?: boolean; onState?: (state: FallbackState) => void }) {
  return active && cameraId ? <FallbackStream key={cameraId} cameraId={cameraId} displayId={displayId} onState={onState} hideUnavailable={hideUnavailable} /> : null
}

function FallbackStream({ cameraId, displayId, onState, hideUnavailable }: { cameraId: number; displayId?: number; hideUnavailable: boolean; onState?: (state: FallbackState) => void }) {
  const { t } = useTranslation()
  const container = useRef<HTMLDivElement>(null)
  const image = useRef<HTMLImageElement>(null)
  const [mode, setMode] = useState<'mjpeg' | 'snapshot'>('mjpeg')
  const { reset, stalled } = usePictureAge(container, mode === 'snapshot')
  const [refreshing, setRefreshing] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [live, setLive] = useState(false)
  const [stamp, setStamp] = useState(Date.now)
  const [failed, setFailed] = useState(false)
  const endStream = useCallback(() => {
    if (live) reset(Date.now())
    setMode('snapshot')
  }, [live, reset])
  useEffect(() => { onState?.({ transport: mode, live: mode === 'mjpeg' && live && !failed, failed }) }, [mode, live, failed, onState])
  useEffect(() => {
    if (mode === 'mjpeg') {
      // A multipart image can stay still indefinitely without another load event.
      const img = image.current
      img?.addEventListener('ended', endStream)
      const timeout = live ? undefined : setTimeout(() => {
        // A decoded first frame counts even if the multipart load event is delayed.
        if (image.current?.naturalWidth && image.current?.naturalHeight) { setLive(true); setLoaded(true) }
        else setMode('snapshot')
      }, 5000)
      return () => {
        clearTimeout(timeout)
        img?.removeEventListener('ended', endStream)
      }
    }
    setStamp(Date.now())
    const timer = setInterval(() => { setStamp(Date.now()); if (hideUnavailable) { setRefreshing(true); setLoaded(false) } }, 5000)
    return () => clearInterval(timer)
  }, [mode, live, hideUnavailable, endStream])
  const src = displayId != null
    ? `/api/v1/cameras/${cameraId}/${mode}?tv_display=${displayId}${mode === 'snapshot' ? '&t=' + stamp : ''}`
    : mode === 'mjpeg' ? `/api/cameras/${cameraId}/mjpeg` : `/api/cameras/${cameraId}/snapshot?t=${stamp}`
  return <div ref={container} className="absolute inset-0 bg-black z-10">
    {(!hideUnavailable || !failed || refreshing) && <img ref={image} key={mode} src={src} alt={mode === 'mjpeg' ? t('camera.video') : t('camera.image')}
      className="w-full h-full object-contain" style={hideUnavailable && !loaded ? { visibility: 'hidden' } : undefined}
      onLoad={() => {
        if (mode === 'mjpeg') setLive(true)
        else reset(Date.now())
        setRefreshing(false); setLoaded(true); setFailed(false)
      }}
      onError={mode === 'mjpeg' ? endStream : () => {
        reset(null)
        setRefreshing(false); setLoaded(false); setFailed(true)
      }} />}
    {(!hideUnavailable || (stalled && !failed)) && <p role="status" className="absolute bottom-0 inset-x-0 bg-black/80 text-white text-xs p-2">
      {mode === 'mjpeg' ? (live ? t('camera.mjpeg') : t('camera.stream'))
        : failed ? t('camera.no_images') : stalled || t('camera.fallback')}
    </p>}
  </div>
}
