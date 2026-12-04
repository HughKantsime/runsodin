import { Fragment } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { spools, type DemandRow } from '../../api/inventory'
import { materialLabel, parseServerDate } from '../../utils/shared'
import Table from '../ui/Table'

const grams = (value: number) => `${value.toLocaleString(undefined, { maximumFractionDigits: 3 })} g`

function shortage(row: DemandRow) {
  const job = row.first_short_job
  let message = `Short by ${grams(row.shortfall_g)}.`
  if (job) {
    message += ` First job affected: ${job.name}`
    if (job.scheduled_start) {
      message += `, scheduled ${parseServerDate(job.scheduled_start).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}`
    }
    message += '.'
  }
  return message
}

function DemandTable({ rows, orders, label }: { rows: DemandRow[]; orders: boolean; label: string }) {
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
        {(row.short || row.below_threshold_after) && <tr className="block md:table-row"><td className="block [overflow-wrap:anywhere] p-2 md:table-cell" colSpan={1 + amounts.length}>
          {row.short ? shortage(row) : `Below the reorder threshold of ${grams(row.threshold_g)}.`}
        </td></tr>}
      </Fragment>)}</tbody>
  </Table>
}

export default function FilamentDemand({ orgId, audience }: { orgId?: number | null; audience: string | null }) {
  const query = useQuery({ queryKey: ['spools', 'demand', orgId, audience], queryFn: () => spools.demand(orgId) })
  const plan = query.data
  const enough = plan?.rows.filter(row => !row.short && !row.below_threshold_after) || []
  const low = plan?.rows.filter(row => row.short || row.below_threshold_after) || []
  return <section className="min-w-0 space-y-4 p-4 md:p-6" aria-label="Filament demand">
    <Link className="underline" to="/spools">Back to spools</Link>
    <h1 className="text-xl font-semibold">Demand</h1>
    {query.isPending && <p>Loading filament demand…</p>}
    {query.isError && <p role="alert">Could not load filament demand. <button className="underline" onClick={() => query.refetch()}>Retry</button></p>}
    {plan && <>
      {!plan.rows.some(row => row.queued_jobs) && !plan.unknown.some(item => item.kind === 'job') && <p>Nothing queued</p>}
      {low.length > 0 && <DemandTable label="Stock needing attention" rows={low} orders={plan.includes_orders} />}
      {enough.length > 0 && <details><summary>Enough ({enough.length})</summary><DemandTable label="Enough stock" rows={enough} orders={plan.includes_orders} /></details>}
      {plan.unknown.length > 0 && <div><h2 className="font-semibold">Unknown demand</h2>
        <ul>{plan.unknown.map(item => <li key={JSON.stringify([item.kind, item.id, item.name])} className="[overflow-wrap:anywhere]">{item.name} — {item.reason}</li>)}</ul></div>}
      {plan.notes.map(note => <p className="text-sm text-[var(--brand-text-muted)]" key={note}>{note}</p>)}
    </>}
  </section>
}
