import { useTranslation } from '../../contexts/I18nContext'
import { RequestFallback, requestMessage } from '../../i18n/requestError'
import { useEffect, useRef, useState } from 'react'
import { auth } from '../../api'
import type { User } from '../../types'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { imageBudget, preview, maintenanceAudience, type Preview } from './maintenanceMedia'

function previewError(err: unknown) {
  return err instanceof Error && err.message ? err : new RequestFallback(t => t('vis.preview_unavailable'))
}

export default function BoundedVisionImage({ path, audience, selected = false, alt, className, onClick, onImage }: { path: string; audience: string; selected?: boolean; alt: string; className?: string; onClick?: () => void; onImage?: (value: Preview | null) => void }) {
  const { t } = useTranslation()
  const host = useRef<HTMLDivElement | null>(null)
  const [visible, setVisible] = useState(selected || typeof IntersectionObserver === 'undefined')
  useEffect(() => {
    if (selected || typeof IntersectionObserver === 'undefined') { setVisible(true); return }
    const observer = new IntersectionObserver(entries => { setVisible(entries.some(entry => entry.isIntersecting)); if (entries.some(entry => entry.isIntersecting)) activeLease.current?.touch() })
    if (host.current) observer.observe(host.current)
    return () => observer.disconnect()
  }, [selected])
  const queryClient = useQueryClient()
  const { data: principal } = useQuery<User | null>({ queryKey: ['auth', 'me'], queryFn: auth.me, enabled: false })
  const liveAudience = maintenanceAudience(principal)
  const activeLease = useRef<ReturnType<typeof imageBudget.reserve> | null>(null)
  const [image, setImage] = useState<Preview | null>(null), [error, setError] = useState<Error | null>(null), [retry, setRetry] = useState(0)
  const callback = useRef(onImage); callback.current = onImage
  useEffect(() => {
    setImage(null); setError(null); callback.current?.(null)
    if (!visible || !audience || liveAudience !== audience) return
    let live = true; let lease: ReturnType<typeof imageBudget.reserve> | undefined
    try {
      lease = imageBudget.reserve(audience, selected, () => { if (live) { setImage(null); callback.current?.(null); setError(new RequestFallback(t => t('vis.preview_retired_to_keep_image_memory_bounded'))) } })
      activeLease.current = lease
      preview(path, lease, () => maintenanceAudience(queryClient.getQueryData<User | null>(['auth', 'me'])) === audience).then(value => { if (live && !lease!.controller.signal.aborted) { setImage(value); callback.current?.(value) } }).catch(err => { lease!.release(); if (live) setError(previewError(err)) })
    } catch (err) { setError(previewError(err)) }
    return () => { live = false; lease?.release(); callback.current?.(null) }
  }, [path, audience, liveAudience, selected, retry, visible])
  return <div ref={host} className={className}>{image && liveAudience === audience ? <img src={image.url} alt={alt} className={className} onClick={() => { activeLease.current?.touch(); onClick?.() }} onError={() => { activeLease.current?.release(); setImage(null); callback.current?.(null); setError(new RequestFallback(t => t('vis.jpeg_decode_failed_refresh_the_preview'))) }} /> : <div className={className}><span>{!visible ? t('vis.preview_outside_visible_area') : requestMessage(error, t) || t('vis.loading_bounded_preview')}</span>{error && <button type="button" onClick={() => setRetry(value => value + 1)}>{t('vis.retry_preview')}</button>}</div>}</div>
}
