import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import PiecePacking from '../../components/jobs/PiecePacking'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'
import { serialSequences } from '../../api/serialSequences'
import { useLicense } from '../../LicenseContext'
import { canDo, getCurrentUser } from '../../permissions'

export default function SerialLookup() {
  const { t } = useTranslation()
  const { serial = '' } = useParams()
  const user = getCurrentUser()
  const allowed = useLicense().hasFeature('traceability') && canDo('jobs.traceability')
  const [org, setOrg] = useState<number>()
  const [owner, setOwner] = useState('')
  const client = useQueryClient()
  const queryKey = ['serial-record', user?.id, user?.group_id, user?.role, serial, org]
  const query = useQuery({ queryKey,
    queryFn: () => serialSequences.lookup(serial, org), enabled: allowed, retry: false })
  if (!allowed) return <p role="alert">{t('planner.you_need_traceability_access_to')}</p>
  const record = query.isError ? undefined : query.data
  const status = (query.error as { status?: number } | null)?.status
  return <section className="p-4 max-w-2xl min-w-0 [overflow-wrap:anywhere] space-y-3">
    <h1 className="text-2xl font-bold break-all">{status === 404 ? t('planner.serial_not_found') : serial}</h1>
    {query.isLoading && <p role="status">{t('planner.loading_piece_record')}</p>}
    {query.error && status !== 404 && <p role="alert">{query.error.message}</p>}
    {status === 409 && user?.role === 'admin' && !user.group_id && <form onSubmit={e => { e.preventDefault(); setOrg(Number(owner)) }}>
      <label>{t('planner.organization_id')} <input type="number" min="0" required value={owner} onChange={e => setOwner(e.target.value)} /></label>
      <button type="submit">{t('planner.find_piece')}</button>
    </form>}
    {record && <dl className="space-y-2">
      <div><dt>{t('planner.print_noun')}</dt><dd><Link className="underline" to={'/jobs?job=' + record.job_id}>{record.job_name || t('jobs.id', { id: record.job_id })}</Link></dd></div>
      <div><dt>{t('planner.attempt')}</dt><dd>{record.attempt}</dd></div>
      <div><dt>{t('labels.piece')}</dt><dd>{t('planner.piece_index', { piece_index: record.piece_index, piece_count: record.piece_count })}</dd></div>
      {record.product_id && <div><dt>{t('labels.product')}</dt><dd><Link className="underline" to={'/products?product=' + record.product_id}>{record.product_name || record.product_id}</Link></dd></div>}
      {record.model_id && <div><dt>{t('printers.model')}</dt><dd><Link className="underline" to={'/models?model=' + record.model_id}>{record.model_name || record.model_id}</Link></dd></div>}
      {record.order_id && <div><dt>{t('labels.order')}</dt><dd><Link className="underline" to={'/orders?order=' + record.order_id}>{record.order_number || record.order_id}</Link></dd></div>}
    </dl>}
    {record && <PiecePacking key={JSON.stringify(queryKey)} record={record} org={org} canPack={canDo('orders.ship')}
      onChange={piece => client.setQueryData(queryKey, piece)} />}
  </section>
}
