import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import useCameraPicture, { cameraLabel } from '../../hooks/useCameraPicture'
import useCameraList from '../../hooks/useCameraList'
import CameraFallback, { type FallbackState } from '../printers/CameraFallback'
import { isPausedState } from '../../utils/shared'
import type { Camera, Printer, PrintJob } from '../../types'
import { activePrint, number, useFloorData } from './data'

export function CameraFeed({ camera, printer, job }: { camera: Camera; printer?: Printer; job?: PrintJob }) {
  const { t } = useTranslation()
  const { stalled, videoRef, status, fallback, retry } = useCameraPicture(camera.id)
  const [stream, setStream] = useState<FallbackState>({ transport: 'mjpeg', live: false, failed: false })
  const live = fallback ? stream.live : !stalled && status === 'live'
  const transport = fallback ? (stream.transport === 'mjpeg' ? 'MJPEG' : t('camera.snapshots')) : 'WebRTC'
  const failed = fallback ? stream.failed : ['error', 'disconnected'].includes(status)
  return <div className="f-camera-feed" aria-label={t('camera.name', { name: cameraLabel(camera) || t('common.printer') })}>
    <video ref={videoRef} autoPlay playsInline muted />
    <CameraFallback cameraId={camera.id} active={!!fallback} onState={setStream} hideUnavailable />
    <div className="f-camera-overlay f-mono"><span>{stalled || (live ? t('camera.live') : failed ? t('camera.unavailable') : fallback && stream.transport === 'snapshot' ? t('camera.snapshot') : t('camera.connecting'))} · {cameraLabel(camera)} · {transport}</span>
      <span>{[job?.awaiting_confirmation ? t('floor.confirmation') : number(job?.progress_percent) ? `${job.progress_percent}%` : '', !job?.awaiting_confirmation && number(job?.current_layer) && number(job?.total_layers) ? t('camera.layer', { current: job.current_layer, total: job.total_layers }) : '', number(printer?.nozzle_temp) ? t('floor.nozzle', { temp: Math.round(printer.nozzle_temp) }) : ''].filter(Boolean).join(' · ')}</span>
    </div>
    {failed && <div className="f-camera-empty"><p role="status">{t('camera.check')}</p><button className="f-button" type="button" onClick={retry}>{t('camera.retry')}</button></div>}
  </div>
}
export default function CameraView({ cameras, printers = [], prints = [], initialId }: { cameras: Camera[]; printers?: Printer[]; prints?: PrintJob[]; initialId?: number }) {
  const { t } = useTranslation()
  const [selection, select] = useState<number | 'wall'>(initialId || cameras[0]?.id)
  const root = useRef<HTMLElement>(null)
  const tabs = useRef<HTMLDivElement>(null)
  const [error, setError] = useState('')
  const selected = selection === 'wall' ? 'wall' : cameras.some(c => c.id === selection) ? selection : cameras[0]?.id
  // On a narrow screen the chooser scrolls sideways: keep the chosen camera's button in view.
  // Moves the strip only, never the page.
  useEffect(() => {
    const keepVisible = () => {
      const strip = tabs.current
      const active = strip?.querySelector<HTMLElement>('[aria-pressed="true"]')
      if (!strip || !active || strip.scrollWidth <= strip.clientWidth) return
      const box = strip.getBoundingClientRect()
      const tab = active.getBoundingClientRect()
      // A button wider than the strip is lined up by its start, so its name reads from the beginning.
      if (tab.left < box.left || tab.width > box.width) strip.scrollLeft += tab.left - box.left
      else if (tab.right > box.right) strip.scrollLeft += tab.right - box.right
    }
    keepVisible()
    // Only a change of width (rotation, window resize) re-centres: a phone's address bar hiding
    // while the page scrolls changes the height only and must not undo a sideways swipe.
    let width = window.innerWidth
    const onResize = () => { if (window.innerWidth !== width) { width = window.innerWidth; keepVisible() } }
    window.addEventListener('resize', onResize)
    // The chosen button changes width when its label does (" · paused") or when fonts arrive.
    const active = tabs.current?.querySelector('[aria-pressed="true"]')
    const observer = active && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(keepVisible) : null
    if (active) observer?.observe(active)
    return () => { window.removeEventListener('resize', onResize); observer?.disconnect() }
  }, [selected, cameras.length])
  async function fullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else if (root.current?.requestFullscreen) await root.current.requestFullscreen()
      else setError(t('camera.unsupported'))
    } catch { setError(t('camera.failed')) }
  }
  if (!cameras.length) return <p>{t('camera.none')}</p>
  return <section ref={root} className="f-camera-view" aria-label={t('cameras.title')}>
    <div className="f-camera-toolbar"><div ref={tabs} className="f-camera-tabs" role="group" aria-label={t('camera.choose')}>{cameras.map(camera => <button type="button" key={camera.id} aria-pressed={selected === camera.id} onClick={() => select(camera.id)}>{isPausedState(printers.find(p => p.id === camera.id)) ? t('camera.paused', { name: cameraLabel(camera) }) : cameraLabel(camera)}</button>)}<button type="button" aria-pressed={selected === 'wall'} onClick={() => select('wall')}>{t('camera.wall')}</button></div><button type="button" onClick={fullscreen}>{t('camera.full')}</button></div>
    {error && <p role="status">{error}</p>}
    <div className={selected === 'wall' ? 'f-camera-wall' : ''}>{cameras.filter(camera => selected === 'wall' || camera.id === selected).map(camera => {
      const printer = printers.find(p => p.id === camera.id)
      return <CameraFeed key={camera.id} camera={camera} printer={printer} job={printer ? activePrint(printer, prints) : undefined} />
    })}</div>
  </section>
}
export function FoundryCameras() {
  const { t } = useTranslation()
  const { id } = useParams()
  const cameras = useCameraList()
  const { fleet, prints } = useFloorData()
  return <div className="f-page"><div className="f-row"><h1>{t('nav.cameras')}</h1><Link className="f-button" to="/timelapses">{t('nav.timelapses')}</Link></div>
    {cameras.isError ? <p role="alert">{t('floor.camera_error')} <button onClick={() => cameras.refetch()}>{t('common.retry')}</button></p> : !cameras.ready || cameras.isLoading ? <p role="status">{t('cameraView.loading_cameras_2')}</p> : id && !cameras.data?.some(c => c.id === Number(id)) ? <p role="status">{t('cameraView.this_camera_is_unavailable')} <Link to="/cameras">{t('cameraView.view_cameras')}</Link></p> : <CameraView key={id || 'wall-page'} cameras={cameras.data || []} printers={fleet.data} prints={prints.data} initialId={id ? Number(id) : undefined} />}
  </div>
}
