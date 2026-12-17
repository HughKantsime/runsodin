import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { spoolman, type DeliveryAction, type DeliverySpool, type SpoolmanDelivery } from '../../api/inventory'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { getCurrentUser } from '../../permissions'
import { formatMinutesAgo } from '../../utils/relativeTime'
import { parseServerDate } from '../../utils/shared'
import { Button } from '../ui'

const key = ['spoolman-deliveries']
const closed = (row: SpoolmanDelivery) => row.state === 'sent' || row.state === 'set_aside'
// InventoryExport's phone breakpoint also applies to the short side of a touch device in landscape.
export const spoolmanPhoneQuery = '(max-width: 639px), (pointer: coarse) and (max-height: 639px)'
function explanation(row: SpoolmanDelivery, t: Translate) {
  const reasons: Record<string, string> = {
    'not_sent: destination': t('delivery.address'),
    'not_sent: no connection': t('delivery.connection'),
    'not_sent: tls': t('delivery.tls'),
    'not_sent: busy': t('delivery.busy'),
    'not_sent: stopped': t('delivery.stopped'),
    'not_sent: interrupted before send': t('delivery.before'),
    'not_sent: could not read Spoolman weight': t('delivery.weight'),
    'spool missing in Spoolman': t('delivery.missing'),
    'restored from backup': t('delivery.restored'),
    interrupted_in_flight: t('delivery.interrupted'),
    unlinked: t('delivery.unlinked'),
  }
  if (row.legacy_hold) return t('delivery.restored')
  if (!row.reason) return null
  const http = row.reason.match(/^(?:refused: )?HTTP (\d{3})$/)
  if (http) return t('delivery.http', { code: http[1] })
  if (row.reason.startsWith('connect_failed:')) return t('delivery.failed_connection')
  return reasons[row.reason] ?? t('delivery.unconfirmed')
}

export function useDeliverySummary(audience: string) {
  return useQuery({ queryKey: [...key, 'summary', audience], queryFn: () => spoolman.deliverySummary(),
    refetchInterval: 60000, retry: false })
}

export function DeliveryCount({ audience }: { audience: string }) {
  const { t } = useTranslation()
  const { data, isError } = useDeliverySummary(audience)
  const phone = useMediaQuery(spoolmanPhoneQuery)
  if (isError) return <p role="alert">{t('delivery.count_failed')}</p>
  if (data?.count == null) return null
  return <div className="mt-3 text-sm">
    <p>{t('delivery.outstanding', { count: data.count })}</p>
    {!phone && data.can_review_unassigned && <SpoolDeliveries spoolId="unassigned" settings />}
    {!phone && Object.entries(data.spools).filter(([, count]) => count > 0).map(([id, count]) =>
      <SpoolDeliveries key={id} spoolId={Number(id)} count={count} settings />)}
  </div>
}

export function SpoolDeliveries({ spoolId, count, settings = false }: {
  spoolId: DeliverySpool; count?: number; settings?: boolean
}) {
  const { t } = useTranslation()
  const phone = useMediaQuery(spoolmanPhoneQuery)
  const [open, setOpen] = useState(false)
  const label = settings ? t('spoolTag.spool', { id: spoolId }) : 'Spoolman'
  const badge = count ? <span className="rounded-md bg-amber-500/15 px-2 py-1 text-xs font-medium">
    {t('delivery.review', { label, count })}
  </span> : null
  if (phone) return badge
  return <div className="mb-2 text-sm">
    <button type="button" className="min-h-11 text-left underline" aria-expanded={open} onClick={() => setOpen(!open)}>
      {spoolId === 'unassigned' ? t('delivery.unmatched') : badge || t('delivery.title')}
    </button>
    {open && <DeliveryHistory spoolId={spoolId} />}
  </div>
}

function DeliveryHistory({ spoolId }: { spoolId: DeliverySpool }) {
  const { t } = useTranslation()
  const states = { pending: t('delivery.pending'), failed: t('delivery.failed'), outcome_unknown: t('delivery.unknown'), in_flight: t('delivery.sending'), sent: t('delivery.sent'), set_aside: t('delivery.aside') }
  const weight = (value: number | null) => value == null ? t('delivery.unavailable') : `${value} g`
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
  return <section aria-label={t('delivery.title')} className="rounded-md border border-[var(--brand-card-border)] p-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <strong>{t('delivery.title')}</strong>
      <Button size="sm" variant="secondary" disabled={history.isFetching} onClick={() => history.refetch()}>{t('common.refresh')}</Button>
    </div>
    {history.isPending && <p role="status">{t('delivery.loading')}</p>}
    {history.isError && <p role="alert">{t('delivery.error')}</p>}
    {data && !data.server_configured && <p>{t('delivery.configure')}</p>}
    {decide.isError && <p role="alert">{requestMessage(decide.error, t)}</p>}
    {decide.isSuccess && <p role="status">{decide.variables.action === 'mark_sent' ? t('delivery.marked')
      : decide.variables.action === 'set_aside' ? t('delivery.set_aside') : t('delivery.queued')}</p>}
    {data?.rows.length === 0 && <p>{t('delivery.none')}</p>}
    <ol className="max-h-96 overflow-y-auto">
      {rows.map(row => {
        const uncertain = row.state === 'outcome_unknown' || (!!row.legacy && row.state === 'pending')
        const linked = row.spoolman_spool_id === data.linked_id
        const canAct = data.can_act && row.grams_used !== 0 && (row.state === 'failed' || row.state === 'outcome_unknown'
          || (row.state === 'pending' && (data.server_configured || row.legacy_hold)))
        const missingServer = data.server_configured && !row.same_server && !row.different_server
        const offerSend = data.server_configured && !missingServer && (!unassigned || (row.state === 'outcome_unknown' && row.same_server))
        const canCloseBoth = unassigned || !row.same_server
        const age = row.created_at ? formatMinutesAgo((Date.now() - +parseServerDate(row.created_at)) / 60000, t) : t('spools.no_time')
        return <li key={row.id} className="border-t border-[var(--brand-card-border)] py-3 space-y-1">
          <p className="font-medium">{states[row.state]} · {weight(row.grams_used)} · Spoolman #{row.spoolman_spool_id}</p>
          <p>{age} · {t('delivery.attempts', { count: row.attempts })}</p>
          {row.reason || row.legacy_hold ? <p>{explanation(row, t)}</p> : null}
          {!!row.waiting && <p>{t('delivery.waiting')}</p>}
          {row.different_server && <p>{t('delivery.different')}</p>}
          {missingServer && !closed(row) && <p>{t('delivery.verify')}</p>}
          {uncertain && !row.different_server && <>
            <p>{t('delivery.used_before')} {weight(row.upstream_used_before)}</p>
            {linked && row.same_server && <p>{t('delivery.used_now')} {weight(data.current_used)}</p>}
            {offerSend && <p>{t('delivery.twice')}</p>}
          </>}
          {canAct && row.same_server && !unassigned && !linked && <p>{t('delivery.relink')}</p>}
          {canAct && <div className="flex flex-wrap gap-2">
            {offerSend && <Button size="sm" variant="secondary" disabled={decide.isPending || !!row.waiting || row.different_server || (!unassigned && !linked)}
              onClick={() => decide.mutate({ row, action: uncertain ? 'send_again' : 'retry' })}>
              {uncertain ? t('delivery.resend') : t('delivery.retry')}
            </Button>}
            {(canCloseBoth || uncertain) && <Button size="sm" disabled={decide.isPending}
              onClick={() => decide.mutate({ row, action: 'mark_sent' })}>{t('delivery.mark')}</Button>}
            {(canCloseBoth || row.state !== 'pending' || row.legacy_hold) && <Button size="sm" variant="secondary" disabled={decide.isPending}
              onClick={() => decide.mutate({ row, action: 'set_aside' })}>{t('delivery.exclude')}</Button>}
          </div>}
        </li>
      })}
    </ol>
  </section>
}
