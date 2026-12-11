import { Fragment } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { spools, type DemandRow } from '../../api/inventory'
import { materialLabel, parseServerDate } from '../../utils/shared'
import Table from '../ui/Table'

const grams = (value: number) => `${value.toLocaleString(undefined, { maximumFractionDigits: 3 })} g`

function scheduledTime(start: string, timeZone: string) {
  const date = parseServerDate(start)
  const options: Intl.DateTimeFormatOptions = {
    month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
  }
  try {
    return date.toLocaleString(undefined, { ...options, timeZone })
  } catch (error) {
    if (!(error instanceof RangeError)) throw error
    return date.toLocaleString(undefined, options)
  }
}

function shortage(row: DemandRow, timeZone: string) {
  const job = row.first_short_job
  let message = `Short by ${grams(row.shortfall_g)}.`
  if (job) {
    message += ` First job affected: ${job.name}`
    if (job.scheduled_start) {
      message += `, scheduled ${scheduledTime(job.scheduled_start, timeZone)}`
    }
    message += '.'
  }
  return message
}

function needsAttention(row: DemandRow) {
  return row.short || row.below_threshold_after || (row.days_left != null && row.days_left <= 14)
}

function DemandAdvice({ row, timeZone }: { row: DemandRow; timeZone: string }) {
  const days = row.days_left
  // The server has already selected the farm's calendar date.
  const date = row.run_out_on && new Date(row.run_out_on).toLocaleDateString(undefined, {
    month: 'short', day: 'numeric', timeZone: 'UTC',
  })
  return <>
    {row.short ? <p>{shortage(row, timeZone)}</p> : row.below_threshold_after && <p>Below the reorder threshold of {grams(row.threshold_g)}.</p>}
    {days === 0 && !row.short && <p>{row.after_g > 0 ? 'Runs out today at the recent rate.' : 'Nothing is left after the queued work.'}</p>}
    {days != null && days > 0 && date && <p>Lasts about {days} {days === 1 ? 'day' : 'days'} at the recent rate (runs out around {date}).</p>}
    {row.buy_rolls > 0 && <p>Buy {row.buy_rolls} x {row.roll_g === 1000 ? '1 kg' : grams(row.roll_g)} {row.buy_rolls === 1 ? 'roll' : 'rolls'} to stay above the reorder level.</p>}
  </>
}

function DemandTable({ rows, orders, label, timeZone }: { rows: DemandRow[]; orders: boolean; label: string; timeZone: string }) {
  const amounts = [
    ['Stock', 'stock_g'], ['Queued', 'queued_g'], ...(orders ? [['Owed for orders', 'owed_g']] : []),
    ['Left after', 'after_g'],
  ] as [string, 'stock_g' | 'queued_g' | 'owed_g' | 'after_g'][]
  return <Table aria-label={label} className="block w-full text-left text-sm md:table">
    <thead className="sr-only md:not-sr-only md:table-header-group"><tr>
      {['Material and color', ...amounts.map(([label]) => label)].map(label =>
        <th className="p-2" key={label} scope="col">{label}</th>)}
    </tr></thead>
    <tbody className="block md:table-row-group">{rows.map(row =>
      <Fragment key={JSON.stringify([row.material, row.color])}>
        <tr className="grid grid-cols-2 gap-2 border-t p-2 md:table-row">
          <th scope="row" className="col-span-2 [overflow-wrap:anywhere] md:p-2">{materialLabel(row.material)} · {row.color_name || row.color}</th>
          {amounts.map(([label, key]) => <td key={key} className="min-w-0 [overflow-wrap:anywhere] md:p-2">
            <span aria-hidden="true" className="block text-[var(--brand-text-muted)] md:hidden">{label}</span>
            {grams(row[key])}
          </td>)}
        </tr>
        {needsAttention(row) && <tr className="block md:table-row"><td className="block [overflow-wrap:anywhere] p-2 md:table-cell" colSpan={1 + amounts.length}>
          <DemandAdvice row={row} timeZone={timeZone} />
        </td></tr>}
      </Fragment>)}</tbody>
  </Table>
}

export default function FilamentDemand({ orgId, audience }: { orgId?: number | null; audience: string | null }) {
  const query = useQuery({ queryKey: ['spools', 'demand', orgId, audience], queryFn: () => spools.demand(orgId) })
  const plan = query.data
  const enough = plan?.rows.filter(row => !needsAttention(row)) || []
  const low = plan?.rows.filter(needsAttention) || []
  return <section className="min-w-0 space-y-4 p-4 md:p-6" aria-label="Filament demand">
    <Link className="underline" to="/spools">Back to spools</Link>
    <h1 className="text-xl font-semibold">Demand</h1>
    {query.isPending && <p>Loading filament demand…</p>}
    {query.isError && <p role="alert">Could not load filament demand. <button className="underline" onClick={() => query.refetch()}>Retry</button></p>}
    {plan && <>
      {!plan.rows.some(row => row.queued_jobs) && !plan.unknown.some(item => item.kind === 'job') && <p>Nothing queued</p>}
      {low.length > 0 && <DemandTable label="Stock needing attention" rows={low} orders={plan.includes_orders} timeZone={plan.farm_timezone} />}
      {enough.length > 0 && <details><summary>Enough ({enough.length})</summary><DemandTable label="Enough stock" rows={enough} orders={plan.includes_orders} timeZone={plan.farm_timezone} /></details>}
      {plan.rows.length > 0 && !plan.rows.some(row => row.daily_use_g != null) && <p>Run-out dates appear after a week of recorded filament use.</p>}
      {plan.unknown.length > 0 && <div><h2 className="font-semibold">Unknown demand</h2>
        <ul>{plan.unknown.map(item => <li key={JSON.stringify([item.kind, item.id, item.name])} className="[overflow-wrap:anywhere]">{item.name} — {item.reason}</li>)}</ul></div>}
      {plan.notes.map(note => <p className="text-sm text-[var(--brand-text-muted)]" key={note}>{note}</p>)}
    </>}
  </section>
}
