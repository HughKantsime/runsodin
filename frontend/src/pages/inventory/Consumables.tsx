import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import { useMoney } from '../../contexts/DisplayCurrency'
import PageState from '../../components/ui/PageState'
import Table from '../../components/ui/Table'
import MaterialPurchases from '../../components/orders/MaterialPurchases'
import { useState, useRef } from 'react'
import { useNewItemShortcut } from '../../hooks/useNewItemShortcut'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Plus, Package, Trash2, Pencil, X, AlertTriangle, ArrowUpDown } from 'lucide-react'
import clsx from 'clsx'
import toast from 'react-hot-toast'
import { consumables } from '../../api'
import { canDo } from '../../permissions'
import ConfirmModal from '../../components/shared/ConfirmModal'
import { EmptyState } from '../../components/ui'
import { DialogSurface } from '../../components/ui'

const UNIT_OPTIONS = ['piece', 'gram', 'ml', 'meter', 'pack', 'box', 'sheet']

function unitLabel(unit: string, t: Translate, count = 1) {
  switch (unit) {
    case 'piece': return t('supply.piece', { count })
    case 'gram': return t('supply.gram', { count })
    case 'ml': return t('supply.ml', { count })
    case 'meter': return t('supply.meter', { count })
    case 'pack': return t('supply.pack', { count })
    case 'box': return t('supply.box', { count })
    case 'sheet': return t('supply.sheet', { count })
    default: return t.locale === 'en' && count !== 1 ? `${unit}s` : unit
  }
}

export default function Consumables() {
  const { t, formatLocale } = useTranslation()
  const money = useMoney(formatLocale)
  const quantity = (value: number | string | null) => value == null ? '' : formatLocale
    ? Number(value).toLocaleString(formatLocale, { maximumFractionDigits: 20 }) : value
  const queryClient = useQueryClient()
  const [showModal, setShowModal] = useState(false)
  const [showAdjustModal, setShowAdjustModal] = useState(null)
  const [editingItem, setEditingItem] = useState(null)
  const [searchText, setSearchText] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [formData, setFormData] = useState({
    name: '', sku: '', unit: 'piece', cost_per_unit: '', current_stock: '',
    min_stock: '', vendor: '', notes: '', status: 'active'
  })
  const [adjustData, setAdjustData] = useState({ quantity: '', type: 'restock' as 'restock' | 'deduct', notes: '' })
  const [confirmDelete, setConfirmDelete] = useState(null)
  const [confirmLargeAdjust, setConfirmLargeAdjust] = useState(false)
  const adjusting = useRef(false)

  const { data: items = [], isLoading } = useQuery({
    queryKey: ['consumables', statusFilter],
    queryFn: () => consumables.list(statusFilter || undefined),
  })

  const mutErr = (label: string) => (err: any) =>
    toast.error(t('supply.error', { action: label, message: err?.message || t('common.unknown_error') }))

  const createMutation = useMutation({
    mutationFn: (data: Parameters<typeof consumables.create>[0]) => consumables.create(data),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['consumables'] }); handleCloseModal() },
    onError: mutErr(t('supply.create_failed')),
  })

  const updateMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Parameters<typeof consumables.update>[1] }) => consumables.update(id, data),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['consumables'] }); handleCloseModal() },
    onError: mutErr(t('supply.update_failed')),
  })

  const deleteMutation = useMutation({
    mutationFn: (id: Parameters<typeof consumables.delete>[0]) => consumables.delete(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['consumables'] }),
    onError: mutErr(t('supply.delete_failed')),
  })

  const adjustMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Parameters<typeof consumables.adjust>[1] }) => consumables.adjust(id, data),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['consumables'] }); setShowAdjustModal(null) },
    onError: mutErr(t('supply.adjust_failed')),
    onSettled: () => { adjusting.current = false },
  })

  const handleCloseModal = () => {
    setShowModal(false)
    setEditingItem(null)
    setFormData({ name: '', sku: '', unit: 'piece', cost_per_unit: '', current_stock: '', min_stock: '', vendor: '', notes: '', status: 'active' })
  }

  useNewItemShortcut('/consumables', () => { handleCloseModal(); setShowModal(true) }, canDo('models.create'))

  const handleEdit = (item) => {
    setEditingItem(item)
    setFormData({
      name: item.name, sku: item.sku || '', unit: item.unit || 'piece',
      cost_per_unit: item.cost_per_unit ?? '', current_stock: item.current_stock || '',
      min_stock: item.min_stock || '', vendor: item.vendor || '', notes: item.notes || '',
      status: item.status || 'active'
    })
    setShowModal(true)
  }

  const handleSubmit = (e) => {
    e.preventDefault()
    const payload = {
      ...formData,
      cost_per_unit: editingItem && formData.cost_per_unit === '' ? null : parseFloat(formData.cost_per_unit) || 0,
      current_stock: parseFloat(formData.current_stock) || 0,
      min_stock: parseFloat(formData.min_stock) || 0,
    }
    if (editingItem) {
      updateMutation.mutate({ id: editingItem.id, data: payload })
    } else {
      createMutation.mutate(payload)
    }
  }

  const LARGE_ADJUST_THRESHOLD = 100

  const handleAdjust = (e) => {
    e.preventDefault()
    if (adjusting.current) return
    const qty = parseFloat(adjustData.quantity)
    if (qty >= LARGE_ADJUST_THRESHOLD && !confirmLargeAdjust) {
      setConfirmLargeAdjust(true)
      return
    }
    setConfirmLargeAdjust(false)
    adjusting.current = true
    adjustMutation.mutate({
      id: showAdjustModal.id,
      data: { quantity: qty, type: adjustData.type, notes: adjustData.notes }
    })
  }

  const filtered = items.filter(i =>
    (!searchText || i.name.toLowerCase().includes(searchText.toLowerCase()) || (i.sku && i.sku.toLowerCase().includes(searchText.toLowerCase())))
  )

  const lowStockCount = items.filter(i => i.is_low_stock).length

  return (
    <div className="p-4 md:p-6 max-w-7xl mx-auto">
      {canDo('products.edit')&&<MaterialPurchases legacy={items} onChanged={()=>{void queryClient.invalidateQueries({queryKey:['consumables']})}}/>}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 mb-6">
        <div>
          <div className="flex items-center gap-3">
            <Package className="text-[var(--brand-primary)]" size={24} />
            <div>
              <h1 className="text-xl md:text-2xl font-display font-bold">{t('nav.consumables')}</h1>
              <p className="text-[var(--brand-text-muted)] text-sm mt-1">{t('supply.intro')}</p>
              <p className="text-[var(--brand-text-muted)] text-sm mt-1">{t('supply.receipts')}</p>
            </div>
          </div>
        </div>
        {/* Consumables share models.* permissions — no separate consumables RBAC tier */}
        {canDo('models.create') && (
          <button onClick={() => setShowModal(true)} className="flex items-center gap-2 px-4 py-2 bg-[var(--brand-primary)] text-white rounded-md hover:opacity-90 transition-colors">
            <Plus size={18} /> {t('supply.add')}
          </button>
        )}
      </div>

      {/* Summary cards */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-6 [overflow-wrap:anywhere]">
        <div className="rounded-md p-4 border border-[var(--brand-card-border)]" style={{ background: 'var(--brand-card-bg)' }}>
          <div className="text-2xl font-bold text-[var(--brand-text-primary)]">{quantity(items.length)}</div>
          <div className="text-xs text-[var(--brand-text-muted)]">{t('supply.total')}</div>
        </div>
        <div className="rounded-md p-4 border border-[var(--brand-card-border)]" style={{ background: 'var(--brand-card-bg)' }}>
          <div className="text-2xl font-bold text-yellow-400">{quantity(lowStockCount)}</div>
          <div className="text-xs text-[var(--brand-text-muted)]">{t('supply.low')}</div>
        </div>
        <div className="rounded-md p-4 border border-[var(--brand-card-border)]" style={{ background: 'var(--brand-card-bg)' }}>
          <div className="text-2xl font-bold text-[var(--brand-text-primary)]">
            {quantity(items.filter(i => i.status === 'active').length)}
          </div>
          <div className="text-xs text-[var(--brand-text-muted)]">{t('supply.active')}</div>
        </div>
        <div className="rounded-md p-4 border border-[var(--brand-card-border)]" style={{ background: 'var(--brand-card-bg)' }}>
          <div className="text-2xl font-bold text-[var(--brand-text-primary)]">
            {money(items.reduce((sum, i) => sum + (i.cost_per_unit || 0) * (i.current_stock || 0), 0))}
          </div>
          <div className="text-xs text-[var(--brand-text-muted)]">{t('supply.value')}</div>
        </div>
      </div>

      {/* Filters */}
      <div className="flex flex-wrap gap-3 mb-4">
        <input aria-label={t('supply.search')}
          type="text" placeholder={t('supply.placeholder')} value={searchText}
          onChange={e => setSearchText(e.target.value)}
          className="px-3 py-2 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md text-sm w-64 text-[var(--brand-text-primary)]"
        />
        <select aria-label={t('order.filter_by_status')} value={statusFilter} onChange={e => setStatusFilter(e.target.value)}
          className="px-3 py-2 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md text-sm text-[var(--brand-text-primary)]">
          <option value="">{t('common.all_status')}</option>
          <option value="active">{t('supply.active')}</option>
          <option value="depleted">{t('supply.depleted')}</option>
          <option value="discontinued">{t('supply.discontinued')}</option>
        </select>
      </div>

      {/* Table */}
      {isLoading ? (
        <PageState kind="loading" className="text-center py-12 text-[var(--brand-text-muted)]">{t('common.loading')}</PageState>
      ) : filtered.length === 0 ? (
        <div className="rounded-md border border-[var(--brand-card-border)]" style={{ background: 'var(--brand-card-bg)' }}>
          <EmptyState
            icon={Package}
            title={items.length === 0 ? t('supply.empty') : t('supply.no_match')}
            description={items.length === 0 ? t('supply.start') : undefined}
          />
        </div>
      ) : (
        <div tabIndex={0} role="region" aria-label={t('nav.consumables')} className="overflow-x-auto rounded-md border border-[var(--brand-card-border)]">
          <Table className="w-full text-sm">
            <thead>
              <tr style={{ background: 'var(--brand-card-bg)' }}>
                <th scope="col" className="text-left p-3 text-[var(--brand-text-muted)] font-medium">{t('common.name')}</th>
                <th scope="col" className="text-left p-3 text-[var(--brand-text-muted)] font-medium hidden md:table-cell">SKU</th>
                <th scope="col" className="text-left p-3 text-[var(--brand-text-muted)] font-medium">{t('filament.stock')}</th>
                <th scope="col" className="text-left p-3 text-[var(--brand-text-muted)] font-medium hidden md:table-cell">{t('supply.unit')}</th>
                <th scope="col" className="text-left p-3 text-[var(--brand-text-muted)] font-medium hidden md:table-cell">{t('supply.cost')}</th>
                <th scope="col" className="text-left p-3 text-[var(--brand-text-muted)] font-medium hidden lg:table-cell">{t('spoolForm.vendor')}</th>
                <th scope="col" className="text-right p-3 text-[var(--brand-text-muted)] font-medium">{t('common.actions')}</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map(item => (
                <tr key={item.id} className="border-t border-[var(--brand-card-border)] hover:bg-[var(--brand-input-bg)]/30 transition-colors">
                  <td className="p-3">
                    <div className="flex items-center gap-2">
                      {item.is_low_stock && <AlertTriangle size={14} className="text-yellow-400 shrink-0" />}
                      <span>{item.name}</span>
                      {item.managed_material&&<span className="text-xs text-[var(--brand-text-muted)]">{t('supply.managed')}</span>}
                    </div>
                  </td>
                  <td className="p-3 text-[var(--brand-text-muted)] hidden md:table-cell">{item.sku || '—'}</td>
                  <td className="p-3">
                    <span className={clsx('font-medium', item.is_low_stock ? 'text-yellow-400' : 'text-[var(--brand-text-primary)]')}>
                      {quantity(item.current_stock)}
                    </span>
                    {item.min_stock > 0 && <span className="text-[var(--brand-text-muted)] text-xs ml-1">{t('supply.min', { value: quantity(item.min_stock) })}</span>}
                  </td>
                  <td className="p-3 text-[var(--brand-text-muted)] hidden md:table-cell">{unitLabel(item.unit, t)}</td>
                  <td className="p-3 text-[var(--brand-text-muted)] hidden md:table-cell">{item.cost_per_unit != null ? money(item.cost_per_unit) : '—'}</td>
                  <td className="p-3 text-[var(--brand-text-muted)] hidden lg:table-cell">{item.vendor || '—'}</td>
                  <td className="p-3 text-right">
                    <div className="flex items-center justify-end gap-1">
                      {!item.managed_material && canDo('models.edit') && (
                      <button onClick={() => { setShowAdjustModal(item); setAdjustData({ quantity: '', type: 'restock' as 'restock' | 'deduct', notes: '' }) }}
                        className="p-1.5 text-[var(--brand-text-muted)] hover:bg-[var(--brand-card-border)] rounded-md" title={t('supply.adjust_stock')}>
                        <ArrowUpDown size={14} />
                      </button>
                      )}
                      {!item.managed_material && canDo('models.edit') && (
                        <button onClick={() => handleEdit(item)} className="p-1.5 text-[var(--brand-text-muted)] hover:bg-[var(--brand-card-border)] rounded-md" title={t('common.edit')}>
                          <Pencil size={14} />
                        </button>
                      )}
                      {!item.managed_material && canDo('models.delete') && (
                        <button onClick={() => setConfirmDelete(item)}
                          className="p-1.5 text-[var(--brand-text-muted)] hover:text-red-400 hover:bg-red-900/50 rounded-md" title={t('common.delete')}>
                          <Trash2 size={14} />
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        </div>
      )}

      {/* Create/Edit Modal */}
      {showModal && (
        <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4">
          <DialogSurface role="dialog" aria-modal="true" aria-labelledby="consumable-modal-title" className="rounded-md p-6 w-full max-w-md border border-[var(--brand-card-border)]" style={{ background: 'var(--brand-content-bg)' }}>
            <div className="flex items-center justify-between mb-4">
              <h3 id="consumable-modal-title" className="text-lg font-semibold">
                {editingItem ? t('supply.edit') : t('supply.add')}
              </h3>
              <button onClick={handleCloseModal} aria-label={editingItem ? t('supply.close_edit') : t('supply.close_add')} className="text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)]"><X size={20} aria-hidden="true" /></button>
            </div>
            <form onSubmit={handleSubmit} className="space-y-3">
              <div>
                <label className="text-xs text-[var(--brand-text-muted)]">{t('product.name')}</label>
                <input type="text" required value={formData.name} onChange={e => setFormData(f => ({ ...f, name: e.target.value }))}
                  className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="text-xs text-[var(--brand-text-muted)]">SKU</label>
                  <input type="text" value={formData.sku} onChange={e => setFormData(f => ({ ...f, sku: e.target.value }))}
                    className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
                </div>
                <div>
                  <label className="text-xs text-[var(--brand-text-muted)]">{t('supply.unit')}</label>
                  <select value={formData.unit} onChange={e => setFormData(f => ({ ...f, unit: e.target.value }))}
                    className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
                    {UNIT_OPTIONS.map(u => <option key={u} value={u}>{unitLabel(u, t)}</option>)}
                  </select>
                </div>
              </div>
              <div className="grid grid-cols-3 gap-3">
                <div>
                  <label className="text-xs text-[var(--brand-text-muted)]">{t('supply.cost')}</label>
                  <input type="number" step="0.01" value={formData.cost_per_unit} onChange={e => setFormData(f => ({ ...f, cost_per_unit: e.target.value }))}
                    className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
                </div>
                <div>
                  <label className="text-xs text-[var(--brand-text-muted)]">{t('supply.current_stock')}</label>
                  <input type="number" step="0.01" value={formData.current_stock} onChange={e => setFormData(f => ({ ...f, current_stock: e.target.value }))}
                    className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
                </div>
                <div>
                  <label className="text-xs text-[var(--brand-text-muted)]">{t('supply.minimum')}</label>
                  <input type="number" step="0.01" value={formData.min_stock} onChange={e => setFormData(f => ({ ...f, min_stock: e.target.value }))}
                    className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
                </div>
              </div>
              <div>
                <label className="text-xs text-[var(--brand-text-muted)]">{t('spoolForm.vendor')}</label>
                <input type="text" value={formData.vendor} onChange={e => setFormData(f => ({ ...f, vendor: e.target.value }))}
                  className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
              </div>
              <div>
                <label className="text-xs text-[var(--brand-text-muted)]">{t('common.notes')}</label>
                <textarea value={formData.notes} onChange={e => setFormData(f => ({ ...f, notes: e.target.value }))}
                  className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm h-16 resize-none" />
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <button type="button" onClick={handleCloseModal} className="px-4 py-2 bg-[var(--brand-card-border)] text-[var(--brand-text-secondary)] rounded-md text-sm hover:bg-[var(--brand-input-bg)]">{t('common.cancel')}</button>
                <button type="submit" className="px-4 py-2 bg-[var(--brand-primary)] text-white rounded-md text-sm hover:opacity-90">
                  {editingItem ? t('common.save') : t('common.create')}
                </button>
              </div>
            </form>
          </DialogSurface>
        </div>
      )}

      {/* Stock Adjustment Modal */}
      {showAdjustModal && (
        <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4">
          <DialogSurface role="dialog" aria-modal="true" aria-labelledby="adjust-stock-modal-title" className="rounded-md p-6 w-full max-w-sm border border-[var(--brand-card-border)]" style={{ background: 'var(--brand-content-bg)' }}>
            <div className="flex items-center justify-between mb-4">
              <h3 id="adjust-stock-modal-title" className="text-lg font-semibold">{t('supply.adjust_stock')}</h3>
              <button onClick={() => { setShowAdjustModal(null); setConfirmLargeAdjust(false) }} aria-label={t('supply.close_adjust')} className="text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)]"><X size={20} aria-hidden="true" /></button>
            </div>
            <p className="text-sm text-[var(--brand-text-muted)] mb-3">{t('supply.current', {
              name: showAdjustModal.name, quantity: quantity(showAdjustModal.current_stock),
              unit: unitLabel(showAdjustModal.unit, t, showAdjustModal.current_stock),
            })}</p>
            <form onSubmit={handleAdjust} className="space-y-3">
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="text-xs text-[var(--brand-text-muted)]">{t('common.type')}</label>
                  <select value={adjustData.type} onChange={e => { setAdjustData(d => ({ ...d, type: e.target.value as typeof adjustData.type })); setConfirmLargeAdjust(false) }}
                    className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
                    <option value="restock">{t('supply.restock')}</option>
                    <option value="deduct">{t('supply.deduct')}</option>
                  </select>
                </div>
                <div>
                  <label className="text-xs text-[var(--brand-text-muted)]">{t('jobForm.quantity')}</label>
                  <input type="number" step="0.01" required value={adjustData.quantity}
                    onChange={e => { setAdjustData(d => ({ ...d, quantity: e.target.value })); setConfirmLargeAdjust(false) }}
                    className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
                </div>
              </div>
              {confirmLargeAdjust && (
                <div className="p-2 bg-amber-900/30 border border-amber-700/50 rounded-md text-xs text-amber-300 flex items-center gap-2">
                  <AlertTriangle size={14} className="shrink-0" />
                  {t('supply.large', {
                    quantity: quantity(adjustData.quantity),
                    unit: unitLabel(showAdjustModal.unit, t, Number(adjustData.quantity)),
                  })}
                </div>
              )}
              <div>
                <label className="text-xs text-[var(--brand-text-muted)]">{t('common.notes')}</label>
                <input type="text" value={adjustData.notes} onChange={e => setAdjustData(d => ({ ...d, notes: e.target.value }))}
                  className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <button type="button" onClick={() => { setShowAdjustModal(null); setConfirmLargeAdjust(false) }} className="px-4 py-2 bg-[var(--brand-card-border)] text-[var(--brand-text-secondary)] rounded-md text-sm">{t('common.cancel')}</button>
                <button type="submit" disabled={adjustMutation.isPending} className="px-4 py-2 bg-[var(--brand-primary)] text-white rounded-md text-sm hover:opacity-90 disabled:opacity-50">{t('supply.adjust')}</button>
              </div>
            </form>
          </DialogSurface>
        </div>
      )}

      <ConfirmModal
        open={!!confirmDelete}
        title={t('supply.delete')}
        message={confirmDelete ? t('supply.confirm', { name: confirmDelete.name }) : ''}
        confirmText={t('common.delete')}
        confirmVariant="danger"
        onConfirm={() => { deleteMutation.mutate(confirmDelete.id); setConfirmDelete(null) }}
        onCancel={() => setConfirmDelete(null)}
      />
    </div>
  )
}
