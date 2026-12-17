import { jobStatusLabel } from '../jobs/jobUtils'
import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { jobs } from '../../api'
import ManualRun from '../jobs/ManualRun'
import { Button } from '../ui'

export default function OrderJobs({ orderId, onUpdated }: { orderId: number; onUpdated?: () => void }) {
  const { t } = useTranslation()
  const [offset, setOffset] = useState(0)
  const size = 25
  const { data, error } = useQuery({
    queryKey: ['jobs', 'order', orderId, offset],
    queryFn: async () => {
      let total: number | null = null
      const rows = await jobs.list(null, null, { orderId, offset, limit: size }, n => { total = n })
      return { rows, more: total === null ? rows.length === size : offset + size < total }
    },
  })
  if (error) return <p role="alert">{error.message}</p>
  if (!data || (!data.rows.length && !offset)) return null
  return <section aria-label={t('order.linked_jobs')}>
    <h3 className="font-medium">{t('order.linked_jobs')}</h3>
    <ul>{data.rows.map(job => <li key={job.id} className="flex flex-wrap items-center gap-2 py-1">
      <Link className="underline break-words" to={`/jobs?job=${job.id}`}>{job.display_name || job.item_name}</Link>
      <span className="capitalize">{jobStatusLabel(job.status, t)}</span>
      <ManualRun job={job} onUpdated={onUpdated} />
    </li>)}</ul>
    {offset > 0 && <Button size="sm" onClick={() => setOffset(offset - size)}>{t('order.previous_jobs')}</Button>}
    {data.more && <Button size="sm" onClick={() => setOffset(offset + size)}>{t('order.more_jobs')}</Button>}
  </section>
}
