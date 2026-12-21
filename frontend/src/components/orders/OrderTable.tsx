import { useTranslation } from '../../contexts/I18nContext'
import { useMoney } from '../../contexts/DisplayCurrency'
import Table from '../ui/Table'
import { Eye, Pencil, Trash2, Play, Truck, Ban } from 'lucide-react'
import { canDo } from '../../permissions'
import { Button, StatusBadge } from '../ui'
import { parseServerDate } from '../../utils/shared'
import { isOrderInProduction, orderPlatformLabel, orderStatusLabel } from '../../utils/orderLabels'
import type { OrderSummary } from '../../types'

// The order's own date; orders entered in the app have none, so the day they were entered.
const orderDay = (order: OrderSummary) => {
  const date = order.order_date ?? order.created_at
  return date ? parseServerDate(date).toLocaleDateString() : null
}

export default function OrderTable({ orders, STATUS_CLASSES, onDetail, onEdit, onSchedule, onShip, onCancel, onDelete }: { orders: OrderSummary[]; STATUS_CLASSES: Record<string, string>; onDetail: (order: OrderSummary) => void; onEdit: (order: OrderSummary) => void; onSchedule: (id: number) => void; onShip: (order: OrderSummary) => void; onCancel: (order: OrderSummary) => void; onDelete: (id: number) => void }) {
  const { t } = useTranslation()
  const money = useMoney()
  function statusBadge(order: OrderSummary) {
    const { status, fulfilled_items, total_items } = order
    const label = orderStatusLabel(status, t)
    const progress = status === 'partial' && fulfilled_items != null && total_items != null
      ? ` ${fulfilled_items}/${total_items}` : ''
    return <StatusBadge kind="order" status={status} label={label + progress} />
  }
  return (
    <div tabIndex={0} role="region" aria-label={t('nav.orders')} className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] overflow-hidden">
      {/* Mobile card view */}
      <div className="block md:hidden divide-y divide-[var(--brand-card-border)]">
        {orders.map(order => (
          <div key={order.id} className="p-4">
            <div className="flex justify-between items-start mb-2">
              <button
                onClick={() => onDetail(order)}
                className="font-medium text-[var(--brand-primary)] hover:text-[var(--brand-primary)] max-sm:min-h-11"
              >
                {order.order_number || `#${order.id}`}
              </button>
              {statusBadge(order)}
            </div>
            <div className="text-sm space-y-1 text-[var(--brand-muted)] mb-3">
              <div>{t('order.platform_value', { value: order.platform ? orderPlatformLabel(order.platform, t) : '-' })}</div>
              <div>{t('order.customer_value', { value: order.customer_name || '-' })}</div>
              <div>{t('order.items_value', { value: order.item_count || 0 })}</div>
              <div>{t('order.revenue_label')} <span className="font-mono">{order.revenue != null ? money(order.revenue) : '-'}</span></div>
              {orderDay(order) && <div>{t('order.date_value', { value: orderDay(order) })}</div>}
            </div>
            <div className="flex gap-1 max-sm:[&_button]:min-h-11 max-sm:[&_button]:min-w-11">
              <Button variant="ghost" size="icon" icon={Eye} onClick={() => onDetail(order)} className="text-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/10" title={t('order.view_details')} />
              {canDo('orders.edit') && (
                <Button variant="ghost" size="icon" icon={Pencil} onClick={() => onEdit(order)} title={t('order.edit_order')} />
              )}
              {canDo('orders.edit') && order.status === 'pending' && (
                <Button variant="ghost" size="icon" icon={Play} onClick={() => onSchedule(order.id)} className="text-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/10" title={t('order.schedule_jobs')} />
              )}
              {canDo('orders.ship') && !order.has_show_fulfillment && order.status === 'fulfilled' && (
                <Button variant="ghost" size="icon" icon={Truck} onClick={() => onShip(order)} className="text-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/10" title={t('order.mark_shipped')} />
              )}
              {canDo('orders.edit') && (order.status === 'pending' || isOrderInProduction(order.status)) && (
                <Button variant="ghost" size="icon" icon={Ban} onClick={() => onCancel(order)} className="text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/50" title={t('order.cancel_order')} />
              )}
              {canDo('orders.delete') && !order.has_show_fulfillment && (
                <Button variant="ghost" size="icon" icon={Trash2} onClick={() => onDelete(order.id)} className="text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/50" title={t('common.delete')} />
              )}
            </div>
          </div>
        ))}
      </div>

      {/* Desktop table view */}
      <Table className="w-full hidden md:table">
        <thead className="bg-[var(--brand-content-bg)]">
          <tr>
            <th scope="col" className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">{t('order.number')}</th>
            <th scope="col" className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">{t('order.date')}</th>
            <th scope="col" className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">{t('order.platform')}</th>
            <th scope="col" className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">{t('order.customer')}</th>
            <th scope="col" className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">{t('common.status')}</th>
            <th scope="col" className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">{t('order.items')}</th>
            <th scope="col" className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">{t('orders.revenue')}</th>
            <th scope="col" className="px-4 py-3 text-right text-sm font-medium text-[var(--brand-muted)]">{t('common.actions')}</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-[var(--brand-card-border)]">
          {orders.map(order => (
            <tr key={order.id} className="hover:bg-[var(--brand-input-bg)]/50 transition-colors">
              <td className="px-4 py-3">
                <button onClick={() => onDetail(order)} className="font-medium text-[var(--brand-primary)] hover:text-[var(--brand-primary)]">
                  {order.order_number || `#${order.id}`}
                </button>
              </td>
              <td className="px-4 py-3 text-[var(--brand-muted)] text-sm">
                {orderDay(order) ?? '-'}
              </td>
              <td className="px-4 py-3 text-[var(--brand-text-secondary)]">{order.platform ? orderPlatformLabel(order.platform, t) : '-'}</td>
              <td className="px-4 py-3 text-[var(--brand-text-secondary)]">{order.customer_name || '-'}</td>
              <td className="px-4 py-3">
                {statusBadge(order)}
              </td>
              <td className="px-4 py-3 text-[var(--brand-text-secondary)]">{order.item_count || 0}</td>
              <td className="px-4 py-3 text-[var(--brand-text)] font-mono">{order.revenue != null ? money(order.revenue) : '-'}</td>
              <td className="px-4 py-3 text-right">
                <Button variant="ghost" size="icon" icon={Eye} onClick={() => onDetail(order)} className="text-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/10" title={t('order.view_details')} />
                {canDo('orders.edit') && (
                  <Button variant="ghost" size="icon" icon={Pencil} onClick={() => onEdit(order)} title={t('order.edit_order')} />
                )}
                {canDo('orders.edit') && order.status === 'pending' && (
                  <Button variant="ghost" size="icon" icon={Play} onClick={() => onSchedule(order.id)} className="text-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/10" title={t('order.schedule_jobs')} />
                )}
                {canDo('orders.ship') && !order.has_show_fulfillment && order.status === 'fulfilled' && (
                  <Button variant="ghost" size="icon" icon={Truck} onClick={() => onShip(order)} className="text-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/10" title={t('order.mark_shipped')} />
                )}
                {canDo('orders.edit') && (order.status === 'pending' || isOrderInProduction(order.status)) && (
                  <Button variant="ghost" size="icon" icon={Ban} onClick={() => onCancel(order)} className="text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/50" title={t('order.cancel_order')} />
                )}
                {canDo('orders.delete') && !order.has_show_fulfillment && (
                  <Button variant="ghost" size="icon" icon={Trash2} onClick={() => onDelete(order.id)} className="text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/50" title={t('common.delete')} />
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </Table>
    </div>
  )
}
