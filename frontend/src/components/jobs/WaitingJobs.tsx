import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { jobs } from '../../api'
import { useTranslation } from '../../contexts/I18nContext'
import { useOrg } from '../../contexts/OrgContext'
import { statusesFor } from './jobUtils'

export default function WaitingJobs() {
  const { t } = useTranslation()
  const { orgId } = useOrg()
  const { data } = useQuery({
    queryKey: ['jobs', 'waiting-counts', orgId],
    refetchInterval: 30000,
    queryFn: async () => {
      // Pending already includes held jobs. Scheduled holds belong to a separate list.
      async function count(status: string, held: boolean) {
        let total = 0
        await jobs.list(statusesFor(status), orgId, { held, limit: 1, order: 'queue' },
          value => { total = value ?? 0 })
        return total
      }
      return Promise.all([count('pending', false), count('pending', true), count('scheduled', true)])
    },
  })
  if (!data || !data.some(Boolean)) return null
  return <p className="px-4 py-2 text-sm flex flex-wrap gap-3">
    {t('planner.waiting')}
    {data[0] > 0 && <Link className="underline" to="/jobs?status=pending">{t('jobs.pending')} ({data[0]})</Link>}
    {data[1] > 0 && <Link className="underline" to="/jobs?status=pending&held=1">{t('planner.of_which_held', { count: data[1] })}</Link>}
    {data[2] > 0 && <Link className="underline" to="/jobs?status=scheduled&held=1">{t('planner.scheduled_held', { count: data[2] })}</Link>}
  </p>
}
