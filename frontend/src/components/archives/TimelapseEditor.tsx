import { useTranslation } from '../../contexts/I18nContext'
import { useMediaRetry } from '../../hooks/useMediaRetry'
import { requestMessage } from '../../i18n/requestError'
import { displayNumber, frameCount } from './timelapseLabels'
import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { auth, timelapses } from '../../api'
import type { Timelapse, User } from '../../types'
import { canDo } from '../../permissions'
import type { TimelapseEditReceipt } from '../../api/cameras'
const audience = (u: User | null | undefined) => u && u.id > 0 ? JSON.stringify([u.id, u.username, u.role, u.group_id]) : ''
type Attempt = { operationId: string; etag: string; kind: 'trim' | 'speed'; body: Record<string, number> }
// Mounted even when closed: ambiguity survives close/reopen.
export default function TimelapseEditor({ row, onClose, onComplete }: { row: Timelapse | null; onClose: () => void; onComplete: (r: TimelapseEditReceipt) => void }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const { data: user } = useQuery<User | null>({ queryKey: ['auth', 'me'], queryFn: auth.me, enabled: false })
  const owner = audience(user), key = owner && row ? `${owner}:${row.id}` : ''
  const video = useRef<HTMLVideoElement | null>(null), previewRange = useRef<{ start: number; end: number; pending?: boolean } | null>(null)
  const liveKey = useRef(key); liveKey.current = key
  const epoch = useRef(0), abort = useRef<AbortController | null>(null), attempts = useRef(new Map<string, Attempt>()), busy = useRef(false)
  const [etag, setEtag] = useState(''), [pending, setPending] = useState(false), [error, setError] = useState(''), [needsReload, setNeedsReload] = useState(false)
  const [start, setStart] = useState('0'), [end, setEnd] = useState(''), [speed, setSpeed] = useState('1'), [receipt, setReceipt] = useState<TimelapseEditReceipt | null>(null)
  const [duration, setDuration] = useState<number | null>(null)
  const permitted = !!user && ['admin', 'operator'].includes(user.role) && canDo('printers.edit')
  const preview = useMediaRetry(row && key && permitted && etag ? row.id : null, etag)
  const resultTag = receipt ? `"${receipt.result_nonce}"` : undefined
  const result = useMediaRetry(key && permitted && receipt?.playback_available ? receipt.result_tid : null, resultTag)
  const current = (generation: number) => !!owner && liveKey.current === key && canDo('printers.edit') && audience(client.getQueryData<User | null>(['auth', 'me'])) === owner && generation === epoch.current
  useEffect(() => {
    epoch.current++; abort.current?.abort(); busy.current = false
    previewRange.current = null
    setPending(false); setError(''); setEtag(''); setReceipt(null); setStart('0'); setEnd(''); setSpeed('1'); setDuration(null); setNeedsReload(attempts.current.has(key))
    if (!key || !row || !permitted) return
    const generation = epoch.current, controller = new AbortController(); abort.current = controller; busy.current = true; setPending(true)
    timelapses.detail(row.id, controller.signal).then(detail => { if (current(generation)) { setEtag(detail.etag); if (detail.row.duration_seconds != null) { setEnd(String(detail.row.duration_seconds)); if (Number.isFinite(detail.row.duration_seconds) && detail.row.duration_seconds > 0) setDuration(detail.row.duration_seconds) } } })
      .catch(err => { if (current(generation) && !controller.signal.aborted) setError(requestMessage(err, t) || t('tl.verify_error')) })
      .finally(() => { if (current(generation)) { busy.current = false; setPending(false) } })
    return () => { epoch.current++; controller.abort() }
  }, [key, permitted])
  async function reload() {
    if (!row || busy.current || !permitted || !current(epoch.current)) return
    const generation = epoch.current, controller = new AbortController(); abort.current = controller; busy.current = true; setPending(true); setError('')
    try {
      const attempt = attempts.current.get(key)
      if (attempt) {
        try { const result = await timelapses.editReceipt(row.id, attempt.operationId, controller.signal); if (!current(generation)) return; setReceipt(result); onComplete(result) }
        catch (err: any) { if (err?.status !== 404) throw err }
      }
      const detail = await timelapses.detail(row.id, controller.signal)
      if (!current(generation)) return
      setEtag(detail.etag); attempts.current.delete(key); setNeedsReload(false); setError(t('tl.reload_success'))
    } catch (err: any) { if (current(generation) && !controller.signal.aborted) setError(requestMessage(err, t) || t('tl.unresolved')) }
    finally { if (current(generation)) { busy.current = false; setPending(false) } }
  }
  async function submit(kind: 'trim' | 'speed', replay = false) {
    if (!row || busy.current || !permitted || !current(epoch.current) || (!replay && needsReload) || !etag || !canDo('printers.edit')) return
    const generation = epoch.current, controller = new AbortController(); abort.current = controller
    const body: Record<string, number> = kind === 'trim' ? { start_seconds: Number(start), end_seconds: Number(end) } : { multiplier: Number(speed) }
    if (!replay && kind === 'trim' && (!end || !Number.isFinite(body.start_seconds) || !Number.isFinite(body.end_seconds) || body.start_seconds < 0 || body.end_seconds <= body.start_seconds)) { setError(t('tl.range')); return }
    const attempt = replay ? attempts.current.get(key) : { operationId: crypto.randomUUID().replaceAll('-', ''), etag, kind, body }
    if (!attempt) return
    attempts.current.set(key, attempt); busy.current = true; setPending(true); setError('')
    try {
      const result = await timelapses.edit(row.id, attempt.kind, attempt.body, attempt.etag, attempt.operationId, controller.signal)
      if (!current(generation)) return
      attempts.current.delete(key); setNeedsReload(false); setReceipt(result); setEtag(''); onComplete(result)
    } catch (err: any) { if (current(generation)) { setNeedsReload(true); setError(t('tl.edit_retry', { message: requestMessage(err, t) || t('tl.edit_error') })) } }
    finally { if (current(generation)) { busy.current = false; setPending(false) } }
  }
  function previewSelection() {
    const range = { start: Number(start), end: Number(end) }
    if (!Number.isFinite(range.start) || range.start < 0 || !(range.end > range.start)) return
    if (preview.failed) {
      preview.retry()
      previewRange.current = { ...range, pending: true }
      return
    }
    playPreview(range)
  }
  function playPreview(range: { start: number; end: number }) {
    const player = video.current
    if (!player || preview.failed) return
    player.currentTime = range.start
    previewRange.current = { start: range.start, end: range.end }
    player.play().catch(() => {
      // Media errors are handled by the stream check, including a pending retry.
      if (player === video.current && !player.error) setError(t('tl.preview_unavailable'))
    })
  }
  if (!row || !owner || !permitted) return null
  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"><section role="dialog" aria-modal="true" aria-label={t('tl.editor')} className="w-full max-w-2xl max-h-[90vh] overflow-y-auto rounded-lg border bg-[var(--brand-card-bg)] p-4 space-y-3">
    <h2>{t('tl.edit', { id: row.id })}</h2><button onClick={onClose}>{t('tl.close_editor')}</button><p>{t('tl.edit_help')}</p>
    {etag && <video key={preview.reloadKey} ref={video} controls src={timelapses.streamUrl(row.id, etag)} onError={preview.onError}
      onLoadedMetadata={() => { if (preview.attempt && previewRange.current) playPreview(previewRange.current) }}
      onCanPlay={() => { if (previewRange.current?.pending) playPreview(previewRange.current) }}
      onTimeUpdate={() => { if (video.current && previewRange.current && video.current.currentTime >= previewRange.current.end) { video.current.pause(); previewRange.current = null } }} />}
    {preview.failed && <p role="alert">{preview.error || t('tl.preview_error')}</p>}
    {duration != null && <div className="space-y-1">
      <label className="block">{t('tl.trim_start')} <input type="range" aria-label={t('tl.trim_start')} min="0" max={duration} step="0.1" value={Math.min(Number(start) || 0, duration)} disabled={pending} onChange={e => { const value = Number(e.target.value); setStart(e.target.value); if (Number(end) <= value) setEnd(String(Math.min(duration, value + 0.1))) }} /></label>
      <label className="block">{t('tl.trim_end')} <input type="range" aria-label={t('tl.trim_end')} min="0" max={duration} step="0.1" value={Math.min(Number(end) || duration, duration)} disabled={pending} onChange={e => { const value = Number(e.target.value); setEnd(e.target.value); if (Number(start) >= value) setStart(String(Math.max(0, value - 0.1))) }} /></label>
    </div>}
    <label>{t('tl.start')} <input type="number" lang="en" min="0" step="any" value={start} disabled={pending} onChange={e => setStart(e.target.value)} /></label>
    <label>{t('tl.end')} <input type="number" lang="en" min="0" step="any" value={end} disabled={pending} onChange={e => setEnd(e.target.value)} /></label>
    <button disabled={pending || !etag} onClick={previewSelection}>{t('tl.preview')}</button>
    <button disabled={pending || needsReload || !etag} onClick={() => submit('trim')}>{t('tl.trim')}</button>
    <label>{t('tl.speed')} <select value={speed} disabled={pending} onChange={e => setSpeed(e.target.value)}>{[.5,1,1.5,2,4,8].map(value => <option key={value} value={value}>{t('tl.multiplier', { value: displayNumber(value, t) })}</option>)}</select></label>
    <button disabled={pending || needsReload || !etag} onClick={() => submit('speed')}>{t('tl.create_speed')}</button>
    {pending && <p>{t('tl.processing')}</p>}{error && <p role="alert">{error}</p>}
    {needsReload && <><button disabled={pending} onClick={reload}>{t('tl.reload')}</button><button disabled={pending} onClick={() => submit(attempts.current.get(key)?.kind || 'trim', true)}>{t('tl.retry_edit')}</button></>}
    {receipt && <div><p>{t('tl.completed', {
      frames: frameCount(receipt.frame_count, t),
      duration: t('tl.seconds', { count: receipt.duration_seconds, number: displayNumber(receipt.duration_seconds, t) }),
    })}</p>{receipt.playback_available ? <>
      <video key={result.reloadKey} controls src={timelapses.streamUrl(receipt.result_tid, resultTag)} onError={result.onError} />
      {result.failed && <div className="flex items-center gap-2"><p role="alert">{result.error || t('tl.preview_error')}</p>
        <button type="button" className="text-sm underline" onClick={result.retry}>{t('common.retry')}</button></div>}
      <a href={timelapses.downloadUrl(receipt.result_tid, resultTag)}>{t('tl.download_edit')}</a>
    </> : <p>{t('tl.old_version')}</p>}</div>}
  </section></div>
}
