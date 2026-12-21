import { useTranslation } from '../../contexts/I18nContext'
import PackByScan from './PackByScan'
import OrderOwed from './OrderOwed'
import OrderJobs from './OrderJobs'
import { useMoney } from '../../contexts/DisplayCurrency'
import MeasuredFilamentCost from './MeasuredFilamentCost'
import ShowFulfillment from './ShowFulfillment'
import { useLicense } from '../../LicenseContext'
import PieceSerials from '../jobs/PieceSerials'
import {getCurrentUser} from '../../permissions'
import { useEffect, useState } from 'react'
import type { Order } from '../../types/order'
import { Plus, Truck } from 'lucide-react'
import { Modal, StatusBadge } from '../ui'
import { ORDER_PLATFORMS, isOrderInProduction, orderPlatformLabel, orderStatusLabel } from '../../utils/orderLabels'

export function CreateOrderModal({ isOpen, onClose, onSubmit, formData, setFormData, items, setItems, productList }: { isOpen: boolean; onClose: () => void; onSubmit: (e: React.FormEvent) => void; formData: any; setFormData: (d: any) => void; items: any[]; setItems: (items: any[]) => void; productList: any[] }) {
  const { t, formatLocale } = useTranslation()
  const money = useMoney(formatLocale)
  if (!isOpen) return null

  const addItem = () => setItems([...items, { product_id: '', quantity: 1, unit_price: '' }])

  const updateItem = (index, field, value) => {
    const updated = [...items]
    updated[index][field] = value
    if (field === 'product_id' && value) {
      const product = productList.find(p => p.id === parseInt(value))
      updated[index].unit_price = product?.price ?? ''
    }
    setItems(updated)
  }

  const removeItem = (index) => setItems(items.filter((_, i) => i !== index))

  const calcItemsTotal = () => items.reduce((sum, item) => {
    const qty = parseInt(item.quantity) || 0
    const price = parseFloat(item.unit_price) || 0
    return sum + (qty * price)
  }, 0)

  return (
    <Modal isOpen={isOpen} onClose={onClose} title={t('orders.new')} size="xl" mobileSheet={false}>
      <form onSubmit={onSubmit} className="space-y-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div>
            <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('order.order_number')}</label>
            <input
              type="text"
              value={formData.order_number}
              onChange={(e) => setFormData({ ...formData, order_number: e.target.value })}
              className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] focus:border-[var(--brand-primary)] focus:outline-hidden text-sm"
              placeholder="ETSY-12345"
            />
          </div>
          <div>
            <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('order.platform')}</label>
            <select
              value={formData.platform}
              onChange={(e) => setFormData({ ...formData, platform: e.target.value })}
              className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm"
            >
              {ORDER_PLATFORMS.map(p => (
                <option key={p} value={p}>{orderPlatformLabel(p, t)}</option>
              ))}
            </select>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div>
            <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('order.customer_name')}</label>
            <input
              type="text"
              value={formData.customer_name}
              onChange={(e) => setFormData({ ...formData, customer_name: e.target.value })}
              className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] focus:border-[var(--brand-primary)] focus:outline-hidden text-sm"
            />
          </div>
          <div>
            <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('order.customer_email')}</label>
            <input
              type="email"
              value={formData.customer_email}
              onChange={(e) => setFormData({ ...formData, customer_email: e.target.value })}
              className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] focus:border-[var(--brand-primary)] focus:outline-hidden text-sm"
            />
          </div>
        </div>

        {/* Line Items */}
        <div>
          <div className="flex justify-between items-center mb-2">
            <label className="block text-sm font-medium text-[var(--brand-text)]">{t('order.line_items')}</label>
            <button type="button" onClick={addItem} className="text-xs text-[var(--brand-primary)] hover:text-[var(--brand-primary)] flex items-center gap-1">
              <Plus size={14} /> {t('order.add_item')}
            </button>
          </div>
          {items.length === 0 ? (
            <p className="text-sm text-[var(--brand-muted)]">{t('order.add_products_to_this_order')}</p>
          ) : (
            <div className="space-y-2">
              {items.map((item, i) => (
                <div key={i} className="flex flex-col sm:flex-row gap-2 items-stretch sm:items-center">
                  <select
                    value={item.product_id}
                    onChange={(e) => updateItem(i, 'product_id', e.target.value)}
                    className="flex-1 rounded-md px-2 py-1.5 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]"
                  >
                    <option value="">{t('order.select_product')}</option>
                    {productList.map(p => (
                      <option key={p.id} value={p.id}>{p.name} {p.sku ? `(${p.sku})` : ''}</option>
                    ))}
                  </select>
                  <div className="flex gap-2">
                    <input
                      type="number"
                      min="1"
                      value={item.quantity}
                      onChange={(e) => updateItem(i, 'quantity', e.target.value)}
                      className="w-16 rounded-md px-2 py-1.5 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]"
                      placeholder={t('order.qty')}
                    />
                    <input
                      type="number"
                      step="0.01"
                      value={item.unit_price}
                      onChange={(e) => updateItem(i, 'unit_price', e.target.value)}
                      className="w-24 rounded-md px-2 py-1.5 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]"
                      placeholder={t('models.price')}
                    />
                    <button
                      type="button"
                      onClick={() => removeItem(i)}
                      className="p-2 text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/30 rounded-md transition-colors"
                    >
                      <span className="sr-only">{t('order.remove_item')}</span>&times;
                    </button>
                  </div>
                </div>
              ))}
              <div className="text-right text-sm text-[var(--brand-muted)] font-mono">
                {t('order.subtotal', { value: money(calcItemsTotal()) })}
              </div>
            </div>
          )}
        </div>

        {/* Financials */}
        <div className="border-t border-[var(--brand-card-border)] pt-4">
          <label className="block text-sm font-medium mb-2 text-[var(--brand-text)]">{t('order.financials')}</label>
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-4">
            <div>
              <label className="block text-xs mb-1 text-[var(--brand-muted)]">{t('orders.revenue')}</label>
              <input type="number" step="0.01" value={formData.revenue} onChange={(e) => setFormData({ ...formData, revenue: e.target.value })} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" placeholder="0.00" />
            </div>
            <div>
              <label className="block text-xs mb-1 text-[var(--brand-muted)]">{t('order.platform_fees')}</label>
              <input type="number" step="0.01" value={formData.platform_fees} onChange={(e) => setFormData({ ...formData, platform_fees: e.target.value })} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" placeholder="0.00" />
            </div>
            <div>
              <label className="block text-xs mb-1 text-[var(--brand-muted)]">{t('order.payment_fees')}</label>
              <input type="number" step="0.01" value={formData.payment_fees} onChange={(e) => setFormData({ ...formData, payment_fees: e.target.value })} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" placeholder="0.00" />
            </div>
            <div>
              <label className="block text-xs mb-1 text-[var(--brand-muted)]">{t('order.shipping_charged')}</label>
              <input type="number" step="0.01" value={formData.shipping_charged} onChange={(e) => setFormData({ ...formData, shipping_charged: e.target.value })} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" placeholder="0.00" />
            </div>
            <div>
              <label className="block text-xs mb-1 text-[var(--brand-muted)]">{t('order.shipping_cost')}</label>
              <input type="number" step="0.01" value={formData.shipping_cost} onChange={(e) => setFormData({ ...formData, shipping_cost: e.target.value })} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" placeholder="0.00" />
            </div>
          </div>
        </div>

        <div>
          <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('common.notes')}</label>
          <textarea value={formData.notes} onChange={(e) => setFormData({ ...formData, notes: e.target.value })} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" rows={2} />
        </div>

        <div data-modal-footer className="flex justify-end gap-2 pt-4 border-t border-[var(--brand-card-border)]">
          <button type="button" onClick={onClose} className="px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md transition-colors text-sm">
            {t('common.cancel')}
          </button>
          <button type="submit" className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md transition-colors text-sm">
            {t('order.create_order')}
          </button>
        </div>
      </form>
    </Modal>
  )
}

export function ProductionConfirmation({ item, onConfirm }: { item: any; onConfirm: (itemId: number, quantity: number) => Promise<void> }) {
  const { t } = useTranslation()
  const [quantity, setQuantity] = useState(String(item.fulfilled_quantity ?? 0))
  const [busy, setBusy] = useState(false)
  const amount = Number(quantity)
  const valid = quantity.trim() !== '' && Number.isInteger(amount) && amount >= 0 && amount <= item.quantity
  return (
    <form className="flex flex-wrap items-center gap-2 text-sm" onSubmit={async event => {
      event.preventDefault()
      if (!valid || busy) return
      setBusy(true)
      try { await onConfirm(item.id, amount) } catch { /* The caller displays the server error. */ }
      finally { setBusy(false) }
    }}>
      <label htmlFor={`production-${item.id}`} className="text-[var(--brand-muted)]">{t('order.produced_quantity')}</label>
      <input id={`production-${item.id}`} type="number" min={0} max={item.quantity} step={1}
        value={quantity} onChange={event => setQuantity(event.target.value)} disabled={busy}
        className="w-20 rounded-md px-2 py-1 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]" />
      <button type="submit" disabled={!valid || busy}
        className="px-3 py-1 rounded-md bg-[var(--brand-primary)] disabled:opacity-50">
        {busy ? t('common.saving') : t('order.confirm_production')}
      </button>
    </form>
  )
}


export function OrderDetailModal({ isOpen, order, onClose, onSchedule, onShip, onCancel, onDownloadInvoice, onConfirmProduction, onShowUpdated, onJobsUpdated, STATUS_CLASSES, canDo }: { isOpen: boolean; order: any; onClose: () => void; onSchedule: (id: number) => void; onShip: (order: any) => void; onCancel: (order: any) => void; onDownloadInvoice: (order: any) => void; onConfirmProduction: (itemId: number, quantity: number) => Promise<void>; onShowUpdated?: (id:number, fresh?: Order)=>void; onJobsUpdated?: () => void; STATUS_CLASSES: Record<string, string>; canDo: (action: string) => boolean }) {
  const { t, formatLocale } = useTranslation()
  const money = useMoney(formatLocale)
  const { hasFeature } = useLicense()
  const [packingOrder, setPackingOrder] = useState<number | null>(null)
  useEffect(() => {
    if (!isOpen || !order) setPackingOrder(null)
  }, [isOpen, order])
  if (!isOpen || !order) return null
  const trace = hasFeature('traceability')
  const statusLabel = orderStatusLabel(order.status, t)
  const mayPack = trace && canDo('jobs.traceability') && canDo('orders.ship')
  if (mayPack && packingOrder === order.id) return <PackByScan key={order.id} order={order}
    onClose={() => setPackingOrder(null)} onUpdated={fresh => onShowUpdated?.(order.id, fresh)} />

  return (
    <Modal isOpen={isOpen} onClose={onClose} title={t('order.title', { value: order.order_number || `#${order.id}` })} size="xl" mobileSheet={false}>
      <div className="space-y-4">
        {(order.items?.length ?? 0) > 0 && (canDo('jobs.start') || canDo('jobs.complete')) &&
          <OrderJobs key={`jobs-${order.id}`} orderId={order.id} onUpdated={onJobsUpdated} />}
        <MeasuredFilamentCost key={`cost-${order.id}`} orderId={order.id} />
        {/* Status & Actions */}
        <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-2">
          <StatusBadge kind="order" status={order.status} label={statusLabel} classic={
            <span className={`px-3 py-1 rounded-md text-sm ${STATUS_CLASSES[order.status] || 'bg-[var(--brand-card-border)] text-[var(--brand-text-secondary)]'}`}>
              {statusLabel}
            </span>
          } />
          <div className="flex flex-wrap gap-2">
            {trace && <a className="underline" href={`/api/orders/${order.id}/tag?format=pdf`} target="_blank" rel="noopener noreferrer">{t('order.order_tag')}</a>}
            {mayPack && !['shipped', 'cancelled'].includes(order.status) &&
              <button type="button" className="underline" onClick={() => setPackingOrder(order.id)}>{t('order.pack_by_scan')}</button>}
            {canDo('orders.edit') && order.status === 'pending' && (
              <button
                onClick={() => onSchedule(order.id)}
                className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md transition-colors text-sm"
              >
                {t('order.schedule_jobs')}
              </button>
            )}
            {canDo('orders.ship') && !order.has_show_fulfillment && order.status === 'fulfilled' && (
              <button
                onClick={() => onShip(order)}
                className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md transition-colors text-sm"
              >
                {t('order.mark_shipped')}
              </button>
            )}
            {canDo('orders.edit') && (order.status === 'pending' || isOrderInProduction(order.status)) && (
              <button
                onClick={() => onCancel(order)}
                className="px-4 py-2 bg-red-600 hover:bg-red-500 rounded-md transition-colors text-sm flex items-center gap-2"
              >
                {t('order.cancel_order')}
              </button>
            )}
            <button
              onClick={() => onDownloadInvoice(order)}
              className="px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md transition-colors text-sm flex items-center gap-2"
              title={t('order.download_invoice_pdf')}
            >
              {t('order.invoice')}
            </button>
          </div>
        </div>

        {/* Customer Info */}
        <div className="grid grid-cols-2 gap-4 text-sm">
          <div><span className="text-[var(--brand-muted)]">{t('order.platform_label')}</span> <span className="text-[var(--brand-text)]">{order.platform ? orderPlatformLabel(order.platform, t) : '-'}</span></div>
          <div><span className="text-[var(--brand-muted)]">{t('order.customer_label')}</span> <span className="text-[var(--brand-text)]">{order.customer_name || '-'}</span></div>
        </div>

        {/* Line Items */}
        <div>
          <h3 className="font-medium mb-2 text-[var(--brand-text)]">{t('order.items')}</h3>
          {order.items?.some(item => item.can_confirm_production) && (
            <p className="text-sm text-[var(--brand-muted)] mb-2">{t('order.production_help')}</p>
          )}
          <div className="rounded-md p-3 space-y-2 bg-[var(--brand-content-bg)]">
            {order.items?.map(item => (
              <div key={item.id} className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-1">
                <div className="text-[var(--brand-text)]">
                  <span className="font-medium">{item.quantity}x</span> {item.product_name || t('order.product_id', { product_id: item.product_id })}
                  {item.serials?.length > 0 && hasFeature('traceability') && canDo('jobs.traceability') && <PieceSerials values={item.serials} groups={item.serial_groups} />}
                  {trace && canDo('jobs.traceability') && item.packed_count != null && <div className="break-all">
                    <p>{t('order.packed', { packed: item.packed_count, count: item.pieces_needed })}</p>
                    <ul>{item.packed_serials?.map(serial => <li key={serial}>{serial}</li>)}</ul>
                  </div>}
                  {item.product_sku && <span className="text-sm ml-2 text-[var(--brand-muted)]">({item.product_sku})</span>}
                </div>
                {item.can_confirm_production && canDo('orders.ship') && (
                  <ProductionConfirmation key={`${order.id}-${item.id}-${item.fulfilled_quantity}`} item={item} onConfirm={onConfirmProduction} />
                )}
                <div className="flex items-center gap-4 text-sm">
                  <span className="text-[var(--brand-text-secondary)]">{item.subtotal == null ? t('piece.not_recorded') : money(item.subtotal)}</span>
                  <span className={item.is_fulfilled ? 'text-status-printing' : 'text-status-pending'}>
                    {item.is_fulfilled ? t('common.done') : `${item.fulfilled_quantity}/${item.quantity}`}
                  </span>
                </div>
              </div>
            ))}
          </div>
        </div>

        {isOrderInProduction(order.status) && <OrderOwed key={`owed-${order.id}`} orderId={order.id}
          items={order.items ?? []} maySchedule={canDo('orders.create')} onUpdated={onJobsUpdated} />}

        {/* Jobs Progress */}
        <div>
          <h3 className="font-medium mb-2 text-[var(--brand-text)]">{t('nav.jobs')}</h3>
          <div className="text-sm text-[var(--brand-text-secondary)]">
            {t('order.progress', { jobs_complete: order.jobs_complete, jobs_total: order.jobs_total })}
            <div
              className="w-full rounded-md h-2 mt-1 bg-[var(--brand-input-bg)]"
              role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-label={t('order.jobs_complete')}
              aria-valuenow={order.jobs_total ? Math.round((order.jobs_complete / order.jobs_total) * 100) : 0}
            >
              <div
                className="h-2 rounded-md bg-[var(--brand-primary)]"
                style={{ width: `${order.jobs_total ? (order.jobs_complete / order.jobs_total) * 100 : 0}%` }}
              />
            </div>
          </div>
        </div>

        {/* P&L */}
        <div>
          <h3 className="font-medium mb-2 text-[var(--brand-text)]">{t('order.profit_loss')}</h3>
          <div className="rounded-md p-3 space-y-1 text-sm font-mono bg-[var(--brand-content-bg)]">
            <div className="flex justify-between">
              <span className="text-[var(--brand-muted)] font-sans">{t('orders.revenue')}</span>
              <span className="font-medium text-[var(--brand-text)]">{order.revenue == null ? t('piece.not_recorded') : money(order.revenue)}</span>
            </div>
            {order.platform_fees > 0 && (
              <div className="flex justify-between text-[var(--brand-muted)]">
                <span>{t('order.platform_fees')}</span>
                <span>-{money(order.platform_fees)}</span>
              </div>
            )}
            {order.payment_fees > 0 && (
              <div className="flex justify-between text-[var(--brand-muted)]">
                <span>{t('order.payment_fees')}</span>
                <span>-{money(order.payment_fees)}</span>
              </div>
            )}
            {order.shipping_cost > 0 && (
              <div className="flex justify-between text-[var(--brand-muted)]">
                <span>{t('order.shipping_cost')}</span>
                <span>-{money(order.shipping_cost)}</span>
              </div>
            )}
            <div className="flex justify-between text-[var(--brand-muted)]">
              <span>{t('order.estimated_cost')}</span>
              <span>{typeof order.estimated_cost === 'number' && Number.isFinite(order.estimated_cost) ? money(order.estimated_cost) : t('common.unknown')}</span>
            </div>
            <div className="flex justify-between text-[var(--brand-muted)]">
              <span>{t('order.actual_cost')}</span>
              <span>{typeof order.actual_cost === 'number' && Number.isFinite(order.actual_cost) ? money(order.actual_cost) : t('spoolForm.not_measured')}</span>
            </div>
            <div className="flex justify-between font-medium pt-1 mt-1 border-t border-[var(--brand-card-border)]">
              <span className="text-[var(--brand-text)]">{t('orders.profit')}</span>
              <span>{typeof order.profit === 'number' && Number.isFinite(order.profit) ? money(order.profit) : t('spoolForm.not_measured')}</span>
            </div>
            <div className="flex justify-between text-[var(--brand-muted)]">
              <span>{t('orders.margin')}</span>
              <span>{typeof order.margin_percent === 'number' && Number.isFinite(order.margin_percent) ? `${order.margin_percent}%` : t('spoolForm.not_measured')}</span>
            </div>
            <p className="text-sm text-[var(--brand-text-secondary)]">{t('order.measured')}</p>
            {/* BOM estimates: filament + consumables per component, labeled as estimates. */}
            <div className="flex justify-between text-[var(--brand-muted)] pt-1 mt-1 border-t border-[var(--brand-card-border)]">
              <span>{t('order.estimated_cogs_bom')}</span>
              <span>{money(order.estimated_cogs)}</span>
            </div>
            <div className="flex justify-between text-[var(--brand-muted)]">
              <span>{t('order.est_profit')}</span>
              <span>{money(order.estimated_profit)}</span>
            </div>
            <div className="flex justify-between text-[var(--brand-muted)]">
              <span>{t('order.est_margin')}</span>
              <span>{typeof order.estimated_margin_percent === 'number' && Number.isFinite(order.estimated_margin_percent) ? `${order.estimated_margin_percent}%` : t('common.unknown')}</span>
            </div>
          </div>
        </div>

        {['operator','admin'].includes(getCurrentUser()?.role??'')&&<ShowFulfillment key={order.id} orderId={order.id} canEdit={canDo('orders.edit')} canShip={canDo('orders.ship')} onUpdated={onShowUpdated}/>}
        {order.tracking_number && (
          <div className="text-sm">
            <span className="text-[var(--brand-muted)]">{t('order.tracking')}</span>{' '}
            <span className="text-[var(--brand-text)]">{order.tracking_number}</span>
          </div>
        )}
      </div>
    </Modal>
  )
}

export function ShippingModal({ isOpen, order, shippingForm, setShippingForm, onClose, onSubmit, isSubmitting = false }: { isOpen: boolean; order: any; shippingForm: any; setShippingForm: (fn: any) => void; onClose: () => void; onSubmit: () => void; isSubmitting?: boolean }) {
  const { t } = useTranslation()
  if (!isOpen || !order) return null

  return (
    <Modal isOpen={isOpen} onClose={onClose} title={t('order.mark_as_shipped')} size="md" mobileSheet={false}>
      <div className="space-y-4">
        <div>
          <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('order.tracking_number')}</label>
          <input
            type="text"
            disabled={isSubmitting}
            value={shippingForm.tracking_number}
            onChange={(e) => setShippingForm(f => ({ ...f, tracking_number: e.target.value }))}
            className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm"
            placeholder={t('order.enter_tracking_number_optional')}
          />
        </div>
        <div>
          <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('order.carrier')}</label>
          <select
            disabled={isSubmitting}
            value={shippingForm.carrier}
            onChange={(e) => setShippingForm(f => ({ ...f, carrier: e.target.value }))}
            className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm"
          >
            <option value="">{t('order.select_carrier_optional')}</option>
            <option value="usps">USPS</option>
            <option value="ups">UPS</option>
            <option value="fedex">FedEx</option>
            <option value="dhl">DHL</option>
            <option value="other">{t('order.other')}</option>
          </select>
        </div>
        <div data-modal-footer className="flex justify-end gap-2 pt-2">
          <button disabled={isSubmitting} onClick={onClose} className="px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md transition-colors text-sm">{t('common.cancel')}</button>
          <button disabled={isSubmitting} onClick={onSubmit} className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md transition-colors text-sm flex items-center gap-2">
            <Truck size={14} /> {t('order.mark_shipped')}
          </button>
        </div>
      </div>
    </Modal>
  )
}

export function EditOrderModal({ isOpen, order, onClose, onSubmit, editFormData, setEditFormData, editItems, setEditItems, productList }: { isOpen: boolean; order: any; onClose: () => void; onSubmit: (e: React.FormEvent) => void; editFormData: any; setEditFormData: (fn: any) => void; editItems: any[]; setEditItems: (items: any[]) => void; productList: any[] }) {
  const { t } = useTranslation()
  if (!isOpen || !order) return null

  const unsetPlatform = !order.platform?.trim()
  const platforms = !unsetPlatform && !ORDER_PLATFORMS.includes(order.platform)
    ? [...ORDER_PLATFORMS, order.platform]
    : ORDER_PLATFORMS

  return (
    <Modal isOpen={isOpen} onClose={onClose} title={t('order.edit_title', { value: order.order_number || `#${order.id}` })} size="xl" mobileSheet={false}>
      <form onSubmit={onSubmit} className="space-y-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div>
            <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('order.order_number')}</label>
            <input type="text" value={editFormData.order_number} onChange={(e) => setEditFormData(d => ({ ...d, order_number: e.target.value }))} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" />
          </div>
          <div>
            <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('order.platform')}</label>
            <select value={editFormData.platform ?? ''} onChange={(e) => setEditFormData(d => ({ ...d, platform: e.target.value || order.platform }))} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm">
              {unsetPlatform && <option value={order.platform ?? ''}>{t('spools.unset')}</option>}
              {platforms.map(p => (
                <option key={p} value={p}>{orderPlatformLabel(p, t)}</option>
              ))}
            </select>
          </div>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div>
            <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('order.customer_name')}</label>
            <input type="text" value={editFormData.customer_name} onChange={(e) => setEditFormData(d => ({ ...d, customer_name: e.target.value }))} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" />
          </div>
          <div>
            <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('order.customer_email')}</label>
            <input type="email" value={editFormData.customer_email} onChange={(e) => setEditFormData(d => ({ ...d, customer_email: e.target.value }))} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" />
          </div>
        </div>
        <div>
          <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('order.tracking_number')}</label>
          <input type="text" value={editFormData.tracking_number} onChange={(e) => setEditFormData(d => ({ ...d, tracking_number: e.target.value }))} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" placeholder={t('order.optional')} />
        </div>
        <div className="border-t border-[var(--brand-card-border)] pt-4">
          <label className="block text-sm font-medium mb-2 text-[var(--brand-text)]">{t('order.financials')}</label>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
            <div>
              <label className="block text-xs mb-1 text-[var(--brand-muted)]">{t('orders.revenue')}</label>
              <input type="number" step="0.01" value={editFormData.revenue} onChange={(e) => setEditFormData(d => ({ ...d, revenue: e.target.value }))} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" />
            </div>
            <div>
              <label className="block text-xs mb-1 text-[var(--brand-muted)]">{t('order.platform_fees')}</label>
              <input type="number" step="0.01" value={editFormData.platform_fees} onChange={(e) => setEditFormData(d => ({ ...d, platform_fees: e.target.value }))} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" />
            </div>
            <div>
              <label className="block text-xs mb-1 text-[var(--brand-muted)]">{t('order.payment_fees')}</label>
              <input type="number" step="0.01" value={editFormData.payment_fees} onChange={(e) => setEditFormData(d => ({ ...d, payment_fees: e.target.value }))} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" />
            </div>
            <div>
              <label className="block text-xs mb-1 text-[var(--brand-muted)]">{t('order.shipping_charged')}</label>
              <input type="number" step="0.01" value={editFormData.shipping_charged} onChange={(e) => setEditFormData(d => ({ ...d, shipping_charged: e.target.value }))} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" />
            </div>
          </div>
        </div>
        <div>
          <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('common.notes')}</label>
          <textarea value={editFormData.notes} onChange={(e) => setEditFormData(d => ({ ...d, notes: e.target.value }))} className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm" rows={2} />
        </div>

        {/* Line Items */}
        <div className="border-t border-[var(--brand-card-border)] pt-4">
          <div className="flex justify-between items-center mb-2">
            <label className="block text-sm font-medium text-[var(--brand-text)]">{t('order.line_items')}</label>
            <button type="button" onClick={() => setEditItems([...editItems, { product_id: '', quantity: 1, unit_price: '' }])} className="text-xs text-[var(--brand-primary)] hover:text-[var(--brand-primary)] flex items-center gap-1">
              <Plus size={14} /> {t('order.add_item')}
            </button>
          </div>
          {editItems.length === 0 ? (
            <p className="text-sm text-[var(--brand-muted)]">{t('order.no_line_items')}</p>
          ) : (
            <div className="space-y-2">
              {editItems.map((item, i) => (
                <div key={item.id || `new-${i}`} className="flex flex-col sm:flex-row gap-2 items-stretch sm:items-center">
                  <select
                    value={item.product_id}
                    onChange={(e) => {
                      const updated = [...editItems]
                      updated[i].product_id = e.target.value
                      if (e.target.value) {
                        const product = productList.find(p => p.id === parseInt(e.target.value))
                        updated[i].unit_price = product?.price ?? ''
                      }
                      setEditItems(updated)
                    }}
                    className="flex-1 rounded-md px-2 py-1.5 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]"
                    disabled={!!item.id}
                  >
                    <option value="">{t('order.select_product')}</option>
                    {productList.map(p => (
                      <option key={p.id} value={p.id}>{p.name} {p.sku ? `(${p.sku})` : ''}</option>
                    ))}
                  </select>
                  <div className="flex gap-2">
                    <input
                      type="number"
                      min="1"
                      value={item.quantity}
                      onChange={(e) => { const updated = [...editItems]; updated[i].quantity = e.target.value; setEditItems(updated) }}
                      className="w-16 rounded-md px-2 py-1.5 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]"
                      placeholder={t('order.qty')}
                    />
                    <input
                      type="number"
                      step="0.01"
                      value={item.unit_price}
                      onChange={(e) => { const updated = [...editItems]; updated[i].unit_price = e.target.value; setEditItems(updated) }}
                      className="w-24 rounded-md px-2 py-1.5 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]"
                      placeholder={t('models.price')}
                    />
                    <button
                      type="button"
                      onClick={() => setEditItems(editItems.filter((_, j) => j !== i))}
                      className="p-2 text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/30 rounded-md transition-colors"
                    >
                      <span className="sr-only">{t('order.remove_item')}</span>&times;
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div data-modal-footer className="flex justify-end gap-2 pt-4 border-t border-[var(--brand-card-border)]">
          <button type="button" onClick={onClose} className="px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md transition-colors text-sm">{t('common.cancel')}</button>
          <button type="submit" className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md transition-colors text-sm">{t('filamentForm.save')}</button>
        </div>
      </form>
    </Modal>
  )
}
