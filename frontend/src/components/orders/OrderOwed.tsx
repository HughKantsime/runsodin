import { useTranslation } from '../../contexts/I18nContext'
import { english } from '../../i18n/translate'
import { useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { orders } from '../../api'
import type { ExpectedOwedComponent, OwedComponent } from '../../api/orders'
import { Button } from '../ui'

function printPlan(component: OwedComponent, t = english) {
  const { owed, pieces_per_plate: capacity, model } = component
  const full = Math.floor(owed / capacity)
  const remainder = owed % capacity
  const plates = []
  if (full) plates.push(t('owed.plates', { count: full, capacity }))
  if (remainder) plates.push(t('owed.plates', { count: 1, capacity: remainder }))
  const plan = new Intl.ListFormat(t.locale).format(plates)
  return t('owed.plan', { count: owed, model, plan })
}

export default function OrderOwed({ orderId, items, maySchedule, onUpdated }: {
  orderId: number
  items: { id: number; product_name?: string | null }[]
  maySchedule: boolean
  onUpdated?: () => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const key = ['orders', orderId, 'owed']
  const { data, error } = useQuery({ queryKey: key, queryFn: () => orders.owed(orderId) })
  const busy = useRef(false)
  const queue = useMutation({
    mutationFn: (expected: ExpectedOwedComponent[]) => orders.queueOwed(orderId, expected),
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey: ['orders', orderId] }),
        client.invalidateQueries({ queryKey: ['jobs'] }),
      ])
      onUpdated?.()
    },
    onError: () => client.invalidateQueries({ queryKey: key }),
    onSettled: () => { busy.current = false },
  })
  if (error && !data) return <p role="alert">{error.message}</p>
  if (!data) return <p>{t('owed.loading_print_counts')}</p>
  const showAction = maySchedule && data.can_queue && !error
  return <section aria-label={t('owed.order_print_progress')} className="min-w-0 space-y-2 break-words text-sm">
    <h3 className="font-medium">{t('floor.progress')}</h3>
    {data.items.map(line => {
      const name = items.find(item => item.id === line.order_item_id)?.product_name || t('owed.order_item', { order_item_id: line.order_item_id })
      return <div key={line.order_item_id}>
        <h4 className="font-medium">{name}</h4>
        {line.components.length > 0 && <table aria-label={t('owed.print_progress_for', { name })} className="w-full table-fixed text-left">
          <thead className="text-xs"><tr>
            <th scope="col" className="w-1/3">{t('printers.model')}</th>
            <th scope="col">{t('owed.made')}</th>
            <th scope="col" className="w-1/4">{t('owed.printing_or_queued')}</th>
            <th scope="col">{t('owed.lost')}</th>
            <th scope="col">{t('owed.still_owed')}</th>
          </tr></thead>
          <tbody>{line.components.map(component => <tr key={component.model_id}>
            <th scope="row" className="py-1 pr-1 font-normal">{component.model}</th>
            <td>{component.completed}</td><td>{component.in_hand}</td><td>{component.lost}</td><td>{component.owed}</td>
          </tr>)}</tbody>
        </table>}
        {line.reason && <p>{line.reason}</p>}
        {!line.reason && line.components.length > 0 && line.components.every(component => component.owed === 0) && <p>{t('owed.nothing_owed')}</p>}
        {showAction && line.components.filter(component => component.owed > 0).map(component =>
          <p key={component.model_id} className="hidden md:block">{printPlan(component, t)}</p>)}
      </div>
    })}
    {data.reason && !data.items.some(line => line.reason === data.reason ||
      (data.reason === 'Nothing owed' && !line.reason && line.components.length > 0)) && <p>{data.reason}</p>}
    {showAction && <div className="hidden md:block"><Button disabled={queue.isPending} onClick={() => {
      if (busy.current) return
      busy.current = true
      queue.mutate(data.items.flatMap(line => line.components
        .filter(component => component.owed > 0)
        .map(({ model_id, owed }) => ({ order_item_id: line.order_item_id, model_id, owed }))))
    }}>{t('owed.queue_what_is_still_owed')}</Button></div>}
    {error && <p role="alert">{error.message}</p>}
    {queue.error && <p role="alert">{queue.error.message}</p>}
    {queue.data && <p role="status">{t('owed.queued', { count: queue.data.jobs_created })}</p>}
  </section>
}
