import { useTranslation } from '../../contexts/I18nContext'
import { requestMessage } from '../../i18n/requestError'
import type { Translate } from '../../i18n/translate'
import { displayNumber, frameCount } from '../../components/archives/timelapseLabels'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { useFoundry } from '../../hooks/themePreferences'
import PageState from '../../components/ui/PageState'
import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import toast from 'react-hot-toast'
import type { ApiError } from '../../api/client'
import { Film } from 'lucide-react'
import { auth, timelapses, printers } from '../../api'
import { canDo } from '../../permissions'
import type { User, Timelapse } from '../../types'
import ConfirmModal from '../../components/shared/ConfirmModal'
import TimelapseFactsRecheck from '../../components/archives/TimelapseFactsRecheck'
import TimelapseEditor from '../../components/archives/TimelapseEditor'
import { parseServerDate } from '../../utils/shared'

function audience(user: User | null | undefined) {
  return user && Number.isInteger(user.id) && user.id > 0 ? JSON.stringify([user.id, user.username, user.role, user.group_id]) : ''
}
function statusLabel(code: string, t: Translate) {
  switch (code) {
    case 'ready': return t('tl.ready')
    case 'capturing': return t('tl.capturing')
    case 'encoding': return t('tl.encoding')
    case 'failed': return t('tl.failed')
    case 'deleting': return t('tl.deleting')
    default: return code
  }
}
function RecordingDuration({ seconds, t }: { seconds: number; t: Translate }) {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0 || seconds > Number.MAX_SAFE_INTEGER) return null
  const whole = Math.floor(seconds)
  return <p>{t('tl.duration', { minutes: displayNumber(Math.floor(whole / 60), t), seconds: whole % 60 })}</p>
}
function archiveTag(row: Timelapse) { return inArchive(row) && row.archive_version ? `"${row.archive_version}"` : undefined }
function inArchive(row: Timelapse) { return !!row.original && row.original !== 'present' }
function waitingForPicture(row: Timelapse) {
  if (row.status !== 'ready' || row.has_poster !== false || !row.completed_at) return false
  const age = Date.now() - parseServerDate(row.completed_at).getTime()
  // The browser's clock may run behind the server's, so a finish time slightly in the future still counts.
  return Math.abs(age) < 15 * 60 * 1000
}
function RecordingPicture({ row }: { row: Timelapse }) {
  const [failed, setFailed] = useState(false)
  if (failed) return null
  return <div className="aspect-video overflow-hidden rounded">
    <img loading="lazy" alt="" className="h-full w-full object-cover"
      src={timelapses.posterUrl(row.id, row.poster_version ? `"${row.poster_version}"` : archiveTag(row))}
      onError={() => setFailed(true)} />
  </div>
}
function deletionMessage(detail: string | undefined, status: number | undefined, t: Translate) {
  if (detail === 'The recording is busy. Please try again.') return t('tl.busy')
  const prefix = 'Timelapse retirement refused: '
  if (detail?.startsWith(prefix)) return t('tl.delete_refused', { code: detail.slice(prefix.length) })
  if (status && status >= 500) {
    if (detail === 'ODIN could not verify the recording files. Check their contents and permissions before retrying.') {
      return t('tl.removal_unverified')
    }
    return t('tl.delete_error')
  }
  return detail || t('tl.delete_error')
}
type Selection = { row: Timelapse; etag: string; owner: string; epoch: number }
type DeleteRun = { stopped: boolean; closed: boolean; wake?: () => void }
export default function Timelapses() {
  const { t, formatLocale } = useTranslation()
  const foundry = useFoundry()
  const phone = useMediaQuery('(max-width: 639px), (pointer: coarse) and (max-height: 639px)')
  const client = useQueryClient()
  const { data: user } = useQuery<User | null>({ queryKey: ['auth', 'me'], queryFn: auth.me, enabled: false })
  const owner = audience(user), current = () => audience(client.getQueryData<User | null>(['auth', 'me'])) === owner && !!owner
  const [printer, setPrinter] = useState(''), [status, setStatus] = useState(''), [offset, setOffset] = useState(0)
  const [selection, setSelection] = useState<Selection | null>(null), [playing, setPlaying] = useState<{ row: Timelapse; owner: string; epoch: number; restarted: boolean } | null>(null)
  const [editing, setEditing] = useState<{ row: Timelapse; owner: string } | null>(null)
  const [error, setError] = useState(''), [pending, setPending] = useState(false), [confirm, setConfirm] = useState(false)
  const generation = useRef(0), pendingRef = useRef(false), controller = useRef<AbortController | null>(null)
  const deleteRun = useRef<DeleteRun | null>(null)
  const [progress, setProgress] = useState<{ step: number; stopping?: boolean } | null>(null)
  const stoppedNote = useRef<HTMLDivElement>(null)
  const playbackController = useRef<AbortController | null>(null)
  const limit = 24
  const rows = useQuery({ queryKey: ['timelapses', owner, printer, status, offset], enabled: !!owner, queryFn: () => timelapses.list({ printer_id: printer || undefined, status: status || undefined, limit, offset }),
    refetchInterval: query => {
      const items = query.state.data?.timelapses
      if (items?.some(row => row.original === 'removing' || row.original === 'restoring')) return 5000
      return items?.some(waitingForPicture) ? 30000 : false
    },
  })
  const printerRows = useQuery({ queryKey: ['timelapse-printers', owner], enabled: !!owner, queryFn: () => printers.list() })
  function cancelRequests() {
    generation.current++
    deleteRun.current?.wake?.()
    deleteRun.current = null
    controller.current?.abort()
    controller.current = null
    playbackController.current?.abort()
    playbackController.current = null
  }
  const retire = () => { cancelRequests(); pendingRef.current = false; setPending(false); setProgress(null); setSelection(null); setPlaying(null); setConfirm(false) }
  useEffect(() => { retire(); setEditing(null); setError(''); setOffset(0); setPrinter(''); setStatus(''); return cancelRequests }, [owner])
  useEffect(() => {
    // Release is unavailable on phones. Treat a hidden repeat like a dialog close.
    if (phone && progress && selection?.row.needs_attention) stopDelete(true)
  }, [phone, progress, selection])
  const canDelete = user?.role === 'admin' && canDo('printers.edit')
  const canEdit = !!user && ['admin', 'operator'].includes(user.role) && canDo('printers.edit')
  async function prepare(row: Timelapse) {
    if (!current() || !canDelete || !canDo('printers.edit') || pendingRef.current) return
    retire(); const epoch = generation.current; const abort = new AbortController(); controller.current = abort
    setError(''); setPending(true); pendingRef.current = true
    try {
      const detail = await timelapses.detail(row.id, abort.signal)
      if (!current() || epoch !== generation.current || !canDo('printers.edit')) return
      // Someone else may have released this recording, and its number can be used again.
      if (detail.row.created_at !== row.created_at || !!detail.row.needs_attention !== !!row.needs_attention) {
        setError(t('tl.changed'))
        await client.invalidateQueries({ queryKey: ['timelapses', owner] })
        return
      }
      if (detail.row.needs_attention && (phone || !detail.row.leftovers?.length)) {
        setError(t('tl.review'))
        await client.invalidateQueries({ queryKey: ['timelapses', owner] })
        return
      }
      setSelection({ ...detail, owner, epoch }); setConfirm(true)
    } catch (err) { if (current() && epoch === generation.current && !abort.signal.aborted) setError(err instanceof Error ? requestMessage(err, t)! : t('tl.verify_error')) }
    finally { if (current() && epoch === generation.current) { pendingRef.current = false; setPending(false) } }
  }
  function stopDelete(close: boolean) {
    const run = deleteRun.current
    if (!run) return
    run.stopped = true
    run.closed = close
    if (close) { setConfirm(false); setSelection(null) }
    else setProgress(value => value && { ...value, stopping: true })
    // Only interrupt the pause. An outstanding request still owns the pending flag.
    run.wake?.()
  }
  async function remove() {
    const chosen = selection
    if (!chosen || pendingRef.current || !current() || chosen.owner !== owner || chosen.epoch !== generation.current || !canDelete || !canDo('printers.edit')) return
    if (chosen.row.needs_attention && phone) return
    const { row: { id }, etag, epoch } = chosen
    const request = chosen.row.needs_attention ? timelapses.release : timelapses.delete
    const abort = new AbortController(); controller.current = abort
    const run: DeleteRun = { stopped: false, closed: false }
    deleteRun.current = run
    pendingRef.current = true; setPending(true); setError('')
    try {
      for (let step = 1; ; step++) {
        try {
          await request(id, etag, abort.signal)
          break
        } catch (err: any) {
          if (!current() || epoch !== generation.current) return
          if (run.closed) { void client.invalidateQueries({ queryKey: ['timelapses', owner] }); return }
          if (err?.status !== 503 || err.code !== 'timelapse_delete_continues') throw err
          // The recording is partly deleted now: the list must stop offering it for playback.
          if (step === 1) void client.invalidateQueries({ queryKey: ['timelapses', owner] })
        }
        if (!run.stopped) {
          setProgress({ step: step + 1 })
          // Give other printers time to save frames between media locks.
          await new Promise<void>(resolve => {
            const timer = setTimeout(resolve, 10000)
            run.wake = () => { clearTimeout(timer); resolve() }
          })
          run.wake = undefined
        }
        if (!current() || epoch !== generation.current || run.closed) return
        if (run.stopped) {
          setError(t('tl.delete_stopped', { retry: retryLabel }))
          // The Stop button that had the focus goes away.
          setTimeout(() => stoppedNote.current?.focus())
          return
        }
        if (!canDo('printers.edit')) { retire(); return }
      }
      if (!current() || epoch !== generation.current) return
      retire(); await client.invalidateQueries({ queryKey: ['timelapses', owner] })
    } catch (err: any) {
      if (!current() || epoch !== generation.current || abort.signal.aborted) return
      const interrupted = !chosen.row.needs_attention && err?.status >= 500 &&
        err.detail === 'The recordings folder changed after deletion started. This deletion cannot resume on the new copy.'
      if (err?.status === 409 || interrupted) {
        retire()
        setError(interrupted ? t('tl.removal_interrupted') : t('tl.files_changed'))
        await client.invalidateQueries({ queryKey: ['timelapses', owner] })
      } else if (err?.status === 412) {
        setConfirm(false); setSelection(null)
        setError(t('tl.reconfirm'))
        await client.invalidateQueries({ queryKey: ['timelapses', owner] })
      } else if (chosen.row.needs_attention) setError(t('tl.release_error'))
      else setError(deletionMessage(err?.detail, err?.status, t))
    } finally {
      if (current() && epoch === generation.current) {
        deleteRun.current = null
        setProgress(null)
        pendingRef.current = false
        setPending(false)
      }
    }
  }
  async function retryVideo(row: Timelapse) {
    if (!current() || !canEdit || !canDo('printers.edit') || pendingRef.current) return
    retire()
    const epoch = generation.current
    const abort = new AbortController()
    controller.current = abort
    pendingRef.current = true
    setPending(true)
    setError('')
    try {
      await timelapses.retryVideo(row.id, abort.signal)
    } catch (err) {
      if (!current() || epoch !== generation.current) return
      const failure = err as ApiError
      if (failure.status === 409) toast.error(failure.detail === 'busy' ? t('tl.retry_video_busy') : t('tl.retry_video_unavailable'))
      else toast.error(requestMessage(failure, t) || t('tl.retry_video_unavailable'))
    } finally {
      if (current() && epoch === generation.current) {
        await client.invalidateQueries({ queryKey: ['timelapses', owner] })
        if (current() && epoch === generation.current) { pendingRef.current = false; setPending(false) }
      }
    }
  }
  async function restore(row: Timelapse) {
    const etag = archiveTag(row)
    if (!etag || !current() || !canEdit || !canDo('printers.edit') || pendingRef.current) return
    retire()
    const epoch = generation.current
    const abort = new AbortController()
    controller.current = abort
    pendingRef.current = true
    setPending(true)
    setError('')
    try {
      await timelapses.restore(row.id, etag, abort.signal)
    } catch (err) {
      if (current() && epoch === generation.current) setError(err instanceof Error ? requestMessage(err, t)! : t('tl.restore_error'))
    } finally {
      if (current() && epoch === generation.current) {
        pendingRef.current = false
        setPending(false)
        client.invalidateQueries({ queryKey: ['timelapses', owner] })
        client.invalidateQueries({ queryKey: ['timelapse-archive'] })
      }
    }
  }
  function play(row: Timelapse, restarted = false) {
    if (!current()) return
    retire()
    setError('')
    setPlaying({ row, owner, epoch: generation.current, restarted })
  }
  async function playbackError(player: NonNullable<typeof playing>) {
    if (!current() || player.epoch !== generation.current || playbackController.current) return
    const abort = new AbortController()
    playbackController.current = abort
    let message: string | null = null
    try {
      await timelapses.checkMedia(player.row.id, abort.signal, archiveTag(player.row))
      if (player.restarted) message = t('tl.play_error')
    } catch (error) {
      if (error instanceof Error && error.name === 'AbortError') return
      message = error instanceof Error ? requestMessage(error, t)! : t('tl.play_error')
    } finally {
      if (playbackController.current === abort) playbackController.current = null
    }
    if (!current() || player.epoch !== generation.current || abort.signal.aborted) return
    if (message === null) return play(player.row, true)
    setError(message)
    client.invalidateQueries({ queryKey: ['timelapses', owner] })
  }
  async function download(row: Timelapse) {
    if (!current() || pendingRef.current) return
    retire(); const epoch = generation.current; const abort = new AbortController(); controller.current = abort; pendingRef.current = true; setPending(true); setError('')
    try {
      if (archiveTag(row)) await timelapses.checkMedia(row.id, abort.signal, archiveTag(row))
      else await timelapses.checkMedia(row.id, abort.signal)
      if (!current() || epoch !== generation.current) return
      const anchor = document.createElement('a'); anchor.href = timelapses.downloadUrl(row.id, archiveTag(row)); anchor.download = `odin_timelapse_${row.id}.mp4`; document.body.appendChild(anchor); anchor.click(); anchor.remove()
    } catch (err) { if (current() && epoch === generation.current && !abort.signal.aborted) setError(err instanceof Error ? requestMessage(err, t)! : t('tl.download_error')) }
    finally { if (current() && epoch === generation.current) { pendingRef.current = false; setPending(false) } }
  }
  if (!owner) return <div>{t('tl.sign_in')}</div>
  const items = rows.data?.timelapses || [], total = rows.data?.total || 0
  const active = selection?.owner === owner && selection.epoch === generation.current ? selection : null
  const releasing = !!active?.row.needs_attention
  const retryLabel = releasing ? t('tl.retry_release') : t('tl.retry_delete')
  const dialogOpen = confirm && !!active && !(phone && releasing)
  const alert = error && <PageState kind="error" role="alert" className="mb-4 [overflow-wrap:anywhere]">{error}</PageState>
  return <div className="p-4 md:p-6 space-y-4">
    <Link to="/cameras">{t('tl.back')}</Link><h1 className="text-xl flex items-center gap-2"><Film />{t('nav.timelapses')}</h1>
    <p className="text-sm text-[var(--brand-text-muted)]" data-testid="page-purpose">{t('tl.purpose')}</p>
    {total > 0 && <p className="text-sm text-[var(--brand-text-muted)]">{t('tl.provenance')}</p>}
    {user?.role === 'admin' && user.group_id == null && <TimelapseFactsRecheck key={owner} current={current} onComplete={() => { client.invalidateQueries({ queryKey: ['timelapses', owner] }) }} />}
    <div className="flex flex-wrap gap-3"><select className="max-w-full" aria-label={t('tl.printer_filter')} value={printer} onChange={e => { retire(); setPrinter(e.target.value); setOffset(0) }}><option value="">{t('jobs.printers')}</option>{(printerRows.data || []).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select>
      <select className="max-w-full" aria-label={t('tl.status_filter')} value={status} onChange={e => { retire(); setStatus(e.target.value); setOffset(0) }}><option value="">{t('edu.all_statuses')}</option>{['ready', 'capturing', 'encoding', 'failed', 'deleting'].map(value => <option key={value} value={value}>{statusLabel(value, t)}</option>)}</select></div>
    {rows.isLoading && <p>{t('tl.loading')}</p>}{rows.isError && <PageState kind="error" role="alert">{t('tl.list_error')} <button onClick={() => rows.refetch()}>{t('tl.retry_list')}</button></PageState>}
    {printerRows.isError && <PageState kind="error" role="alert">{t('tl.filter_error')} <button onClick={() => printerRows.refetch()}>{t('tl.retry_filters')}</button></PageState>}
    {!dialogOpen && alert}
    {!rows.isLoading && !rows.isError && !items.length && <p>{t('tl.empty')}</p>}
    <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">{items.map(row => <article key={row.id} className="border rounded-lg p-4 space-y-2 [overflow-wrap:anywhere]">
      {row.has_poster && <RecordingPicture key={row.poster_version} row={row} />}
      <h2>{row.printer_name || t('spools.printer', { id: row.printer_id })}</h2><p>{t('tl.recording', { id: row.id, status: statusLabel(row.status, t), frames: frameCount(row.frame_count, t) })}</p>
      {row.needs_attention && <p className="text-sm [overflow-wrap:anywhere]"><strong>{t('tl.attention')}</strong> {row.attention_reason}</p>}
      {row.archived_at && <p className="text-sm font-medium">{inArchive(row) ? t('tl.only') : t('tl.copied')} · {parseServerDate(row.archived_at).toLocaleDateString(formatLocale)}</p>}
      {row.created_at && <p>{parseServerDate(row.created_at).toLocaleString(formatLocale)}</p>}
      {row.duration_seconds != null && <RecordingDuration seconds={row.duration_seconds} t={t} />}
      {Number.isInteger(row.print_job_id) && (row.print_job_id ?? 0) > 0 && (row.print_name ? <p className="min-w-0 whitespace-normal [overflow-wrap:anywhere]">{row.print_name}<span className="block text-sm text-[var(--brand-text-muted)]">{t('tl.job', { id: row.print_job_id! })}</span></p> : <p>{t('tl.job', { id: row.print_job_id! })}</p>)}
      {row.status === 'ready' && <><button onClick={() => play(row)}>{t('tl.play', { id: row.id })}</button><button disabled={pending} onClick={() => download(row)}>{t('tl.download', { id: row.id })}</button></>}
      {row.status === 'ready' && inArchive(row) && (canEdit || row.original !== 'removed') && <>
        <p className="text-sm">{row.original === 'restoring' ? t('tl.restoring') : row.original === 'removing' ? t('tl.removing') : t('tl.restore_first')}</p>
        {row.original === 'restoring' && row.archive_reason && <p role="status">{t('tl.restore_retry', { reason: row.archive_reason })}</p>}
        {canEdit && row.original === 'removed' && <button disabled={pending} onClick={() => restore(row)}>{t('tl.restore')}</button>}
      </>}
      {canEdit && row.status === 'ready' && <button disabled={pending || inArchive(row)} onClick={() => { if (current()) { retire(); setEditing({ row, owner }) } }}>{t('tl.edit', { id: row.id })}</button>}
      {canDelete && row.needs_attention && !phone && <button disabled={pending} onClick={() => prepare(row)}>{t('tl.release', { id: row.id })}</button>}
      {canEdit && row.status === 'failed' && row.can_retry_video && <button className="max-w-full whitespace-normal" disabled={pending} onClick={() => retryVideo(row)}>{t('tl.retry_video')}</button>}
      {canDelete && !row.needs_attention && ['ready', 'failed', 'deleting'].includes(row.status) && <button data-foundry-ui={foundry ? 'button' : undefined} data-foundry-variant={foundry ? 'danger' : undefined} disabled={pending} onClick={() => prepare(row)}>{t('tl.delete', { id: row.id })}</button>}
    </article>)}</div>
    <div className="flex gap-4"><button disabled={!offset} onClick={() => { retire(); setOffset(Math.max(0, offset - limit)) }}>{t('common.previous')}</button><span>{t('vis.page', { page: displayNumber(Math.floor(offset / limit) + 1, t), total: displayNumber(Math.max(1, Math.ceil(total / limit)), t) })}</span><button disabled={offset + limit >= total} onClick={() => { retire(); setOffset(offset + limit) }}>{t('common.next')}</button></div>
    {playing?.owner === owner && playing.epoch === generation.current && <section aria-label={t('tl.player')}><button onClick={retire}>{t('tl.close_player')}</button><video key={`${owner}:${playing.row.id}:${playing.epoch}`} controls autoPlay src={timelapses.streamUrl(playing.row.id, archiveTag(playing.row))} onError={() => playbackError(playing)} /><button onClick={() => play(playing.row)}>{t('tl.retry_play')}</button></section>}
    <TimelapseEditor row={editing?.owner === owner ? editing.row : null} onClose={() => setEditing(null)} onComplete={() => { if (current()) client.invalidateQueries({ queryKey: ['timelapses', owner] }) }} />
    <ConfirmModal open={dialogOpen} pending={pending && !progress} confirmDisabled={pending}
      title={releasing ? t('tl.release_title') : t('tl.delete_title')}
      message={releasing ? t('tl.release_warning') : t('tl.delete_warning')}
      confirmText={error ? retryLabel : releasing ? t('tl.confirm_release') : t('tl.confirm_delete')}
      onConfirm={remove} onCancel={() => { if (progress) stopDelete(true); else { retire(); setError('') } }}>
      {/* Present before its text, so that screen readers announce the first step; each later step is read alone. */}
      <div role="status" aria-atomic="false" className={progress ? 'mb-2 text-sm [overflow-wrap:anywhere]' : undefined}>
        {progress && <>
          <p>{t('tl.delete_progress')}</p>
          <p className="mt-2 font-medium">{t('tl.delete_step', { step: displayNumber(progress.step, t) })}</p>
        </>}
      </div>
      {progress && <div className="mb-4 text-sm">
        <button className="min-h-11 rounded-md border px-4 py-2" data-foundry-ui={foundry ? 'button' : undefined}
          disabled={progress.stopping} onClick={() => stopDelete(false)}>{t('tl.stop_delete')}</button>
      </div>}
      <div ref={stoppedNote} tabIndex={-1} className="outline-none">{alert}</div>
      {releasing && <ul className="mb-4 max-h-48 overflow-auto text-sm [overflow-wrap:anywhere]">
        {active?.row.leftovers?.map(file => <li key={file.relative_path}>{file.relative_path}{file.reason === 'missing' ? t('tl.missing') : ''}</li>)}
      </ul>}
    </ConfirmModal>
  </div>
}
