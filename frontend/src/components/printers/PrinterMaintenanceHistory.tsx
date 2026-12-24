import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { maintenance } from '../../api'
import { useTranslation } from '../../contexts/I18nContext'
import { requestMessage } from '../../i18n/requestError'
import { useLicense } from '../../LicenseContext'
import { canAccessPage } from '../../permissions'
import { parseServerDate } from '../../utils/shared'
import { Button } from '../ui'

export default function PrinterMaintenanceHistory({ printerId }: { printerId: number }) {
  const { loading, hasFeature } = useLicense()
  const [open, setOpen] = useState(false)
  const { t } = useTranslation()
  if (loading || !hasFeature('maintenance') || !canAccessPage('maintenance')) return null

  return <details className="my-3 text-sm" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer py-2 font-medium">{t('maintenance.printer_history')}</summary>
    {open && <RecentEntries printerId={printerId} />}
    <Link className="text-[var(--brand-primary)] underline" to={`/maintenance?tab=history&printer=${printerId}`}>
      {t('maintenance.all_history')}
    </Link>
  </details>
}

function RecentEntries({ printerId }: { printerId: number }) {
  const { t, formatLocale } = useTranslation()
  const logs = useQuery({
    queryKey: ['maintenance', 'logs', printerId, 5],
    queryFn: () => maintenance.getLogs(printerId, 5),
  })
  if (logs.isPending) return <p role="status">{t('common.loading')}</p>
  if (logs.isError) return <p role="alert">{requestMessage(logs.error, t)} <Button onClick={() => logs.refetch()}>{t('common.retry')}</Button></p>
  if (!logs.data.length) return <p className="mb-2">{t('maintenance.history_empty')}</p>
  return <ul className="mb-2 divide-y divide-[var(--brand-card-border)]">
    {logs.data.map(log => <li key={log.id} className="py-2 break-words">
      <span className="font-medium">{log.task_name}</span>
      <div className="text-[var(--brand-text-secondary)]">
        {log.performed_at ? parseServerDate(log.performed_at).toLocaleDateString(formatLocale) : '—'}
        {log.performed_by && <> · {log.performed_by}</>}
      </div>
      {log.notes && <p className="whitespace-pre-wrap">{log.notes}</p>}
    </li>)}
  </ul>
}
