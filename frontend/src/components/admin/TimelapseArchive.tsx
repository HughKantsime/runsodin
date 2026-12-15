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
  const [draft, setDraft] = useState<{ enabled: boolean; days: string }>()
  const [confirmed, setConfirmed] = useState(false)
  const query = useQuery({ queryKey, queryFn: timelapseArchive.get, retry: false, refetchInterval: 60000 })
  const save = useMutation({
    mutationFn: timelapseArchive.set, retry: false,
    onSettled: () => setConfirmed(false),
    onSuccess: data => {
      client.setQueryData(queryKey, data)
      setDraft(undefined)
    },
    onError: () => client.invalidateQueries({ queryKey }),
  })
  const data = query.data
  const values = draft ?? { enabled: data?.enabled ?? false, days: String(data?.days ?? 14) }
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
              onChange={event => { save.reset(); setConfirmed(false); setDraft({ ...values, enabled: event.target.checked }) }} />
            Copy finished timelapses to the archive
          </label>
          <p>ODIN keeps the originals. Deleting a recording also removes its copy when the archive is online.</p>
          <label className="flex flex-wrap items-center gap-2">
            Copy recordings older than
            <input className="w-24 rounded border bg-transparent px-2 py-1" type="number" min={0} max={3650}
              value={values.days} disabled={save.isPending}
              onChange={event => setDraft({ ...values, days: event.target.value })} />
            days
          </label>
          {!valid && <p role="alert">Enter a whole number from 0 to 3650.</p>}
          {save.isError && <p role="alert">{save.error.message || 'Could not save the archive settings.'}</p>}
          {sameDisk && <label className="flex items-center gap-2">
            <input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />
            Save copies on the same disk anyway
          </label>}
          <Button disabled={!draft || !valid || save.isPending || query.isError || (sameDisk && !confirmed)}
            onClick={() => save.mutate({ enabled: values.enabled, days, ...(sameDisk && confirmed && { same_disk: true }) })}>
            {save.isPending ? 'Saving…' : 'Save archive settings'}
          </Button>
          {save.isSuccess && !draft && <p role="status">Archive settings saved.</p>}
          <dl className="divide-y divide-[var(--brand-card-border)]">
            {[
              ['Verified copies', data.verified.toLocaleString() + ' · ' + data.bytes.toLocaleString() + ' bytes'],
              ['Waiting to copy', data.waiting],
              ['Kept only in ODIN', data.kept],
              ['Failed', data.failed],
              ['Last run', data.last_run ? new Date(data.last_run).toLocaleString() : 'Never'],
            ].map(([title, value]) => <div key={title} className="flex flex-wrap justify-between gap-2 py-2">
              <dt>{title}</dt><dd className="tabular-nums">{value}</dd>
            </div>)}
          </dl>
          {data.reasons.map(reason => <p key={reason}>{reason}</p>)}
        </>}
        {data.delete_pending > 0 && <p>{data.delete_pending} {data.delete_pending === 1 ? 'copy' : 'copies'} waiting to be deleted</p>}
      </div>}
    </Card>
  )
}
