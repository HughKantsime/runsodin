import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FolderArchive } from 'lucide-react'
import type { ApiError } from '../../api/client'
import { timelapseArchive } from '../../api/system'
import { getCurrentUser } from '../../permissions'
import { Button, Card } from '../ui'

const queryKey = ['timelapse-archive']
const folders = { not_set: 'Not set', offline: 'Offline', ready: 'Ready' }

export default function TimelapseArchive() {
  const user = getCurrentUser()
  if (user?.role !== 'admin' || user.group_id != null) return null
  return <ArchiveSettings />
}

function ArchiveSettings() {
  const client = useQueryClient()
  const [draft, setDraft] = useState<{ enabled: boolean; days: string; remove: boolean }>()
  const [accepted, setAccepted] = useState('')
  const unlisted = useMutation({ mutationFn: timelapseArchive.unlisted, retry: false })
  const [confirmed, setConfirmed] = useState(false)
  const query = useQuery({ queryKey, queryFn: timelapseArchive.get, retry: false, refetchInterval: 60000 })
  const save = useMutation({
    mutationFn: timelapseArchive.set, retry: false,
    onSettled: () => setConfirmed(false),
    onSuccess: data => {
      client.setQueryData(queryKey, data)
      setDraft(undefined)
      setAccepted('')
    },
    onError: () => client.invalidateQueries({ queryKey }),
  })
  const data = query.data
  const values = draft ?? { enabled: data?.enabled ?? false, days: String(data?.days ?? 14), remove: !!data?.remove_original }
  const canRemove = typeof data?.eligible === 'number' && typeof data?.eligible_bytes === 'number'
  const removing = canRemove && values.enabled && values.remove
  const confirmation = removing && !data?.remove_original ? `${data?.eligible}:${data?.eligible_bytes}` : ''
  const error = save.error as ApiError | null
  const detail = error?.detail
  const sameDisk = values.enabled && error?.status === 409 && detail !== null && typeof detail === 'object'
    && 'code' in detail && detail.code === 'same_disk'
  const days = Number(values.days)
  const valid = values.days !== '' && Number.isInteger(days) && days >= 0 && days <= 3650
  return (
    <Card padding="lg" className="mb-4 md:mb-6">
      <h2 className="flex items-center gap-2 font-display text-lg font-semibold mb-4">
        <FolderArchive size={18} aria-hidden="true" className="text-[var(--brand-primary)]" />Timelapse archive
      </h2>
      {query.isLoading && <p role="status">Checking the archive…</p>}
      {query.isError && <p role="alert">Could not check the archive. <Button variant="secondary" size="sm" onClick={() => query.refetch()}>Try again</Button></p>}
      {data && <div className="space-y-3 text-sm">
        <p>Archive folder · <strong>{folders[data.folder]}</strong></p>
        {data.folder === 'not_set' ? (
          <p className="[overflow-wrap:anywhere]">Mount a separate folder and set ODIN_TIMELAPSE_ARCHIVE_DIR to its path to turn on archiving.</p>
        ) : <>
          {data.message && <p role="alert">{data.message}</p>}
          <label className="flex items-center gap-2 font-medium">
            <input type="checkbox" checked={values.enabled} disabled={save.isPending || (!values.enabled && data.folder === 'offline')}
              onChange={event => { save.reset(); setAccepted(''); setConfirmed(false); setDraft({ ...values, enabled: event.target.checked }) }} />
            Copy finished timelapses to the archive
          </label>
          <p>Deleting a recording also removes its copy when the archive is online.</p>
          <label className="flex flex-wrap items-center gap-2">
            Copy recordings older than
            <input className="w-24 rounded border bg-transparent px-2 py-1" type="number" min={0} max={3650}
              value={values.days} disabled={save.isPending}
              onChange={event => setDraft({ ...values, days: event.target.value })} />
            days
          </label>
          {canRemove && <>
            <label className="flex items-center gap-2 font-medium">
              <input type="checkbox" role="switch" checked={removing} disabled={!values.enabled || save.isPending}
                onChange={event => { setAccepted(''); setDraft({ ...values, remove: event.target.checked }) }} />
              Remove the original after copying
            </label>
            <p>Frees space in ODIN. The recording then exists only in your archive folder. If that folder is lost or offline, the recording cannot be played.</p>
            <p>ODIN waits at least 24 hours and verifies the copy again. Turning this off leaves archived recordings where they are.</p>
            {confirmation && <label className="flex items-start gap-2">
              <input type="checkbox" checked={accepted === confirmation}
                onChange={event => setAccepted(event.target.checked ? confirmation : '')} />
              Remove the originals for the {data.eligible} {data.eligible === 1 ? 'recording' : 'recordings'} ({data.eligible_bytes.toLocaleString()} bytes) eligible now. The archive becomes the only copy. ODIN’s backups contain no videos. ODIN will remove future originals 24 hours after copying them.
            </label>}
          </>}
          {!valid && <p role="alert">Enter a whole number from 0 to 3650.</p>}
          {save.isError && <p role="alert">{save.error.message || 'Could not save the archive settings.'}</p>}
          {sameDisk && <label className="flex items-center gap-2">
            <input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />
            Save copies on the same disk anyway
          </label>}
          <Button disabled={(!draft && !data.removal_paused) || !valid || save.isPending || query.isError || (sameDisk && !confirmed) || (!!confirmation && accepted !== confirmation)}
            onClick={() => save.mutate({ enabled: values.enabled, days, ...((removing || data.remove_original) && { remove_original: canRemove ? removing : data.remove_original }), ...(sameDisk && confirmed && { same_disk: true }) })}>
            {save.isPending ? 'Saving…' : 'Save archive settings'}
          </Button>
          {save.isSuccess && !draft && <p role="status">Archive settings saved.</p>}
          <dl className="divide-y divide-[var(--brand-card-border)]">
            {[
              ['Verified copies', data.verified.toLocaleString() + ' · ' + data.bytes.toLocaleString() + ' bytes'],
              ['Originals removed', `${data.removed ?? 0} · ${(data.freed_bytes ?? 0).toLocaleString()} bytes freed`],
              ['Waiting to copy', data.waiting],
              ['Kept only in ODIN', data.kept],
              ['Checking recordings after a database restore', data.checking ?? 0],
              ['Failed', data.failed],
              ['Last run', data.last_run ? new Date(data.last_run).toLocaleString() : 'Never'],
            ].map(([title, value]) => <div key={title} className="flex flex-wrap justify-between gap-2 py-2">
              <dt>{title}</dt><dd className="tabular-nums">{value}</dd>
            </div>)}
          </dl>
          {data.archive_only > 0 && <p>{data.archive_only} {data.archive_only === 1 ? 'recording exists' : 'recordings exist'} only in the archive. Bring them back before changing or disconnecting the folder.</p>}
          <Button size="sm" variant="secondary" disabled={data.folder !== 'ready' || unlisted.isPending}
            onClick={() => unlisted.mutate()}>Check for files without a recording</Button>
          {unlisted.isError && <p role="alert">Could not check the archive folder. Try again.</p>}
          {unlisted.data && <>
            <p>{unlisted.data.count} {unlisted.data.count === 1 ? 'file' : 'files'} without a recording. ODIN leaves these files alone.</p>
            <ul className="[overflow-wrap:anywhere]">{unlisted.data.files.map(name => <li key={name}>{name}</li>)}</ul>
          </>}
          {data.reasons.map(reason => <p key={reason}>{reason}</p>)}
          {data.removal_paused && <p>ODIN has paused removal because this disk could not free the space. Save the settings again to retry.</p>}
        </>}
        {data.delete_pending > 0 && <p>{data.delete_pending} {data.delete_pending === 1 ? 'copy' : 'copies'} waiting to be deleted</p>}
      </div>}
    </Card>
  )
}
