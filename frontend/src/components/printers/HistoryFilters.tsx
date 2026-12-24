import type { ReactNode } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Calendar, Download } from 'lucide-react'
import toast from 'react-hot-toast'
import { maintenance } from '../../api'
import { useTranslation } from '../../contexts/I18nContext'
import { useLicense } from '../../LicenseContext'
import { getCurrentUser } from '../../permissions'
import { Button } from '../ui'

export const HISTORY_LIMIT = 200
type Filters = { printerId: string; dateFrom: string; dateTo: string }

export default function HistoryFilters({ printers, filters, onChange, count, limited, children }: {
  printers: { printer_id: number; printer_name: string }[]
  filters: Filters
  onChange: (filters: Filters) => void
  count: number
  limited: boolean
  children: ReactNode
}) {
  const { t } = useTranslation()
  const { printerId, dateFrom, dateTo } = filters
  const mayExport = useLicense().hasFeature('csv_export') && getCurrentUser()?.role !== 'viewer'
  const invalid = Boolean(dateFrom && dateTo && dateFrom > dateTo)
  const download = useMutation({
    mutationFn: () => maintenance.exportLogs(printerId, dateFrom, dateTo),
    onError: () => toast.error(t('stock.export_failed')),
  })
  const field = 'min-w-0 max-w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1.5 text-[var(--brand-text-primary)] text-sm'

  return <div className="space-y-4">
    <div className="flex flex-wrap justify-between items-center gap-3">
      <div className="flex flex-wrap min-w-0 items-center gap-2">
        <select aria-label={t('service.filter_history_by_printer')} value={printerId}
          onChange={e => onChange({ ...filters, printerId: e.target.value })} className={field}>
          <option value="">{t('archive.all_printers')}</option>
          {printerId && !printers.some(p => String(p.printer_id) === printerId) &&
            <option value={printerId}>{t('planner.printer_number', { printer_id: printerId })}</option>}
          {printers.map(p => <option key={p.printer_id} value={p.printer_id}>{p.printer_name}</option>)}
        </select>
        <div className="flex flex-wrap items-center gap-1.5">
          <Calendar size={14} className="text-[var(--brand-text-muted)]" />
          <input aria-label={t('chargebackReport.start_date')} type="date" className={field} value={dateFrom}
            onChange={e => onChange({ ...filters, dateFrom: e.target.value })} />
          <span className="text-[var(--brand-text-muted)] text-xs">{t('service.to')}</span>
          <input aria-label={t('chargebackReport.end_date')} type="date" className={field} value={dateTo}
            onChange={e => onChange({ ...filters, dateTo: e.target.value })} />
        </div>
        {mayExport && <Button type="button" variant="secondary" icon={Download} loading={download.isPending}
          disabled={invalid} onClick={() => download.mutate()}>{t('auditLogs.export_csv')}</Button>}
      </div>
      <span className="text-sm text-[var(--brand-text-secondary)]">{t('service.count_records', { count })}</span>
    </div>
    {invalid && <p role="alert">{t('archive.invalid_date_range')}</p>}
    {children}
    {limited && <p className="text-sm text-[var(--brand-text-secondary)]">
      {t('maintenance.newest_entries', { count: HISTORY_LIMIT })}{mayExport && ' ' + t('maintenance.export_full')}
    </p>}
  </div>
}
