import { useTranslation } from '../../contexts/I18nContext'
import jsQR from 'jsqr'
import { useEffect, useId, useRef, useState } from 'react'

interface Props {
  onCode: (text: string) => void | boolean | Promise<void | boolean>
  onCameraError?: (message: string) => void
  label: string
  placeholder?: string
  submitLabel?: string
  active?: boolean
  hidden?: boolean
  disabled?: boolean
  normalizeTyped?: (text: string) => string
}

export default function CodeScanner({ onCode, label, placeholder, submitLabel,
  active = true, hidden = false, disabled = false, onCameraError, normalizeTyped }: Props) {
  const { t } = useTranslation()
  const inputId = useId()
  const video = useRef<HTMLVideoElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const handle = useRef(onCode)
  handle.current = onCode
  const busy = useRef(false)
  const paused = useRef(disabled)
  paused.current = disabled
  const [manual, setManual] = useState(false)
  const [noCamera, setNoCamera] = useState(false)
  const [value, setValue] = useState('')
  const [error, setError] = useState('')
  const [scanning, setScanning] = useState(false)

  async function submit(code: string) {
    if (!code || busy.current || paused.current) return
    busy.current = true
    try { return await handle.current(code) !== false }
    catch (e) { setError(e instanceof Error ? e.message : t('rfid.unreadable')); return false }
    finally { busy.current = false }
  }

  useEffect(() => {
    if (!active) {
      setManual(false)
      setNoCamera(false)
      setValue('')
      setError('')
      return
    }
    if (hidden || manual) return
    let closed = false
    let stream: MediaStream | undefined
    let interval: ReturnType<typeof setInterval> | undefined
    let lastCode = ''
    async function start() {
      try {
        const media = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } })
        if (closed || !video.current) { media.getTracks().forEach(track => track.stop()); return }
        stream = media
        video.current.srcObject = media
        await video.current.play()
        if (closed) return
        setScanning(true)
        interval = setInterval(() => {
          const frame = video.current, surface = canvas.current
          if (!frame?.videoWidth || !frame.videoHeight || !surface || busy.current || paused.current) return
          surface.width = frame.videoWidth
          surface.height = frame.videoHeight
          const context = surface.getContext('2d')
          if (!context) return
          context.drawImage(frame, 0, 0)
          const image = context.getImageData(0, 0, surface.width, surface.height)
          const code = jsQR(image.data, image.width, image.height)?.data || ''
          if (code && code !== lastCode) void submit(code)
          lastCode = code
        }, 200)
      } catch (err) {
        if (!closed) {
          const unavailable = !navigator.mediaDevices?.getUserMedia ||
            (typeof err === 'object' && err !== null && 'name' in err && err.name === 'NotFoundError')
          setNoCamera(unavailable)
          const report = onCameraError ?? setError
          report(unavailable ? t('rfid.no_camera')
            : t('rfid.denied'))
          setManual(true)
        }
      }
    }
    void start()
    return () => { closed = true; clearInterval(interval); stream?.getTracks().forEach(track => track.stop()); setScanning(false) }
  }, [active, hidden, manual, onCameraError, t])

  if (!active || hidden) return null
  return <div className="min-w-0 space-y-2">
    {error && <p role="status">{error}</p>}
    {manual ? <form className="space-y-2" onSubmit={async e => {
      e.preventDefault()
      const code = value.trim()
      if (code && await submit(normalizeTyped ? normalizeTyped(code) : code)) {
        setValue(current => current === value ? '' : current)
      }
    }}>
      <label htmlFor={inputId} className="block text-sm">{label}</label>
      <div className="flex flex-wrap gap-2">
        <input id={inputId} className="min-w-0 flex-1 rounded-md border px-3 py-2" value={value} placeholder={placeholder}
          onChange={e => setValue(e.target.value)} />
        <button type="submit" disabled={disabled} className="rounded-md bg-[var(--brand-primary)] px-4 py-2">{submitLabel ?? t('rfid.use')}</button>
      </div>
    </form> : <div className="relative">
      <video ref={video} playsInline muted className="w-full rounded-md bg-black aspect-square object-cover" />
      <canvas ref={canvas} className="hidden" />
      <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
        <div className="w-48 h-48 border-2 border-[var(--brand-primary)] rounded-md opacity-50" />
      </div>
      {scanning && <span className="absolute bottom-2 left-1/2 -translate-x-1/2 bg-black/70 px-3 rounded-full">{t('rfid.scanning')}</span>}
    </div>}
    {!noCamera && <button type="button" className="w-full text-sm underline" onClick={() => { setError(''); onCameraError?.(''); setManual(!manual) }}>
      {manual ? t('rfid.camera') : t('rfid.manual')}
    </button>}
  </div>
}
