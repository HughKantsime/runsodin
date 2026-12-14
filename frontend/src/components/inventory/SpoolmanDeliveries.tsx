import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { spoolman, type DeliveryAction, type DeliverySpool, type SpoolmanDelivery } from '../../api/inventory'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { getCurrentUser } from '../../permissions'
import { formatMinutesAgo } from '../../utils/relativeTime'
import { parseServerDate } from '../../utils/shared'
import { Button } from '../ui'

const key = ['spoolman-deliveries']
const states = { pending: 'Pending', failed: 'Failed', outcome_unknown: 'Result unknown', in_flight: 'Sending', sent: 'Sent', set_aside: 'Set aside' }
const closed = (row: SpoolmanDelivery) => row.state === 'sent' || row.state === 'set_aside'
// InventoryExport's phone breakpoint also applies to the short side of a touch device in landscape.
export const spoolmanPhoneQuery = '(max-width: 639px), (pointer: coarse) and (max-height: 639px)'
const reasons: Record<string, string> = {
  'not_sent: destination': 'Could not reach the configured address.',
  'not_sent: no connection': 'Could not connect to Spoolman.',
  'not_sent: tls': 'Could not verify the Spoolman certificate.',
  'not_sent: busy': 'Spoolman is busy.',
  'not_sent: stopped': 'ODIN stopped before sending.',
  'not_sent: interrupted before send': 'Delivery was interrupted before sending.',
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
  const phone = useMediaQuery(spoolmanPhoneQuery)
  if (isError) return <p role="alert">Could not load the Spoolman delivery count.</p>
  if (data?.count == null) return null
  return <div className="mt-3 text-sm">
    <p>{data.count} failed or unconfirmed {data.count === 1 ? 'delivery' : 'deliveries'}</p>
    {!phone && data.can_review_unassigned && <SpoolDeliveries spoolId="unassigned" settings />}
    {!phone && Object.entries(data.spools).filter(([, count]) => count > 0).map(([id, count]) =>
      <SpoolDeliveries key={id} spoolId={Number(id)} count={count} settings />)}
  </div>
}

export function SpoolDeliveries({ spoolId, count, settings = false }: {
  spoolId: DeliverySpool; count?: number; settings?: boolean
}) {
  const phone = useMediaQuery(spoolmanPhoneQuery)
  const [open, setOpen] = useState(false)
  const label = settings ? `Spool #${spoolId}` : 'Spoolman'
  const badge = count ? <span className="rounded-md bg-amber-500/15 px-2 py-1 text-xs font-medium">
    {label} · {count} to review
  </span> : null
  if (phone) return badge
  return <div className="mb-2 text-sm">
    <button type="button" className="min-h-11 text-left underline" aria-expanded={open} onClick={() => setOpen(!open)}>
      {spoolId === 'unassigned' ? 'Deliveries without a matching ODIN spool' : badge || 'Spoolman deliveries'}
    </button>
    {open && <DeliveryHistory spoolId={spoolId} />}
  </div>
}

const weight = (value: number | null) => value == null ? 'Unavailable' : `${value} g`

function DeliveryHistory({ spoolId }: { spoolId: DeliverySpool }) {
  const unassigned = spoolId === 'unassigned'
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
  const rows = data ? [...data.rows.filter(r => !closed(r)), ...data.rows.filter(closed).reverse()] : []
  return <section aria-label="Spoolman deliveries" className="rounded-md border border-[var(--brand-card-border)] p-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <strong>Spoolman deliveries</strong>
      <Button size="sm" variant="secondary" disabled={history.isFetching} onClick={() => history.refetch()}>Refresh</Button>
    </div>
    {history.isPending && <p role="status">Loading deliveries…</p>}
    {history.isError && <p role="alert">Could not load deliveries.</p>}
    {data && !data.server_configured && <p>Set the Spoolman URL in Settings first.</p>}
    {decide.isError && <p role="alert">{decide.error.message}</p>}
    {decide.isSuccess && <p role="status">{decide.variables.action === 'mark_sent' ? 'Marked as sent.'
      : decide.variables.action === 'set_aside' ? 'Delivery set aside.' : 'Delivery queued.'}</p>}
    {data?.rows.length === 0 && <p>No deliveries yet.</p>}
    <ol className="max-h-96 overflow-y-auto">
      {rows.map(row => {
        const uncertain = row.state === 'outcome_unknown' || (!!row.legacy && row.state === 'pending')
        const linked = row.spoolman_spool_id === data.linked_id
        const canAct = data.can_act && row.grams_used !== 0 && (row.state === 'failed' || row.state === 'outcome_unknown'
          || (row.state === 'pending' && (data.server_configured || row.legacy_hold)))
        const missingServer = data.server_configured && !row.same_server && !row.different_server
        const offerSend = data.server_configured && !missingServer && (!unassigned || (row.state === 'outcome_unknown' && row.same_server))
        const canCloseBoth = unassigned || !row.same_server
        const age = row.created_at ? formatMinutesAgo((Date.now() - +parseServerDate(row.created_at)) / 60000) : 'Time unavailable'
        return <li key={row.id} className="border-t border-[var(--brand-card-border)] py-3 space-y-1">
          <p className="font-medium">{states[row.state]} · {weight(row.grams_used)} · Spoolman #{row.spoolman_spool_id}</p>
          <p>{age} · {row.attempts} {row.attempts === 1 ? 'attempt' : 'attempts'}</p>
          {row.reason || row.legacy_hold ? <p>{explanation(row)}</p> : null}
          {!!row.waiting && <p>Waiting behind an earlier delivery.</p>}
          {row.different_server && <p>This delivery belongs to a different Spoolman server.</p>}
          {missingServer && !closed(row) && <p>ODIN cannot verify the original Spoolman server.</p>}
          {uncertain && !row.different_server && <>
            <p>Used before sending · {weight(row.upstream_used_before)}</p>
            {linked && row.same_server && <p>Used now · {weight(data.current_used)}</p>}
            {offerSend && <p>Other printers or people can change this weight. Sending again may count this filament twice.</p>}
          </>}
          {canAct && row.same_server && !unassigned && !linked && <p>Link the original Spoolman spool to try again.</p>}
          {canAct && <div className="flex flex-wrap gap-2">
            {offerSend && <Button size="sm" variant="secondary" disabled={decide.isPending || !!row.waiting || row.different_server || (!unassigned && !linked)}
              onClick={() => decide.mutate({ row, action: uncertain ? 'send_again' : 'retry' })}>
              {uncertain ? 'Send again' : 'Retry now'}
            </Button>}
            {(canCloseBoth || uncertain) && <Button size="sm" disabled={decide.isPending}
              onClick={() => decide.mutate({ row, action: 'mark_sent' })}>Mark as sent</Button>}
            {(canCloseBoth || row.state !== 'pending' || row.legacy_hold) && <Button size="sm" variant="secondary" disabled={decide.isPending}
              onClick={() => decide.mutate({ row, action: 'set_aside' })}>Set aside</Button>}
          </div>}
        </li>
      })}
    </ol>
  </section>
}
