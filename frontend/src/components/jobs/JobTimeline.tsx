import { timelineEventLabel } from './jobUtils'
import { useTranslation } from '../../contexts/I18nContext'
import { useQuery } from '@tanstack/react-query'
import { jobCompletion } from '../../api/jobCompletion'
import { formatDate } from '../../utils/shared'
export default function JobTimeline({jobId}:{jobId:number}) {
  const { t } = useTranslation()
  const {data,isLoading,error}=useQuery({queryKey:['job-timeline',jobId],queryFn:()=>jobCompletion.timeline(jobId)})
  return <section aria-label={t('jobRun.job_timeline')} className="space-y-2">
    <h3 className="font-medium">{t('jobRun.job_timeline')}</h3>
    {isLoading&&<p role="status">{t('spools.loading_history')}</p>}
    {error&&<p role="alert">{t('jobRun.could_not_load_job_history')}</p>}
    {data?.events.length===0&&<p>{t('jobRun.no_recorded_history')}</p>}
    <ol className="space-y-2">{data?.events.map(event=><li key={event.id} className="text-sm break-words">
      <time dateTime={event.occurred_at}>{formatDate(event.occurred_at)}</time> · {event.kind === 'nozzle_unverified' ? (event.detail.geometry_unverified ? t('jobRun.reach') : t('jobRun.compatibility')) : event.kind === 'ams_mapping_changed' ? t('jobRun.mapping_changed') : timelineEventLabel(event.kind, t)}{event.code?` · ${event.code}`:''}
      {typeof event.detail.message === 'string' && <p>{event.detail.message}</p>}
      {event.kind === 'ams_mapping_changed' && <span> · {Array.isArray(event.detail.ams_mapping) ? event.detail.ams_mapping.map((slot, index) => t('jobRun.filament_slot', { value: index + 1, other: Number(slot) + 1 })).join(', ') : t('jobRun.mapping_cleared')}</span>}
    </li>)}</ol>
  </section>
}
