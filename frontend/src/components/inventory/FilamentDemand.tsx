import { useTranslation } from '../../contexts/I18nContext'
import { Fragment } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { spools, type DemandRow } from '../../api/inventory'
import { materialLabel, parseServerDate } from '../../utils/shared'
import Table from '../ui/Table'

const grams = (value: number, locale?: string) => `${value.toLocaleString(locale, { maximumFractionDigits: 3 })} g`

function scheduledTime(start: string, timeZone: string, locale?: string) {
  const date = parseServerDate(start)
  const options: Intl.DateTimeFormatOptions = {
    month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
  }
  try {
    return date.toLocaleString(locale, { ...options, timeZone })
  } catch (error) {
    if (!(error instanceof RangeError)) throw error
    return date.toLocaleString(locale, options)
  }
}

function needsAttention(row: DemandRow) {
  return row.short || row.below_threshold_after || (row.days_left != null && row.days_left <= 14)
}

function DemandAdvice({ row, timeZone }: { row: DemandRow; timeZone: string }) {
  const { t, formatLocale } = useTranslation()
  const job = row.first_short_job
  const days = row.days_left
  // The server has already selected the farm's calendar date.
  const date = row.run_out_on && new Date(row.run_out_on).toLocaleDateString(formatLocale, {
    month: 'short', day: 'numeric', timeZone: 'UTC',
  })
  return <>
    {row.short ? <p>
      {t('filament.shortage', { amount: grams(row.shortfall_g, formatLocale) })}
      {job && <>{' '}{job.scheduled_start
        ? t('filament.scheduled', { name: job.name, time: scheduledTime(job.scheduled_start, timeZone, formatLocale) })
        : t('filament.affected', { name: job.name })}</>}
    </p> : row.below_threshold_after && <p>{t('filament.below', { amount: grams(row.threshold_g, formatLocale) })}</p>}
    {days === 0 && !row.short && <p>{row.after_g > 0 ? t('filament.today') : t('filament.none_left')}</p>}
    {days != null && days > 0 && date && <p>{t('filament.lasts', { count: days, date })}</p>}
    {row.buy_rolls > 0 && <p>{t('filament.buy', { count: row.buy_rolls, weight: row.roll_g === 1000 ? '1 kg' : grams(row.roll_g, formatLocale) })}</p>}
  </>
}

function DemandTable({ rows, orders, label, timeZone }: { rows: DemandRow[]; orders: boolean; label: string; timeZone: string }) {
  const { t, formatLocale } = useTranslation()
  const amounts = [
    [t('filament.stock'), 'stock_g'], [t('filament.queued'), 'queued_g'], ...(orders ? [[t('filament.owed'), 'owed_g']] : []),
    [t('filament.left'), 'after_g'],
  ] as [string, 'stock_g' | 'queued_g' | 'owed_g' | 'after_g'][]
  return <Table aria-label={label} className="block w-full text-left text-sm md:table">
    <thead className="sr-only md:not-sr-only md:table-header-group"><tr>
      {[t('filament.material'), ...amounts.map(([label]) => label)].map(label =>
        <th className="p-2" key={label} scope="col">{label}</th>)}
    </tr></thead>
    <tbody className="block md:table-row-group">{rows.map(row =>
      <Fragment key={JSON.stringify([row.material, row.color])}>
        <tr className="grid grid-cols-2 gap-2 border-t p-2 md:table-row">
          <th scope="row" className="col-span-2 [overflow-wrap:anywhere] md:p-2">{materialLabel(row.material)} · {row.color_name || row.color}</th>
          {amounts.map(([label, key]) => <td key={key} className="min-w-0 [overflow-wrap:anywhere] md:p-2">
            <span aria-hidden="true" className="block text-[var(--brand-text-muted)] md:hidden">{label}</span>
            {grams(row[key], formatLocale)}
          </td>)}
        </tr>
        {needsAttention(row) && <tr className="block md:table-row"><td className="block [overflow-wrap:anywhere] p-2 md:table-cell" colSpan={1 + amounts.length}>
          <DemandAdvice row={row} timeZone={timeZone} />
        </td></tr>}
      </Fragment>)}</tbody>
  </Table>
}

export default function FilamentDemand({ orgId, audience }: { orgId?: number | null; audience: string | null }) {
  const { t } = useTranslation()
  const query = useQuery({ queryKey: ['spools', 'demand', orgId, audience], queryFn: () => spools.demand(orgId) })
  const plan = query.data
  const enough = plan?.rows.filter(row => !needsAttention(row)) || []
  const low = plan?.rows.filter(needsAttention) || []
  return <section className="min-w-0 space-y-4 p-4 md:p-6" aria-label={t('filament.title')}>
    <Link className="underline" to="/spools">{t('filament.back')}</Link>
    <h1 className="text-xl font-semibold">{t('spools.demand')}</h1>
    {query.isPending && <p>{t('filament.pending')}</p>}
    {query.isError && <p role="alert">{t('filament.error')} <button className="underline" onClick={() => query.refetch()}>{t('common.retry')}</button></p>}
    {plan && <>
      {!plan.rows.some(row => row.queued_jobs) && !plan.unknown.some(item => item.kind === 'job') && <p>{t('filament.nothing')}</p>}
      {low.length > 0 && <DemandTable label={t('filament.low')} rows={low} orders={plan.includes_orders} timeZone={plan.farm_timezone} />}
      {enough.length > 0 && <details><summary>{t('filament.enough', { count: enough.length })}</summary><DemandTable label={t('filament.sufficient')} rows={enough} orders={plan.includes_orders} timeZone={plan.farm_timezone} /></details>}
      {plan.rows.length > 0 && !plan.rows.some(row => row.daily_use_g != null) && <p>{t('filament.dates')}</p>}
      {plan.unknown.length > 0 && <div><h2 className="font-semibold">{t('filament.unknown_demand')}</h2>
        <ul>{plan.unknown.map(item => <li key={JSON.stringify([item.kind, item.id, item.name])} className="[overflow-wrap:anywhere]">{item.name} — {item.reason}</li>)}</ul></div>}
      {plan.notes.map(note => <p className="text-sm text-[var(--brand-text-muted)]" key={note}>{note}</p>)}
    </>}
  </section>
}
