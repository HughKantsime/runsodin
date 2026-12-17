import { useTranslation } from '../../contexts/I18nContext'
import { byteCount } from '../archives/timelapseLabels'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Film } from 'lucide-react'
import { timelapseFrames } from '../../api/system'
import { getCurrentUser } from '../../permissions'
import { Button, Card } from '../ui'

export default function TimelapseFrames() {
  const user = getCurrentUser()
  if (user?.role !== 'admin' || user.group_id != null) return null
  return <FrameSettings />
}

function FrameSettings() {
  const { t, formatLocale } = useTranslation()
  const groups = [
    ['ready', t('tl.video_ready')],
    ['capturing', t('tl.making')],
    ['failed', t('tl.recording_failed')],
    ['attention', t('display.attention')],
  ] as const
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
        <Film size={18} aria-hidden="true" className="text-[var(--brand-primary)]" />{t('tl.storage')}
      </h2>
      <label className="flex items-start gap-2 font-medium">
        <input type="checkbox" className="mt-1" aria-describedby="frame-help"
          checked={policy.data?.remove_frames ?? false}
          disabled={!policy.data || policy.isFetching || save.isPending || policy.isError}
          onChange={event => save.mutate(event.target.checked)} />
        {t('tl.remove_frames')}
      </label>
      <p id="frame-help" className="text-sm text-[var(--brand-text-secondary)] mt-1 mb-4">
        {t('tl.frames_warning')}
      </p>
      {policy.isError && <p role="alert">{t('tl.load_error')} <Button variant="secondary" size="sm" onClick={() => policy.refetch()}>{t('common.try_again')}</Button></p>}
      {save.isPending && <p role="status">{t('common.saving')}</p>}
      {save.isError && <p role="alert">{t('tl.change_error')}</p>}
      {save.isSuccess && <p role="status">{t('tl.setting_saved')}</p>}
      <Button variant="secondary" disabled={scan.isPending} onClick={() => scan.mutate()}>
        {scan.isPending ? t('tl.scanning') : t('tl.scan')}
      </Button>
      {scan.isError && <p role="alert">{t('tl.scan_error')}</p>}
      {report && <div role="status" className="mt-4 text-sm">
        {report.partial && <p>{t('tl.partial')}</p>}
        <dl className="divide-y divide-[var(--brand-card-border)]">
          {groups.map(([key, title]) => {
            const { count, bytes } = report[key]
            const frames = t('tl.frames', { count, number: count.toLocaleString(formatLocale) })
            const size = byteCount(bytes, t)
            return (
              <div key={key} className="flex flex-wrap justify-between gap-2 py-2">
                <dt>{title}</dt>
                <dd className="tabular-nums">{report.partial ? t('tl.at_least', { frames, size }) : <>{frames} · {size}</>}</dd>
              </div>
            )
          })}
        </dl>
        {report.issues.map(issue => <p key={issue.id}>{t('tl.issue', { id: issue.id, reason: issue.reason })}</p>)}
      </div>}
    </Card>
  )
}
