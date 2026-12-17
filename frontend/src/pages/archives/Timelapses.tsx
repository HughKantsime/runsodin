import { useMediaQuery } from '../../hooks/useMediaQuery'
import { useFoundry } from '../../hooks/themePreferences'
import PageState from '../../components/ui/PageState'
import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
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
function durationLabel(seconds: number | null | undefined) {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0 || seconds > Number.MAX_SAFE_INTEGER) return null
  const whole = Math.floor(seconds)
  return `${Math.floor(whole / 60)}m ${whole % 60}s`
}
function archiveTag(row: Timelapse) { return inArchive(row) && row.archive_version ? `"${row.archive_version}"` : undefined }
function inArchive(row: Timelapse) { return !!row.original && row.original !== 'present' }
const provenance = 'Older recordings that ODIN cannot verify cannot be played or deleted. Trimming works on standard 30 fps recordings and keeps the previous version.'
type Selection = { row: Timelapse; etag: string; owner: string; epoch: number }
export default function Timelapses() {
  const foundry = useFoundry()
  const phone = useMediaQuery('(max-width: 639px), (pointer: coarse) and (max-height: 639px)')
  const client = useQueryClient()
  const { data: user } = useQuery<User | null>({ queryKey: ['auth', 'me'], queryFn: auth.me, enabled: false })
  const owner = audience(user), current = () => audience(client.getQueryData<User | null>(['auth', 'me'])) === owner && !!owner
  const [printer, setPrinter] = useState(''), [status, setStatus] = useState(''), [offset, setOffset] = useState(0)
  const [selection, setSelection] = useState<Selection | null>(null), [playing, setPlaying] = useState<{ row: Timelapse; owner: string; epoch: number } | null>(null)
  const [editing, setEditing] = useState<{ row: Timelapse; owner: string } | null>(null)
  const [error, setError] = useState(''), [pending, setPending] = useState(false), [confirm, setConfirm] = useState(false)
  const generation = useRef(0), pendingRef = useRef(false), controller = useRef<AbortController | null>(null)
  const limit = 24
  const rows = useQuery({ queryKey: ['timelapses', owner, printer, status, offset], enabled: !!owner, queryFn: () => timelapses.list({ printer_id: printer || undefined, status: status || undefined, limit, offset }),
    refetchInterval: query => query.state.data?.timelapses.some(row => row.original === 'removing' || row.original === 'restoring') ? 5000 : false,
  })
  const printerRows = useQuery({ queryKey: ['timelapse-printers', owner], enabled: !!owner, queryFn: () => printers.list() })
  const retire = () => { generation.current++; controller.current?.abort(); controller.current = null; pendingRef.current = false; setPending(false); setSelection(null); setPlaying(null); setConfirm(false) }
  useEffect(() => { retire(); setEditing(null); setError(''); setOffset(0); setPrinter(''); setStatus(''); return () => { generation.current++; controller.current?.abort() } }, [owner])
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
        setError('The recording changed. Check the list and try again.')
        await client.invalidateQueries({ queryKey: ['timelapses', owner] })
        return
      }
      if (detail.row.needs_attention && (phone || !detail.row.leftovers?.length)) {
        setError('This recording needs attention. Review the files on a tablet or computer.')
        await client.invalidateQueries({ queryKey: ['timelapses', owner] })
        return
      }
      setSelection({ ...detail, owner, epoch }); setConfirm(true)
    } catch (err) { if (current() && epoch === generation.current && !abort.signal.aborted) setError(err instanceof Error ? err.message : 'Unable to verify recording') }
    finally { if (current() && epoch === generation.current) { pendingRef.current = false; setPending(false) } }
  }
  async function remove() {
    const chosen = selection
    if (!chosen || pendingRef.current || !current() || chosen.owner !== owner || chosen.epoch !== generation.current || !canDelete || !canDo('printers.edit')) return
    const epoch = chosen.epoch; const abort = new AbortController(); controller.current = abort
    pendingRef.current = true; setPending(true); setError('')
    try {
      if (chosen.row.needs_attention) {
        if (phone) return
        await timelapses.release(chosen.row.id, chosen.etag, abort.signal)
      } else await timelapses.delete(chosen.row.id, chosen.etag, abort.signal)
      if (!current() || epoch !== generation.current) return
      retire(); await client.invalidateQueries({ queryKey: ['timelapses', owner] })
    } catch (err: any) {
      if (!current() || epoch !== generation.current || abort.signal.aborted) return
      if (err?.status === 409) {
        retire()
        setError('Some files are missing or have changed. Review the recording before releasing it.')
        await client.invalidateQueries({ queryKey: ['timelapses', owner] })
      } else if (err?.status === 412) {
        setConfirm(false); setSelection(null)
        setError('The recording changed. Refresh it and confirm deletion again. No retry was sent.')
        await client.invalidateQueries({ queryKey: ['timelapses', owner] })
      } else if (chosen.row.needs_attention) setError('Release could not be confirmed. Try again.')
      else setError((err?.message || 'Deletion could not be confirmed') + '. Retry uses the same verified lifetime; completion may already have occurred.')
    } finally { if (current() && epoch === generation.current) { pendingRef.current = false; setPending(false) } }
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
      if (current() && epoch === generation.current) setError(err instanceof Error ? err.message : 'Could not bring this recording back.')
    } finally {
      if (current() && epoch === generation.current) {
        pendingRef.current = false
        setPending(false)
        client.invalidateQueries({ queryKey: ['timelapses', owner] })
        client.invalidateQueries({ queryKey: ['timelapse-archive'] })
      }
    }
  }
  async function playbackError(player: NonNullable<typeof playing>) {
    let message = 'Could not play this recording. Check your access and try again.'
    try { await timelapses.checkMedia(player.row.id, undefined, archiveTag(player.row)) }
    catch (error) { if (error instanceof Error) message = error.message }
    if (current() && player.epoch === generation.current) {
      setError(message)
      client.invalidateQueries({ queryKey: ['timelapses', owner] })
    }
  }
  async function download(row: Timelapse) {
    if (!current() || pendingRef.current) return
    retire(); const epoch = generation.current; const abort = new AbortController(); controller.current = abort; pendingRef.current = true; setPending(true); setError('')
    try {
      if (archiveTag(row)) await timelapses.checkMedia(row.id, abort.signal, archiveTag(row))
      else await timelapses.checkMedia(row.id, abort.signal)
      if (!current() || epoch !== generation.current) return
      const anchor = document.createElement('a'); anchor.href = timelapses.downloadUrl(row.id, archiveTag(row)); anchor.download = `odin_timelapse_${row.id}.mp4`; document.body.appendChild(anchor); anchor.click(); anchor.remove()
    } catch (err) { if (current() && epoch === generation.current && !abort.signal.aborted) setError(err instanceof Error ? err.message : 'Download unavailable') }
    finally { if (current() && epoch === generation.current) { pendingRef.current = false; setPending(false) } }
  }
  if (!owner) return <div>Sign in to view timelapses.</div>
  const items = rows.data?.timelapses || [], total = rows.data?.total || 0
  const active = selection?.owner === owner && selection.epoch === generation.current ? selection : null
  const releasing = !!active?.row.needs_attention
  return <div className="p-4 md:p-6 space-y-4">
    <Link to="/cameras">Back to Cameras</Link><h1 className="text-xl flex items-center gap-2"><Film />Timelapses</h1>
    <p className="text-sm text-[var(--brand-text-muted)]" data-testid="page-purpose">Videos recorded during prints.</p>
    {total > 0 && <p className="text-sm text-[var(--brand-text-muted)]">{provenance}</p>}
    {user?.role === 'admin' && user.group_id == null && <TimelapseFactsRecheck key={owner} current={current} onComplete={() => { client.invalidateQueries({ queryKey: ['timelapses', owner] }) }} />}
    <div className="flex gap-3"><select aria-label="Printer filter" value={printer} onChange={e => { retire(); setPrinter(e.target.value); setOffset(0) }}><option value="">All printers</option>{(printerRows.data || []).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select>
      <select aria-label="Status filter" value={status} onChange={e => { retire(); setStatus(e.target.value); setOffset(0) }}><option value="">All statuses</option>{['ready', 'capturing', 'encoding', 'failed', 'deleting'].map(value => <option key={value}>{value}</option>)}</select></div>
    {rows.isLoading && <p>Loading timelapses...</p>}{rows.isError && <PageState kind="error" role="alert">Unable to load recordings. <button onClick={() => rows.refetch()}>Retry list</button></PageState>}
    {printerRows.isError && <PageState kind="error" role="alert">Unable to load printer filters. <button onClick={() => printerRows.refetch()}>Retry filters</button></PageState>}
    {error && <PageState kind="error" role="alert">{error}</PageState>}
    {!rows.isLoading && !rows.isError && !items.length && <p>No recordings match these filters.</p>}
    <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">{items.map(row => <article key={row.id} className="border rounded-lg p-4 space-y-2"><h2>{row.printer_name || `Printer ${row.printer_id}`}</h2><p>Recording {row.id}: {row.status}, {row.frame_count} frames</p>
      {row.needs_attention && <p className="text-sm [overflow-wrap:anywhere]"><strong>Needs attention.</strong> {row.attention_reason}</p>}
      {row.archived_at && <p className="text-sm font-medium">{inArchive(row) ? 'In archive only' : 'Copied to archive'} · {parseServerDate(row.archived_at).toLocaleDateString()}</p>}
      {row.created_at && <p>{parseServerDate(row.created_at).toLocaleString()}</p>}
      {durationLabel(row.duration_seconds) !== null && <p>{durationLabel(row.duration_seconds)}</p>}
      {Number.isInteger(row.print_job_id) && (row.print_job_id ?? 0) > 0 && (row.print_name ? <p className="min-w-0 whitespace-normal [overflow-wrap:anywhere]">{row.print_name}<span className="block text-sm text-[var(--brand-text-muted)]">Job #{row.print_job_id}</span></p> : <p>Job #{row.print_job_id}</p>)}
      {row.status === 'ready' && <><button onClick={() => { retire(); setError(''); setPlaying({ row, owner, epoch: generation.current }) }}>Play recording {row.id}</button><button disabled={pending} onClick={() => download(row)}>Download recording {row.id}</button></>}
      {row.status === 'ready' && inArchive(row) && (canEdit || row.original !== 'removed') && <>
        <p className="text-sm">{row.original === 'restoring' ? 'Bringing this recording back…' : row.original === 'removing' ? 'Freeing space in ODIN…' : 'Bring this recording back from the archive first.'}</p>
        {row.original === 'restoring' && row.archive_reason && <p role="status">{row.archive_reason} ODIN will try again.</p>}
        {canEdit && row.original === 'removed' && <button disabled={pending} onClick={() => restore(row)}>Bring back from archive</button>}
      </>}
      {canEdit && row.status === 'ready' && <button disabled={pending || inArchive(row)} onClick={() => { if (current()) { retire(); setEditing({ row, owner }) } }}>Edit recording {row.id}</button>}
      {canDelete && row.needs_attention && !phone && <button disabled={pending} onClick={() => prepare(row)}>Release recording {row.id}</button>}
      {canDelete && !row.needs_attention && ['ready', 'failed', 'deleting'].includes(row.status) && <button data-foundry-ui={foundry ? 'button' : undefined} data-foundry-variant={foundry ? 'danger' : undefined} disabled={pending} onClick={() => prepare(row)}>Delete recording {row.id}</button>}
    </article>)}</div>
    <div className="flex gap-4"><button disabled={!offset} onClick={() => { retire(); setOffset(Math.max(0, offset - limit)) }}>Previous</button><span>Page {Math.floor(offset / limit) + 1} of {Math.max(1, Math.ceil(total / limit))}</span><button disabled={offset + limit >= total} onClick={() => { retire(); setOffset(offset + limit) }}>Next</button></div>
    {playing?.owner === owner && playing.epoch === generation.current && <section aria-label="Recording player"><button onClick={retire}>Close player</button><video key={`${owner}:${playing.row.id}:${playing.epoch}`} controls autoPlay src={timelapses.streamUrl(playing.row.id, archiveTag(playing.row))} onError={() => playbackError(playing)} /><button onClick={() => { if (current()) { const row = playing.row; retire(); setPlaying({ row, owner, epoch: generation.current }); setError('') } }}>Retry playback</button></section>}
    <TimelapseEditor row={editing?.owner === owner ? editing.row : null} onClose={() => setEditing(null)} onComplete={() => { if (current()) client.invalidateQueries({ queryKey: ['timelapses', owner] }) }} />
    <ConfirmModal open={confirm && !!active && !(phone && releasing)} pending={pending}
      title={releasing ? 'Release recording' : 'Delete recording'}
      message={releasing ? 'Remove this recording and delete the files ODIN can verify? ODIN will leave the following items alone. This cannot be undone.' : 'Retire this verified recording and its captured files? This cannot be undone.'}
      confirmText={releasing ? 'Confirm release' : 'Confirm deletion'} onConfirm={remove} onCancel={retire}>
      {releasing && <ul className="mb-4 max-h-48 overflow-auto text-sm [overflow-wrap:anywhere]">
        {active?.row.leftovers?.map(file => <li key={file.relative_path}>{file.relative_path}{file.reason === 'missing' ? ' (missing)' : ''}</li>)}
      </ul>}
    </ConfirmModal>
    {active && !(phone && releasing) && !pending && error && <button data-foundry-ui={foundry ? 'button' : undefined} data-foundry-variant={foundry ? 'danger' : undefined} onClick={remove}>{releasing ? 'Retry release' : 'Retry deletion'}</button>}
  </div>
}
