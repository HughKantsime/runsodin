import { useState } from 'react'
import { useInfiniteQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { Link } from 'react-router-dom'
import { spools, type SpoolHistoryRow } from '../../api/inventory'
import { canAccessPage, getCurrentUser } from '../../permissions'
import { formatDate } from '../../utils/shared'
import PageState from '../ui/PageState'

function description(row: SpoolHistoryRow) {
  const amount = row.grams == null ? '' : ` ${row.grams.toFixed(0)} g`
  switch (row.kind) {
    case 'print': return `Print used${amount}`
    case 'manual': return `Manual use${amount}`
    case 'weigh': return `Weighed, balance decreased by${amount}`
    case 'edit': return row.balance_g == null ? `Balance decreased by${amount}` : `Balance set to ${row.balance_g.toFixed(0)} g`
    case 'ams': return `AMS reading${amount}`
    case 'ams_override':
      return row.before_g == null || row.after_g == null
        ? 'The AMS reading replaced the set weight.'
        : `The AMS reading replaced the set weight of ${row.before_g.toFixed(0)} g with ${row.after_g.toFixed(0)} g.`
    case 'rfid_merge': return 'RFID spool records merged'
    case 'rfid_undo': return 'RFID assignment undone'
    case 'runout': return 'Printer reported a runout'
    default: return `Recorded use${amount}`
  }
}

function Changes({ spoolId }: { spoolId: number }) {
  const user = getCurrentUser()
  const history = useInfiniteQuery({
    queryKey: ['spools', 'history', spoolId, user?.id, user?.group_id, user?.role],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => spools.history(spoolId, pageParam),
    getNextPageParam: page => page.next_cursor,
    retry: false,
    gcTime: 0,
  })
  const rows = history.data?.pages.flatMap(page => page.rows)
  const more = history.hasNextPage || history.isFetchNextPageError
  return <div className="max-h-96 overflow-y-auto [overflow-wrap:anywhere]">
    {rows && rows.length > 0 && <ol>
      {rows.map(row => <li key={row.id} className="border-t border-[var(--brand-card-border)] py-2">
        <div className="font-medium">{description(row)}</div>
        {row.reason && <div className="text-xs text-[var(--brand-text-muted)]">{row.reason}</div>}
        <time className="block text-xs text-[var(--brand-text-muted)]" dateTime={row.at ?? undefined}>
          {row.at ? formatDate(row.at) : 'Time unavailable'}
        </time>
        {row.job_name && <div>{row.job_id != null && canAccessPage('jobs')
          ? <Link className="underline" to={`/jobs?job=${row.job_id}`}>{row.job_name}</Link> : row.job_name}</div>}
        {row.printer_name && <div>{row.printer_id != null && canAccessPage('printers')
          ? <Link className="underline" to={`/printers/${row.printer_id}`}>{row.printer_name}</Link> : row.printer_name}</div>}
        {row.actor && <div>By {row.actor}</div>}
      </li>)}
    </ol>}
    {rows?.length === 0 && <PageState kind="empty">No recorded changes yet.</PageState>}
    {history.isFetching && <PageState kind="loading" role="status">Loading history…</PageState>}
    {history.isError && <PageState kind="error" role="alert">Could not load history.</PageState>}
    {(history.isError || more) && <button type="button" className="min-h-11 underline" disabled={history.isFetching}
      onClick={() => history.isError && !history.isFetchNextPageError ? history.refetch() : history.fetchNextPage()}>
      {history.isError ? 'Try again' : 'Show older'}
    </button>}
  </div>
}

export default function SpoolHistory({ spoolId }: { spoolId: number }) {
  const [open, setOpen] = useState(false)
  const Icon = open ? ChevronDown : ChevronRight
  return <section className="mb-2 min-w-0 text-sm text-[var(--brand-text-secondary)]">
    <button type="button" aria-expanded={open} className="flex min-h-11 items-center gap-1 font-medium"
      onClick={() => setOpen(!open)}><Icon size={16} aria-hidden />History</button>
    {open && <Changes spoolId={spoolId} />}
  </section>
}
