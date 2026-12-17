import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../ui/PageState'
import Table from '../ui/Table'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { DollarSign } from 'lucide-react'
import { chargebacks } from '../../api'

const currencies = new Set(['USD', 'EUR', 'GBP', 'CAD', 'AUD', 'JPY', 'CHF', 'NZD'])
const known = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0
function cost(amount: unknown, currency: unknown) {
  return known(amount) && typeof currency === 'string' && currencies.has(currency)
    ? `${currency} ${amount.toFixed(currency === 'JPY' ? 0 : 2)}` : null
}

export default function ChargebackReport() {
  const { t } = useTranslation()
  const [startDate, setStartDate] = useState('')
  const [endDate, setEndDate] = useState('')

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['chargebacks', startDate, endDate],
    queryFn: () => chargebacks.report(startDate || undefined, endDate || undefined),
  })

  return (
    <div>
      <div className="flex items-center gap-2 mb-4">
        <DollarSign size={18} className="text-[var(--brand-primary)]" />
        <h2 className="text-lg font-display font-semibold">{t('chargebackReport.cost_chargebacks')}</h2>
      </div>

      <div className="flex items-center gap-3 mb-4 flex-wrap">
        <div>
          <label htmlFor="cb-start" className="text-xs text-[var(--brand-text-secondary)] block mb-1">{t('chargebackReport.start_date')}</label>
          <input id="cb-start" type="date" value={startDate} onChange={e => setStartDate(e.target.value)}
            className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm" />
        </div>
        <div>
          <label htmlFor="cb-end" className="text-xs text-[var(--brand-text-secondary)] block mb-1">{t('chargebackReport.end_date')}</label>
          <input id="cb-end" type="date" value={endDate} onChange={e => setEndDate(e.target.value)}
            className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm" />
        </div>
      </div>

      <p className="text-xs text-[var(--brand-text-secondary)] mb-3">{t('chargebackReport.dates_include_both_selected_days_using_utc')}</p>

      {isLoading && <p className="text-sm text-[var(--brand-text-muted)] py-4">{t('common.loading')}</p>}

      {isError && (
        <PageState kind="error" role="alert" className="py-3 text-[var(--brand-text-primary)]">
          <p>{t('chargebackReport.unable_to_load_chargeback_data')}</p>
          <button type="button" onClick={() => void refetch()} className="mt-2 rounded-md border px-3 py-2">{t('common.retry')}</button>
        </PageState>
      )}

      {!isError && data && data.length === 0 && (
        <p className="text-sm text-[var(--brand-text-muted)] py-4">{t('chargebackReport.no_chargeback_data_for_this_period')}</p>
      )}

      {!isError && data && data.length > 0 && (
        <div className="overflow-x-auto">
          <Table className="w-full text-sm">
            <thead className="border-b border-[var(--brand-card-border)]">
              <tr>
                <th scope="col" className="text-left py-2 px-3 text-xs font-medium text-[var(--brand-text-secondary)]">{t('quota.user')}</th>
                <th scope="col" className="text-right py-2 px-3 text-xs font-medium text-[var(--brand-text-secondary)]">{t('nav.jobs')}</th>
                <th scope="col" className="text-right py-2 px-3 text-xs font-medium text-[var(--brand-text-secondary)]">{t('quota.hours')}</th>
                <th scope="col" className="text-right py-2 px-3 text-xs font-medium text-[var(--brand-text-secondary)]">{t('quota.grams')}</th>
                <th scope="col" className="text-right py-2 px-3 text-xs font-medium text-[var(--brand-text-secondary)]">{t('models.cost')}</th>
              </tr>
            </thead>
            <tbody>
              {data.map(row => (
                <tr key={row.user_id} className="border-b border-[var(--brand-card-border)]">
                  <td className="py-2 px-3 text-[var(--brand-text-primary)]">{row.username || t('chargebackReport.user_user_id', { user_id: row.user_id })}</td>
                  <td className="py-2 px-3 text-right text-[var(--brand-text-secondary)]">{known(row.job_count) && Number.isInteger(row.job_count) ? row.job_count : t('common.unknown')}</td>
                  <td className="py-2 px-3 text-right text-[var(--brand-text-secondary)]">{known(row.total_hours) ? row.total_hours.toFixed(1) : t('common.unknown')}</td>
                  <td className="py-2 px-3 text-right text-[var(--brand-text-secondary)]">{known(row.total_grams) ? `${row.total_grams.toFixed(0)}g` : t('common.unknown')}{known(row.total_grams) && Number.isInteger(row.grams_unknown) && row.grams_unknown > 0 ? t('chargebackReport.count_unknown', { count: row.grams_unknown }) : ''}</td>
                  <td className="py-2 px-3 text-right text-[var(--brand-text-primary)] font-medium">{cost(row.total_cost, row.currency) ?? t('common.unknown')}{cost(row.total_cost, row.currency) !== null && Number.isInteger(row.unknown_cost_jobs) && row.unknown_cost_jobs > 0 ? t('chargebackReport.count_unpriced', { count: row.unknown_cost_jobs }) : ''}</td>
                </tr>
              ))}
            </tbody>
          </Table>
        </div>
      )}
    </div>
  )
}
