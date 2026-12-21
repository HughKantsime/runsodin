import { useTranslation } from '../../contexts/I18nContext'
import { useMoney } from '../../contexts/DisplayCurrency'
import PageState from '../../components/ui/PageState'
import ShopifyOrders from '../../components/orders/ShopifyOrders'
import ShowCommitments from '../../components/orders/ShowCommitments'
import {getCurrentUser} from '../../permissions'
import { useState, useEffect, useRef } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import type { Order } from '../../types'
import { useNewItemShortcut } from '../../hooks/useNewItemShortcut'
import { orders, products, orderInvoice } from '../../api'
import { ShoppingCart, Plus, RefreshCw, Clock, TrendingUp, Package, Truck, DollarSign } from 'lucide-react'
import { canDo } from '../../permissions'
import toast from 'react-hot-toast'
import ConfirmModal from '../../components/shared/ConfirmModal'
import { CreateOrderModal, OrderDetailModal, ShippingModal, EditOrderModal } from '../../components/orders/OrderModals'
import OrderTable from '../../components/orders/OrderTable'
import { PageHeader, Button, SearchInput, StatCard, EmptyState } from '../../components/ui'
import { ORDER_STATUSES, isOrderInProduction, orderStatusLabel } from '../../utils/orderLabels'

const STATUS_CLASSES = {
  pending: 'bg-status-pending/20 text-status-pending',
  in_progress: 'bg-status-printing/20 text-status-printing',
  partial: 'bg-[var(--status-warning)]/20 text-[var(--status-warning)]',
  fulfilled: 'bg-status-completed/20 text-status-completed',
  shipped: 'bg-status-completed/20 text-status-completed',
  cancelled: 'bg-status-failed/20 text-status-failed',
}

const EMPTY_ORDER_FORM = { order_number: '', platform: 'etsy', customer_name: '', customer_email: '', revenue: '', platform_fees: '', payment_fees: '', shipping_charged: '', shipping_cost: '', notes: '' }

const optionalAmount = (value) => {
  if (value == null || String(value).trim() === '') return null
  const amount = Number(value)
  if (!Number.isFinite(amount)) throw new Error('Enter a finite amount')
  return amount
}

function OrderStatsBar({ orders: ordersList }) {
  const { t } = useTranslation()
  const money = useMoney()
  if (!ordersList.length) return null
  // Revenue counts only live orders: cancelled orders earned nothing (same basis as Average Margin).
  const revenueOrders = ordersList.filter(order => order.status !== 'cancelled')
  const knownRevenue = revenueOrders.every(order => typeof order.revenue === 'number' && Number.isFinite(order.revenue))
  const revenueTotal = knownRevenue ? revenueOrders.reduce((sum, order) => sum + order.revenue, 0) : null
  // Revenue-weighted estimate: sum of BOM-estimated profit over sum of revenue, for
  // non-cancelled orders whose revenue and estimate are both known.
  const finite = (value) => typeof value === 'number' && Number.isFinite(value)
  const marginEligible = ordersList.filter(order => order.status !== 'cancelled')
  const marginKnown = marginEligible.filter(order => finite(order.revenue) && order.revenue > 0 && finite(order.estimated_profit))
  const weightedRevenue = marginKnown.reduce((sum, order) => sum + order.revenue, 0)
  const weightedProfit = marginKnown.reduce((sum, order) => sum + order.estimated_profit, 0)
  const weightedMargin = marginKnown.length && Number.isFinite(weightedRevenue) && Number.isFinite(weightedProfit) && weightedRevenue > 0
    ? (weightedProfit / weightedRevenue) * 100 : null
  const averageMargin = weightedMargin != null && Number.isFinite(weightedMargin) ? `${weightedMargin.toFixed(1)}%` : t('common.unknown')
  const marginSubtitle = t('order.weighted', { known: marginKnown.length, count: marginEligible.length })
  const revenue = revenueTotal != null && Number.isFinite(revenueTotal) ? money(revenueTotal) : t('common.unknown')
  return (
    <div className={t.locale === 'en' ? 'grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2 md:gap-3 mb-6'
      : 'grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2 md:gap-3 mb-6 [overflow-wrap:anywhere]'}>
      <StatCard label={t('order.total_orders')} value={ordersList.length} icon={Package} color="default" />
      <StatCard label={t('orders.pending')} value={ordersList.filter(o => o.status === 'pending').length} icon={Clock} color="amber" />
      <StatCard label={t('orders.in_progress')} value={ordersList.filter(o => isOrderInProduction(o.status)).length} icon={TrendingUp} color="blue" />
      <StatCard label={t('orders.fulfilled')} value={ordersList.filter(o => o.status === 'fulfilled').length} icon={Package} color="green" />
      <StatCard label={t('orders.shipped')} value={ordersList.filter(o => o.status === 'shipped').length} icon={Truck} color="purple" />
      <StatCard label={t('orders.revenue')} value={revenue} icon={DollarSign} color="green" />
      <StatCard label={t('order.average_margin')} value={averageMargin} subtitle={marginSubtitle} icon={TrendingUp} color="default" />
    </div>
  )
}

export default function Orders() {
  const { t } = useTranslation()
  const [orderList, setOrderList] = useState([])
  const [productList, setProductList] = useState([])
  const [loading, setLoading] = useState(true)
  const [statusFilter, setStatusFilter] = useState('')
  const [showModal, setShowModal] = useState(false)
  const client = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const detailId = Number(searchParams.get('order')) || null
  const setDetailId = (id: number | null) => {
    const next = new URLSearchParams(searchParams)
    if (id === null) next.delete('order')
    else next.set('order', String(id))
    setSearchParams(next, { replace: true })
  }
  const { data: selectedOrder } = useQuery({
    queryKey: ['orders', detailId],
    queryFn: () => orders.get(detailId!),
    enabled: detailId !== null,
    staleTime: Infinity,
  })
  const cacheOrder = (order: Order) => client.setQueryData(['orders', order.id], order)
  const [formData, setFormData] = useState(EMPTY_ORDER_FORM)
  const [items, setItems] = useState([])
  const [editingOrder, setEditingOrder] = useState(null)
  const editRequest = useRef(0)
  const closeEdit = () => { editRequest.current += 1; setEditingOrder(null) }
  useEffect(() => () => { editRequest.current += 1 }, [])
  const [editFormData, setEditFormData] = useState<Partial<Record<'customer_name' | 'customer_email' | 'order_number' | 'notes' | 'tracking_number', string> & { platform: string | null } & Record<'revenue' | 'platform_fees' | 'payment_fees' | 'shipping_charged', string | number>>>({})
  const [editItems, setEditItems] = useState([])
  const [searchQuery, setSearchQuery] = useState('')
  const [confirmAction, setConfirmAction] = useState(null)
  const [shippingOrder, setShippingOrder] = useState(null)
  const [shippingPending, setShippingPending] = useState(false)
  const shippingInFlight = useRef(false)
  const closeShipping = () => { if (!shippingInFlight.current) setShippingOrder(null) }
  const [shippingForm, setShippingForm] = useState({ tracking_number: '', carrier: '' })
  const [allOrders, setAllOrders] = useState([])

  useEffect(() => {
    loadData()
  }, [statusFilter])

  const loadData = async (committedShipment = null) => {
    try {
      const [ords, prods, all] = await Promise.all([orders.list(statusFilter || null), products.list(), statusFilter ? orders.list(null) : null])
      const preserveShipment = rows => rows.map(row => row.id === committedShipment?.id
        ? { ...row, status: committedShipment.status, tracking_number: committedShipment.tracking_number, shipped_date: committedShipment.shipped_date }
        : row)
      setOrderList(preserveShipment(ords).filter(row => !statusFilter || row.status === statusFilter)); setProductList(prods); setAllOrders(preserveShipment(statusFilter ? all : ords))
      return true
    } catch (err: any) { console.error('Failed to load:', err) }
    finally { setLoading(false) }
    return false
  }

  const openCreateModal = () => { setFormData(EMPTY_ORDER_FORM); setItems([]); setShowModal(true) }
  useNewItemShortcut('/orders', openCreateModal, canDo('orders.create'))

  const openDetailModal = async (order) => {
    try {
      const full = await orders.get(order.id)
      cacheOrder(full)
      setDetailId(full.id)
    } catch (err: any) {
      console.error('Failed to load order:', err)
    }
  }

  const handleSubmit = async (e) => {
    e.preventDefault()
    try {
      const data = {
        order_number: formData.order_number || null,
        platform: formData.platform,
        customer_name: formData.customer_name || null,
        customer_email: formData.customer_email || null,
        revenue: optionalAmount(formData.revenue),
        platform_fees: optionalAmount(formData.platform_fees),
        payment_fees: optionalAmount(formData.payment_fees),
        shipping_charged: optionalAmount(formData.shipping_charged),
        shipping_cost: optionalAmount(formData.shipping_cost),
        notes: formData.notes || null,
        items: items.filter(i => i.product_id).map(i => ({
          product_id: parseInt(i.product_id),
          quantity: parseInt(i.quantity) || 1,
          unit_price: optionalAmount(i.unit_price)
        }))
      }
      await orders.create(data)
      setShowModal(false)
      toast.success(t('order.order_created'))
      loadData()
    } catch (err: any) {
      console.error('Failed to create order:', err)
      toast.error(t('order.failed_to_create_order'))
    }
  }

  const openEditModal = async (order) => {
    const request = ++editRequest.current
    try {
      // The list is a summary. Load all editable fields before permitting a save.
      const full = await orders.get(order.id)
      if (request !== editRequest.current) return
      setEditFormData({
        customer_name: full.customer_name ?? '',
        customer_email: full.customer_email ?? '',
        platform: full.platform,
        order_number: full.order_number ?? '',
        notes: full.notes ?? '',
        tracking_number: full.tracking_number ?? '',
        revenue: full.revenue ?? '',
        platform_fees: full.platform_fees ?? '',
        payment_fees: full.payment_fees ?? '',
        shipping_charged: full.shipping_charged ?? '',
      })
      setEditItems((full.items || []).map(i => ({
        id: i.id,
        product_id: String(i.product_id),
        quantity: i.quantity,
        unit_price: i.unit_price ?? ''
      })))
      setEditingOrder(full)
    } catch {
      if (request !== editRequest.current) return
      toast.error(t('order.could_not_load_order_for'))
    }
  }

  const handleEditSubmit = async (e) => {
    e.preventDefault()
    try {
      await orders.update(editingOrder.id, {
        customer_name: editFormData.customer_name || null,
        customer_email: editFormData.customer_email || null,
        platform: editFormData.platform,
        order_number: editFormData.order_number || null,
        notes: editFormData.notes || null,
        tracking_number: editFormData.tracking_number || null,
        revenue: optionalAmount(editFormData.revenue),
        platform_fees: optionalAmount(editFormData.platform_fees),
        payment_fees: optionalAmount(editFormData.payment_fees),
        shipping_charged: optionalAmount(editFormData.shipping_charged),
      })
      // Sync line items
      const full = await orders.get(editingOrder.id)
      const existingIds = new Set((full.items || []).map(i => i.id))
      for (const item of editItems) {
        if (item.id && existingIds.has(item.id)) {
          await orders.updateItem(editingOrder.id, item.id, {
            quantity: parseInt(item.quantity) || 1,
            unit_price: optionalAmount(item.unit_price)
          })
        } else if (!item.id && item.product_id) {
          await orders.addItem(editingOrder.id, {
            product_id: parseInt(item.product_id),
            quantity: parseInt(item.quantity) || 1,
            unit_price: optionalAmount(item.unit_price)
          })
        }
      }
      // Remove deleted items
      const editIds = new Set(editItems.filter(i => i.id).map(i => i.id))
      for (const item of full.items || []) {
        if (!editIds.has(item.id)) {
          await orders.removeItem(editingOrder.id, item.id)
        }
      }
      setEditingOrder(null)
      toast.success(t('order.order_updated'))
      loadData()
    } catch (err: any) {
      console.error('Failed to update order:', err)
      toast.error(t('order.failed_to_update_order'))
    }
  }

  const handleDelete = (id) => setConfirmAction({ deleting: true, title: t('order.delete_order'), message: t('order.deletion'), onConfirm: async () => { try { await orders.delete(id); toast.success(t('order.order_deleted')); loadData() } catch { toast.error(t('order.failed_to_delete_order')) } setConfirmAction(null) } })

  const handleSchedule = async (id) => { try { const r = await orders.schedule(id); toast.success(t('order.jobs', { count: r.jobs_created })); loadData(); if (selectedOrder?.id === id) { const full = await orders.get(id); cacheOrder(full) } } catch { toast.error(t('order.failed_to_schedule_order')) } }

  const handleConfirmProduction = async (itemId: number, quantity: number) => {
    const orderId = selectedOrder.id
    try {
      const updated = await orders.confirmProduction(orderId, itemId, quantity)
      cacheOrder(updated)
      toast.success(t('order.production_quantity_confirmed'))
      await loadData()
    } catch (error: any) {
      toast.error(error?.message || t('order.failed_to_confirm_production'))
      throw error
    }
  }

  const handleShip = (order) => { if (shippingInFlight.current) return; setShippingForm({ tracking_number: order.tracking_number || '', carrier: '' }); setShippingOrder(order) }

  const submitShipping = async () => {
    if (!shippingOrder || shippingInFlight.current) return
    shippingInFlight.current = true
    setShippingPending(true)
    const orderId = shippingOrder.id
    let shipped = false
    try {
      const committed = await orders.ship(orderId, { tracking_number: shippingForm.tracking_number || null })
      shipped = true
      setOrderList(current => current.map(row => row.id === orderId ? { ...row, ...committed } : row).filter(row => !statusFilter || row.status === statusFilter))
      setAllOrders(current => current.map(row => row.id === orderId ? { ...row, ...committed } : row))
      client.setQueryData<Order>(['orders', orderId], current => current && { ...current, ...committed })
      toast.success(t('order.order_marked_as_shipped'))
      setShippingOrder(current => current?.id === orderId ? null : current)
      if (!await loadData(committed)) throw new Error('Shipment refresh failed')
      if (selectedOrder?.id === orderId) {
        const full = await orders.get(orderId)
        cacheOrder({ ...full, status: committed.status, tracking_number: committed.tracking_number, shipped_date: committed.shipped_date })
      }
    } catch {
      toast.error(shipped ? t('order.order_shipped_but_details_could') : t('order.failed_to_mark_as_shipped'))
    } finally {
      shippingInFlight.current = false
      setShippingPending(false)
    }
  }

  const handleCancel = (order) => setConfirmAction({ title: t('order.cancel_order'), message: t('order.cancel_question', { value: order.order_number || '#' + order.id }), onConfirm: async () => { try { await orders.update(order.id, { status: 'cancelled' }); toast.success(t('order.order_cancelled')); loadData(); if (selectedOrder?.id === order.id) { const full = await orders.get(order.id); cacheOrder(full) } } catch { toast.error(t('order.failed_to_cancel_order')) } setConfirmAction(null) } })

  const handleDownloadInvoice = async (order) => { try { await orderInvoice(order.id, order.order_number) } catch { toast.error(t('order.failed_to_download_invoice')) } }

  const filteredOrders = searchQuery.trim()
    ? orderList.filter(o => {
        const q = searchQuery.toLowerCase()
        return (o.order_number || '').toLowerCase().includes(q) ||
               (o.customer_name || '').toLowerCase().includes(q)
      })
    : orderList

  if (loading) return <PageState kind="loading" className="flex items-center justify-center py-12 text-[var(--brand-muted)] gap-2"><RefreshCw size={16} className="animate-spin" />{t('common.loading')}</PageState>

  return (
    <div className="p-4 md:p-6">
      <PageHeader helpLabel={t('order.help')} icon={ShoppingCart} title={t('nav.orders')}>
        <select aria-label={t('order.filter_by_status')}
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] text-sm"
        >
          <option value="">{t('order.all_statuses')}</option>
          {ORDER_STATUSES.map(status => (
            <option key={status} value={status}>{orderStatusLabel(status, t)}</option>
          ))}
        </select>
        {canDo('orders.create') && (
          <Button variant="primary" icon={Plus} onClick={openCreateModal}>
            {t('orders.new')}
          </Button>
        )}
      </PageHeader>

      {/* Search */}
      <div className="mb-4">
        <SearchInput
          clearLabel={t('common.clear_search')}
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          placeholder={t('order.search_by_order_number_or')}
        />
      </div>

      <OrderStatsBar orders={allOrders} />
      <ShopifyOrders products={productList} onImported={() => void loadData()} />
      {['operator','admin'].includes(getCurrentUser()?.role??'')&&<ShowCommitments onOpen={id=>void openDetailModal({id})}/>}

      {filteredOrders.length === 0 ? (
        <EmptyState
          icon={ShoppingCart}
          title={t('order.no_orders_yet')}
          description={t('order.create_your_first_order_to')}
        >
          {canDo('orders.create') && (
            <Button variant="primary" icon={Plus} onClick={openCreateModal}>
              {t('orders.new')}
            </Button>
          )}
        </EmptyState>
      ) : (
      <OrderTable
          orders={filteredOrders}
          STATUS_CLASSES={STATUS_CLASSES}
          onDetail={openDetailModal}
          onEdit={openEditModal}
          onSchedule={handleSchedule}
          onShip={handleShip}
          onCancel={handleCancel}
          onDelete={handleDelete}
        />
      )}

      <CreateOrderModal
        isOpen={showModal}
        onClose={() => setShowModal(false)}
        onSubmit={handleSubmit}
        formData={formData}
        setFormData={setFormData}
        items={items}
        setItems={setItems}
        productList={productList}
      />

      <OrderDetailModal
        isOpen={detailId !== null}
        order={selectedOrder}
        onClose={() => setDetailId(null)}
        onSchedule={handleSchedule}
        onShip={handleShip}
        onCancel={handleCancel}
        onDownloadInvoice={handleDownloadInvoice}
        onConfirmProduction={handleConfirmProduction}
        onJobsUpdated={loadData}
        onShowUpdated={async (id, fresh) => { cacheOrder(fresh ?? await orders.get(id)); await loadData() }}
        STATUS_CLASSES={STATUS_CLASSES}
        canDo={canDo}
      />

      <ShippingModal
        isOpen={!!shippingOrder}
        order={shippingOrder}
        shippingForm={shippingForm}
        setShippingForm={setShippingForm}
        onClose={closeShipping}
        isSubmitting={shippingPending}
        onSubmit={submitShipping}
      />

      <EditOrderModal
        isOpen={!!editingOrder}
        order={editingOrder}
        onClose={closeEdit}
        onSubmit={handleEditSubmit}
        editFormData={editFormData}
        setEditFormData={setEditFormData}
        editItems={editItems}
        setEditItems={setEditItems}
        productList={productList}
      />

      <ConfirmModal
        open={!!confirmAction}
        title={confirmAction?.title || ''}
        message={confirmAction?.message || ''}
        cancelText={!confirmAction?.deleting && (t.locale === 'es' || t.locale === 'it') ? t('common.back') : t('common.cancel')}
        confirmText={confirmAction?.deleting ? t('common.delete') : t('common.confirm')}
        onConfirm={() => confirmAction?.onConfirm()}
        onCancel={() => setConfirmAction(null)}
      />
    </div>
  )
}
