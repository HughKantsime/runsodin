import { type RefObject, useCallback, useEffect, useRef, useState } from 'react'
import useWebRTC from './useWebRTC'
import { useTranslation } from '../contexts/I18nContext'

export function cameraLabel(camera: { name?: string | null; nickname?: string | null; model?: string | null }) {
  const name = camera.nickname?.trim() || camera.name?.trim()
  const model = camera.model?.trim()
  return name && model && name.toLowerCase() !== model.toLowerCase() ? name + ' · ' + model : name || model || ''
}

// Allow two missed five-second snapshots before reporting a stalled picture.
export function usePictureAge(target: RefObject<Element | null>, enabled: boolean) {
  const { t, formatLocale } = useTranslation()
  const [since, setSince] = useState<number | null>(null)
  const last = useRef<number | null>(null)
  const reset = useCallback((stamp: number | null) => {
    last.current = stamp
    setSince(null)
  }, [])
  useEffect(() => {
    setSince(null)
    if (!enabled) return
    let inView = true
    const restart = () => reset(last.current == null ? null : Date.now())
    const observer = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (entry.isIntersecting === inView) continue
        inView = entry.isIntersecting
        restart()
      }
    })
    if (target.current) observer?.observe(target.current)
    document.addEventListener('visibilitychange', restart)
    const timer = setInterval(() => {
      if (document.hidden || !inView) return
      const stamp = last.current
      setSince(stamp != null && Date.now() - stamp >= 12000 ? stamp : null)
    }, 1000)
    return () => {
      clearInterval(timer)
      observer?.disconnect()
      document.removeEventListener('visibilitychange', restart)
    }
  }, [target, enabled, reset])
  return { last, reset, stalled: since == null ? null : t('camera.stalled', {
    time: new Date(since).toLocaleTimeString(formatLocale, { hour: '2-digit', minute: '2-digit', second: '2-digit' }),
  }) }
}

export default function useCameraPicture(cameraId: number, options?: Parameters<typeof useWebRTC>[1]) {
  const stream = useWebRTC(cameraId, options)
  const { videoRef, status, fallback } = stream
  const { last, reset, stalled } = usePictureAge(videoRef, status === 'live' && !fallback)
  useEffect(() => { reset(null) }, [cameraId, fallback, reset])
  useEffect(() => {
    const video = videoRef.current as HTMLVideoElement | null
    if (!video || status !== 'live') return
    last.current = Date.now()
    if (video.requestVideoFrameCallback) {
      const frame = () => {
        last.current = Date.now()
        handle = video.requestVideoFrameCallback(frame)
      }
      let handle = video.requestVideoFrameCallback(frame)
      return () => video.cancelVideoFrameCallback(handle)
    }
    const progress = () => { last.current = Date.now() }
    video.addEventListener('timeupdate', progress)
    return () => video.removeEventListener('timeupdate', progress)
  }, [cameraId, status, videoRef, last])
  return { ...stream, stalled: fallback ? null : stalled }
}
