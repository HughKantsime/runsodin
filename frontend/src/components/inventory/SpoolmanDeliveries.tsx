import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { spoolman, type DeliveryAction, type SpoolmanDelivery } from '../../api/inventory'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { getCurrentUser } from '../../permissions'
import { formatMinutesAgo } from '../../utils/relativeTime'
import { parseServerDate } from '../../utils/shared'
import { Button } from '../ui'

const key = ['spoolman-deliveries']
const states = { pending: 'Pending', failed: 'Failed', outcome_unknown: 'Result unknown', in_flight: 'Sending', sent: 'Sent' }
const reasons: Record<string, string> = {
  'not_sent: destination': 'Could not reach the configured address.',
  'not_sent: no connection': 'Could not connect to Spoolman.',
  'not_sent: tls': 'Could not verify the Spoolman certificate.',
  'not_sent: busy': 'Spoolman is busy.',
  'not_sent: stopped': 'ODIN stopped before sending.',
  'not_sent: could not read Spoolman weight': 'Could not read the used weight.',
  'spool missing in Spoolman': 'Spool not found in Spoolman.',
  'restored from backup': 'Restored from backup.',
  interrupted_in_flight: 'Delivery was interrupted.',
  unlinked: 'The spool was unlinked.',
}

function explanation(row: SpoolmanDelivery) {
  if (row.legacy_hold) return 'Restored from backup.'
  if (!row.reason) return null
  const http = row.reason.match(/^(?:refused: )?HTTP (\d{3})$/)
  if (http) return `Spoolman returned HTTP ${http[1]}.`
  if (row.reason.startsWith('connect_failed:')) return 'Connection failed.'
  return reasons[row.reason] ?? 'Spoolman did not confirm delivery.'
}

export function useDeliverySummary(audience: string) {
  return useQuery({ queryKey: [...key, 'summary', audience], queryFn: () => spoolman.deliverySummary(),
    refetchInterval: 60000, retry: false })
}

export function DeliveryCount({ audience }: { audience: string }) {
  const { data, isError } = useDeliverySummary(audience)
  const phone = useMediaQuery('(max-width: 639px)')
  if (isError) return <p role="alert">Could not load the Spoolman delivery count.</p>
  if (data?.count == null) return null
  return <div className="mt-3 text-sm">
    <p>{data.count} failed or unconfirmed {data.count === 1 ? 'delivery' : 'deliveries'}</p>
    {!phone && Object.entries(data.spools).map(([id, count]) =>
      <SpoolDeliveries key={id} spoolId={Number(id)} count={count} settings />)}
  </div>
}

export function SpoolDeliveries({ spoolId, count, settings = false }: {
  spoolId: number; count?: number; settings?: boolean
}) {
  const phone = useMediaQuery('(max-width: 639px)')
  const [open, setOpen] = useState(false)
  const label = settings ? `Spool #${spoolId}` : 'Spoolman'
  const badge = count ? <span className="rounded-md bg-amber-500/15 px-2 py-1 text-xs font-medium">
    {label} · {count} to review
  </span> : null
  if (phone) return badge
  return <div className="mb-2 text-sm">
    <button type="button" className="min-h-11 text-left underline" aria-expanded={open} onClick={() => setOpen(!open)}>
      {badge || 'Spoolman deliveries'}
    </button>
    {open && <DeliveryHistory spoolId={spoolId} />}
  </div>
}

const weight = (value: number | null) => value == null ? 'Unavailable' : `${value} g`

function DeliveryHistory({ spoolId }: { spoolId: number }) {
  const client = useQueryClient()
  const user = getCurrentUser()
  const history = useQuery({ queryKey: [...key, spoolId, user?.id, user?.group_id, user?.role], queryFn: () => spoolman.deliveries(spoolId),
    retry: false, refetchInterval: query => query.state.data?.rows.some(r =>
      r.state === 'in_flight' || (r.state === 'pending' && !r.legacy && !r.waiting)) ? 10000 : false })
  const decide = useMutation({
    mutationFn: ({ row, action }: { row: SpoolmanDelivery; action: DeliveryAction }) =>
      spoolman.decide(spoolId, row, action),
    onSettled: () => client.invalidateQueries({ queryKey: key }),
  })
  const { data } = history
  // Keep the first unresolved deduction in view even on a spool with a long history.
  const rows = data ? [...data.rows.filter(r => r.state !== 'sent'), ...data.rows.filter(r => r.state === 'sent').reverse()] : []
  return <section aria-label="Spoolman deliveries" className="rounded-md border border-[var(--brand-card-border)] p-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <strong>Spoolman deliveries</strong>
      <Button size="sm" variant="secondary" disabled={history.isFetching} onClick={() => history.refetch()}>Refresh</Button>
    </div>
    {history.isPending && <p role="status">Loading deliveries…</p>}
    {history.isError && <p role="alert">Could not load deliveries.</p>}
    {decide.isError && <p role="alert">{decide.error.message}</p>}
    {decide.isSuccess && <p role="status">{decide.variables.action === 'mark_sent' ? 'Marked as sent.' : 'Delivery queued.'}</p>}
    {data?.rows.length === 0 && <p>No deliveries yet.</p>}
    <ol className="max-h-96 overflow-y-auto">
      {rows.map(row => {
        const uncertain = row.state === 'outcome_unknown' || (!!row.legacy && row.state === 'pending')
        const linked = row.spoolman_spool_id === data.linked_id
        const canAct = data.can_act && row.grams_used !== 0 && ['failed', 'pending', 'outcome_unknown'].includes(row.state)
        const age = row.created_at ? formatMinutesAgo((Date.now() - +parseServerDate(row.created_at)) / 60000) : 'Time unavailable'
        return <li key={row.id} className="border-t border-[var(--brand-card-border)] py-3 space-y-1">
          <p className="font-medium">{states[row.state]} · {weight(row.grams_used)} · Spoolman #{row.spoolman_spool_id}</p>
          <p>{age} · {row.attempts} {row.attempts === 1 ? 'attempt' : 'attempts'}</p>
          {row.reason || row.legacy_hold ? <p>{explanation(row)}</p> : null}
          {!!row.waiting && <p>Waiting behind an earlier delivery.</p>}
          {uncertain && <>
            <p>Used before sending · {weight(row.upstream_used_before)}</p>
            <p>Used now · {weight(linked ? data.current_used : null)}</p>
            <p>Other printers or people can change this weight. Sending again may count this filament twice.</p>
          </>}
          {canAct && !linked && <p>Link the original Spoolman spool to try again.</p>}
          {canAct && <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" disabled={decide.isPending || !!row.waiting || !linked}
              onClick={() => decide.mutate({ row, action: uncertain ? 'send_again' : 'retry' })}>
              {uncertain ? 'Send again' : 'Retry now'}
            </Button>
            {uncertain && <Button size="sm" disabled={decide.isPending}
              onClick={() => decide.mutate({ row, action: 'mark_sent' })}>Mark as sent</Button>}
          </div>}
        </li>
      })}
    </ol>
  </section>
}
