import { usePictureAge } from '../../hooks/useCameraPicture'
import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useRef, useState } from 'react'

/** Same-origin cookies and camera RBAC protect both fallback transports. */
export type FallbackState = { transport: 'mjpeg' | 'snapshot'; live: boolean; failed: boolean }
export default function CameraFallback({ cameraId, active, onState, hideUnavailable = false }: { cameraId: number; active: boolean; hideUnavailable?: boolean; onState?: (state: FallbackState) => void }) {
  return active && cameraId ? <FallbackStream key={cameraId} cameraId={cameraId} onState={onState} hideUnavailable={hideUnavailable} /> : null
}

function FallbackStream({ cameraId, onState, hideUnavailable }: { cameraId: number; hideUnavailable: boolean; onState?: (state: FallbackState) => void }) {
  const { t } = useTranslation()
  const { last, stalled } = usePictureAge()
  const image = useRef<HTMLImageElement>(null)
  const [mode, setMode] = useState<'mjpeg' | 'snapshot'>('mjpeg')
  const [refreshing, setRefreshing] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [live, setLive] = useState(false)
  const [stamp, setStamp] = useState(Date.now)
  const [failed, setFailed] = useState(false)
  useEffect(() => { onState?.({ transport: mode, live: mode === 'mjpeg' && live && !failed && !stalled, failed }) }, [mode, live, failed, stalled, onState])
  useEffect(() => {
    if (mode === 'mjpeg') {
      if (live) {
        // Some browsers signal only the first multipart image. Check the decoded
        // picture locally so a moving feed doesn't acquire a stale timestamp.
        const canvas = document.createElement('canvas')
        canvas.width = canvas.height = 32
        let previous: Uint8ClampedArray | undefined
        const sample = setInterval(() => {
          const img = image.current
          if (!img?.naturalWidth || !img.naturalHeight) return
          const context = canvas.getContext('2d', { willReadFrequently: true })
          if (!context) return
          try {
            context.drawImage(img, 0, 0, 32, 32)
            const pixels = context.getImageData(0, 0, 32, 32).data
            if (previous && pixels.some((value, index) => value !== previous![index])) last.current = Date.now()
            previous = pixels
          } catch { /* A frame may be incomplete during a reconnect. */ }
        }, 3000)
        return () => clearInterval(sample)
      }
      const timeout = setTimeout(() => {
        // A decoded first frame counts even if the multipart load event is delayed.
        if (image.current?.naturalWidth && image.current?.naturalHeight) { last.current = Date.now(); setLive(true); setLoaded(true) }
        else setMode('snapshot')
      }, 5000)
      return () => clearTimeout(timeout)
    }
    setStamp(Date.now())
    const timer = setInterval(() => { setStamp(Date.now()); if (hideUnavailable) { setRefreshing(true); setLoaded(false) } }, 5000)
    return () => clearInterval(timer)
  }, [mode, live, hideUnavailable, last])
  const src = mode === 'mjpeg' ? `/api/cameras/${cameraId}/mjpeg` : `/api/cameras/${cameraId}/snapshot?t=${stamp}`
  return <div className="absolute inset-0 bg-black z-10">
    {(!hideUnavailable || !failed || refreshing) && <img ref={image} key={mode} src={src} alt={mode === 'mjpeg' ? t('camera.video') : t('camera.image')}
      className="w-full h-full object-contain" style={hideUnavailable && !loaded ? { visibility: 'hidden' } : undefined}
      onLoad={() => { last.current = Date.now(); setRefreshing(false); setLoaded(true); if (mode === 'mjpeg') setLive(true); setFailed(false) }}
      onError={() => { setRefreshing(false); setLoaded(false); if (mode === 'mjpeg') setMode('snapshot'); else setFailed(true) }} />}
    {(!hideUnavailable || stalled) && <p role="status" className="absolute bottom-0 inset-x-0 bg-black/80 text-white text-xs p-2">
      {stalled || (mode === 'mjpeg' ? (live ? t('camera.mjpeg') : t('camera.stream'))
        : failed ? t('camera.no_images')
          : t('camera.fallback'))}
    </p>}
  </div>
}
