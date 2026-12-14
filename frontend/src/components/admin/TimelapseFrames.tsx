import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Film } from 'lucide-react'
import { timelapseFrames } from '../../api/system'
import { getCurrentUser } from '../../permissions'
import { Button, Card } from '../ui'

const groups = [
  ['ready', 'Video ready'],
  ['capturing', 'Recording or making a video'],
  ['failed', 'Recording failed'],
  ['attention', 'Needs attention'],
] as const

export default function TimelapseFrames() {
  const user = getCurrentUser()
  if (user?.role !== 'admin' || user.group_id != null) return null
  return <FrameSettings />
}

function FrameSettings() {
  const client = useQueryClient()
  const queryKey = ['timelapse-frames']
  const policy = useQuery({ queryKey, queryFn: timelapseFrames.get, retry: false })
  const save = useMutation({
    mutationFn: timelapseFrames.set, retry: false,
    onSuccess: data => { client.setQueryData(queryKey, data) },
    onError: () => client.invalidateQueries({ queryKey }),
  })
  const scan = useMutation({ mutationFn: timelapseFrames.storage, retry: false })
  const report = scan.data
  return (
    <Card padding="lg" className="mb-4 md:mb-6">
      <h2 className="flex items-center gap-2 font-display text-lg font-semibold mb-4">
        <Film size={18} aria-hidden="true" className="text-[var(--brand-primary)]" />Timelapse storage
      </h2>
      <label className="flex items-start gap-2 font-medium">
        <input type="checkbox" className="mt-1" aria-describedby="frame-help"
          checked={policy.data?.remove_frames ?? false}
          disabled={!policy.data || policy.isFetching || save.isPending || policy.isError}
          onChange={event => save.mutate(event.target.checked)} />
        Remove frames after the video is made
      </label>
      <p id="frame-help" className="text-sm text-[var(--brand-text-secondary)] mt-1 mb-4">
        For videos made from now on, you keep the video but can no longer rebuild it from frames.
      </p>
      {policy.isError && <p role="alert">Could not load the setting. <Button variant="secondary" size="sm" onClick={() => policy.refetch()}>Try again</Button></p>}
      {save.isPending && <p role="status">Saving…</p>}
      {save.isError && <p role="alert">Could not confirm the change.</p>}
      {save.isSuccess && <p role="status">Setting saved.</p>}
      <Button variant="secondary" disabled={scan.isPending} onClick={() => scan.mutate()}>
        {scan.isPending ? 'Checking storage…' : 'Check frame storage'}
      </Button>
      {scan.isError && <p role="alert">Could not check frame storage. Try again shortly.</p>}
      {report && <div role="status" className="mt-4 text-sm">
        {report.partial && <p>Scan limit reached. Each total shows at least the amount found so far.</p>}
        <dl className="divide-y divide-[var(--brand-card-border)]">
          {groups.map(([key, title]) => (
            <div key={key} className="flex flex-wrap justify-between gap-2 py-2">
              <dt>{title}</dt>
              <dd className="tabular-nums">{report.partial && 'At least '}{report[key].count.toLocaleString()} frames
                {' · '}{report[key].bytes.toLocaleString()} bytes</dd>
            </div>
          ))}
        </dl>
        {report.issues.map(issue => <p key={issue.id}>Recording {issue.id} — {issue.reason}</p>)}
      </div>}
    </Card>
  )
}
