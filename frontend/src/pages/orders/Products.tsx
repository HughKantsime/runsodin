import { useTranslation } from '../../contexts/I18nContext'
import { useMoney } from '../../contexts/DisplayCurrency'
import PageState from '../../components/ui/PageState'
import Table from '../../components/ui/Table'
import { useSearchParams } from 'react-router-dom'
import OperationsWorkbench from '../../components/orders/OperationsWorkbench'
import Finishing from '../../components/orders/Finishing'
import AssortmentPolicyPanel from '../../components/orders/AssortmentPolicy'
import PrintNext from '../../components/orders/PrintNext'
import { useState, useEffect, useRef, Fragment } from 'react'
import SquareInventory from '../../components/orders/SquareInventory'
import ProductionBatches from '../../components/orders/ProductionBatches'
import { useNewItemShortcut } from '../../hooks/useNewItemShortcut'
import { products, models, consumables as consumablesApi } from '../../api'
import { Package, Plus, Trash2, Pencil, X, Save, Layers } from 'lucide-react'
import { canDo } from '../../permissions'
import toast from 'react-hot-toast'
import ConfirmModal from '../../components/shared/ConfirmModal'
import { EmptyState } from '../../components/ui'
import { DialogSurface } from '../../components/ui'

export default function Products() {
  const { t } = useTranslation()
  const money = useMoney()
  const [searchParams, setSearchParams] = useSearchParams()
  const requestedInspection = Number(searchParams.get('inspect'))
  const inspectJobId = Number.isSafeInteger(requestedInspection) && requestedInspection > 0 ? requestedInspection : undefined
  const [productList, setProductList] = useState([])
  const [modelList, setModelList] = useState([])
  const [loading, setLoading] = useState(true)
  const [showModal, setShowModal] = useState(false)
  const [editingProduct, setEditingProduct] = useState(null)
  const [formData, setFormData] = useState({ name: '', sku: '', price: '', description: '' })
  const [components, setComponents] = useState([])
  const [expandedProduct, setExpandedProduct] = useState(null)
  const linkedProduct = Number(searchParams.get('product'))
  const hasProductFilter = searchParams.has('product')
  const visibleProducts = hasProductFilter ? productList.filter(product => product.id === linkedProduct) : productList
  const [consumableList, setConsumableList] = useState([])
  const [addingConsumable, setAddingConsumable] = useState(null) // product id
  const [newConsumable, setNewConsumable] = useState({ consumable_id: '', quantity_per_product: 1 as string | number })
  const [confirmAction, setConfirmAction] = useState(null)

  const knownPrices = productList.length > 0 && productList.every(product =>
    typeof product.price === 'number' && Number.isFinite(product.price) && product.price >= 0)
  const priceTotal = knownPrices ? productList.reduce((sum, product) => sum + product.price, 0) : null
  const averagePrice = priceTotal != null && Number.isFinite(priceTotal)
    ? money(priceTotal / productList.length) : t('common.unknown')

  useEffect(() => {
    if (!linkedProduct) return
    let active = true
    products.get(linkedProduct).then(product => { if (active) setExpandedProduct(product) })
      .catch(() => { if (active) toast.error(t('product.could_not_open_this_product')) })
    return () => { active = false }
  }, [linkedProduct])

  const editRequest = useRef(0)
  const closeModal = () => {
    editRequest.current += 1
    setShowModal(false)
  }

  useEffect(() => {
    loadData()
  }, [])

  useEffect(() => {
    const handleKey = (e) => {
      if (e.key === 'Escape') closeModal()
    }
    document.addEventListener('keydown', handleKey)
    return () => document.removeEventListener('keydown', handleKey)
  }, [showModal])

  const loadData = async () => {
    try {
      const [prods, mods, cons] = await Promise.all([products.list(), models.list(), consumablesApi.list().catch(() => [])])
      setProductList(prods)
      setModelList(mods)
      setConsumableList(cons)
    } catch (err: any) {
      console.error('Failed to load data:', err)
    } finally {
      setLoading(false)
    }
  }

  const openCreateModal = () => {
    editRequest.current += 1
    setEditingProduct(null)
    setFormData({ name: '', sku: '', price: '', description: '' })
    setComponents([])
    setShowModal(true)
  }
  useNewItemShortcut('/products', openCreateModal, canDo('products.create'))

  const openEditModal = async (product) => {
    const request = ++editRequest.current
    try {
      const full = await products.get(product.id)
      if (request !== editRequest.current) return
      setEditingProduct(full)
      setFormData({
        name: full.name,
        sku: full.sku || '',
        price: full.price == null ? '' : String(full.price),
        description: full.description || ''
      })
      setComponents(full.components || [])
      setShowModal(true)
    } catch (err: any) {
      if (request === editRequest.current) toast.error(t('product.could_not_load_product_for'))
    }
  }

  const handleSubmit = async (e) => {
    e.preventDefault()
    try {
      const data: Parameters<typeof products.create>[0] = {
        name: formData.name,
        sku: formData.sku || null,
        price: formData.price ? parseFloat(formData.price) : null,
        description: formData.description || null
      }

      if (editingProduct) {
        await products.update(editingProduct.id, data)
        // Sync components: remove old, add current
        const full = await products.get(editingProduct.id)
        for (const existing of full.components || []) {
          await products.removeComponent(editingProduct.id, existing.id)
        }
        for (const comp of components) {
          if (comp.model_id) {
            await products.addComponent(editingProduct.id, {
              model_id: parseInt(comp.model_id),
              quantity_needed: parseInt(comp.quantity_needed) || 1,
              notes: comp.notes || null
            })
          }
        }
      } else {
        data.components = components.map(c => ({
          model_id: c.model_id,
          quantity_needed: c.quantity_needed,
          notes: c.notes || null
        }))
        await products.create(data)
      }
      setShowModal(false)
      loadData()
    } catch (err: any) {
      console.error('Failed to save product:', err)
      toast.error(t('product.failed_to_save_product'))
    }
  }

  const handleDelete = (id) => {
    setConfirmAction({
      title: t('product.delete_product'),
      message: t('product.deletion'),
      onConfirm: async () => {
        try {
          await products.delete(id)
          toast.success(t('product.product_deleted'))
          loadData()
        } catch (err: any) {
          toast.error(t('product.failed_to_delete_product'))
        }
        setConfirmAction(null)
      }
    })
  }

  const addComponent = () => {
    setComponents([...components, { model_id: '', quantity_needed: 1, notes: '' }])
  }

  const updateComponent = (index, field, value) => {
    const updated = [...components]
    updated[index][field] = field === 'quantity_needed' || field === 'model_id' ? parseInt(value) || '' : value
    setComponents(updated)
  }

  const removeComponent = (index) => {
    setComponents(components.filter((_, i) => i !== index))
  }

  const toggleExpand = async (product) => {
    if (expandedProduct?.id === product.id) {
      setExpandedProduct(null)
    } else {
      const full = await products.get(product.id)
      setExpandedProduct(full)
    }
  }

  const handleAddConsumable = async (productId) => {
    if (!newConsumable.consumable_id) return
    try {
      await products.addConsumable(productId, {
        consumable_id: parseInt(newConsumable.consumable_id),
        quantity_per_product: parseFloat(String(newConsumable.quantity_per_product)) || 1
      })
      const full = await products.get(productId)
      setExpandedProduct(full)
      setAddingConsumable(null)
      setNewConsumable({ consumable_id: '', quantity_per_product: 1 as string | number })
      loadData()
    } catch (err: any) {
      console.error('Failed to add consumable:', err)
      toast.error(t('product.failed_to_add_consumable'))
    }
  }

  const handleRemoveConsumable = async (productId, linkId) => {
    try {
      await products.removeConsumable(productId, linkId)
      const full = await products.get(productId)
      setExpandedProduct(full)
      loadData()
    } catch (err: any) {
      console.error('Failed to remove consumable:', err)
    }
  }

  if (loading) return <PageState kind="loading" className="p-6 text-[var(--brand-text-secondary)]">{t('common.loading')}</PageState>

  return (
    <div className="p-4 md:p-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 mb-6">
        <div className="flex items-center gap-3">
          <Package className="text-[var(--brand-primary)]" size={24} />
          <h1 className="text-xl md:text-2xl font-display font-bold">{t('nav.products')}</h1>
        </div>
        {canDo('products.create') && (
          <button
            onClick={openCreateModal}
            className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md transition-colors text-sm flex items-center gap-2"
          >
            <Plus size={16} /> {t('product.new_product')}
          </button>
        )}
      </div>


      <PrintNext />
      <SquareInventory products={productList} />
      <ProductionBatches inspectJobId={inspectJobId} products={productList} />
      <Finishing products={productList} />
      <OperationsWorkbench />
      <AssortmentPolicyPanel />

      {/* Product Summary */}
      {hasProductFilter && <p className="mb-3">{t('product.showing_one_product')} {!loading && visibleProducts.length === 0 && t('product.not_found')}{t('product.totals')}{' '}
        <button className="underline" onClick={() => {
          const next = new URLSearchParams(searchParams)
          next.delete('product')
          setSearchParams(next, { replace: true })
        }}>{t('product.show_all')}</button></p>}
      {productList.length > 0 && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2 md:gap-3 mb-6">
          <div className="bg-blue-400/10 rounded-md p-3 text-center border border-[var(--brand-card-border)]">
            <div className="text-lg md:text-xl font-bold tabular-nums text-blue-400">{productList.length}</div>
            <div className="text-xs text-[var(--brand-muted)] uppercase tracking-wide">{t('nav.products')}</div>
          </div>
          <div className="bg-purple-400/10 rounded-md p-3 text-center border border-[var(--brand-card-border)]">
            <div className="text-lg md:text-xl font-bold tabular-nums text-purple-400">{productList.reduce((s, p) => s + (p.components?.length || 0), 0)}</div>
            <div className="text-xs text-[var(--brand-muted)] uppercase tracking-wide">{t('product.components')}</div>
          </div>
          <div className="bg-emerald-400/10 rounded-md p-3 text-center border border-[var(--brand-card-border)]">
            <div className="text-lg md:text-xl font-bold tabular-nums text-emerald-400">{averagePrice}</div>
            <div className="text-xs text-[var(--brand-muted)] uppercase tracking-wide">{t('product.avg_price')}</div>
          </div>
          <div className="bg-yellow-400/10 rounded-md p-3 text-center border border-[var(--brand-card-border)]">
            <div className="text-lg md:text-xl font-bold tabular-nums text-yellow-400">{productList.filter(p => p.sku).length}</div>
            <div className="text-xs text-[var(--brand-muted)] uppercase tracking-wide">{t('product.with_sku')}</div>
          </div>
        </div>
      )}

      {productList.length === 0 ? (
        <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)]">
          <EmptyState
            icon={Package}
            title={t('product.no_products_yet')}
            description={t('product.create_your_first_product_to')}
          />
        </div>
      ) : (
        <div tabIndex={0} role="region" aria-label={t('nav.products')} className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] overflow-hidden">
          {/* Mobile card view */}
          <div className="block md:hidden divide-y divide-[var(--brand-card-border)]">
            {visibleProducts.map(product => (
              <div key={product.id} className="p-4">
                <div className="flex justify-between items-start mb-2">
                  <button
                    onClick={() => toggleExpand(product)}
                    className="font-medium flex items-center gap-1 text-[var(--brand-primary)] hover:text-[var(--brand-primary)]"
                  >
                    {product.component_count > 0 && <Layers className="w-4 h-4" />}
                    {product.name}
                  </button>
                  <div className="flex gap-1">
                    {canDo('products.edit') && (
                      <button aria-label={t('product.edit')}
                        onClick={() => openEditModal(product)}
                        className="p-1 md:p-1.5 text-[var(--brand-muted)] hover:bg-[var(--brand-input-bg)] rounded-md transition-colors"
                      >
                        <Pencil size={14} />
                      </button>
                    )}
                    {canDo('products.delete') && (
                      <button aria-label={t('product.delete')}
                        onClick={() => handleDelete(product.id)}
                        className="p-1 md:p-1.5 text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/50 rounded-md transition-colors"
                      >
                        <Trash2 size={14} />
                      </button>
                    )}
                  </div>
                </div>
                <div className="text-sm space-y-1 text-[var(--brand-muted)]">
                  <div>SKU: {product.sku || '-'}</div>
                  <div>{t('product.price', { value: product.price != null ? money(product.price) : '-' })}</div>
                  <div>{t('product.components_count', { count: product.component_count || 0 })}</div>
                  <div>{t('product.est_cogs', { value: product.estimated_cogs != null ? money(product.estimated_cogs) : t('common.unknown') })}</div>
                </div>
                {expandedProduct?.id === product.id && (
                  <div className="mt-3 pt-3 border-t border-[var(--brand-card-border)]">
                    <h4 className="font-medium mb-2 text-sm text-[var(--brand-text)]">{t('product.printed_components')}</h4>
                    {expandedProduct.components.length === 0 ? (
                      <p className="text-sm text-[var(--brand-muted)]">{t('product.no_components')}</p>
                    ) : (
                      <ul className="space-y-1">
                        {expandedProduct.components.map(comp => (
                          <li key={comp.id} className="flex items-center gap-2 text-sm text-[var(--brand-text-secondary)]">
                            <span className="px-2 py-0.5 rounded-md bg-[var(--brand-primary)]/20 text-[var(--brand-primary)]">{comp.quantity_needed}x</span>
                            <span>{comp.model_name || t('product.model', { model_id: comp.model_id })}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                    <h4 className="font-medium mb-2 mt-3 text-sm text-[var(--brand-text)] flex items-center justify-between">
                      {t('nav.consumables')}
                      <button onClick={() => setAddingConsumable(addingConsumable === product.id ? null : product.id)} className="text-xs text-[var(--brand-primary)] hover:text-[var(--brand-primary)] flex items-center gap-1"><Plus size={12} /> {t('common.add')}</button>
                    </h4>
                    {(expandedProduct.consumables || []).length === 0 && addingConsumable !== product.id && (
                      <p className="text-sm text-[var(--brand-muted)]">{t('product.no_consumables_in_bom')}</p>
                    )}
                    {(expandedProduct.consumables || []).map(c => (
                      <div key={c.id} className="flex items-center justify-between text-sm text-[var(--brand-text-secondary)] py-1">
                        <span><span className="px-2 py-0.5 rounded-md bg-amber-600/20 text-amber-400">{c.quantity_per_product}x</span> {c.consumable_name || t('product.consumable', { consumable_id: c.consumable_id })}</span>
                        <button aria-label={t('product.remove_consumable')} onClick={() => handleRemoveConsumable(product.id, c.id)} className="p-1 text-[var(--brand-muted)] hover:text-red-400"><X size={12} /></button>
                      </div>
                    ))}
                    {addingConsumable === product.id && (
                      <div className="flex gap-2 items-center mt-2">
                        <select value={newConsumable.consumable_id} onChange={e => setNewConsumable({ ...newConsumable, consumable_id: e.target.value })} className="flex-1 rounded-md px-2 py-1 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]">
                          <option value="">{t('product.select_consumable')}</option>
                          {consumableList.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
                        </select>
                        <input type="number" min="0.01" step="0.01" value={newConsumable.quantity_per_product} onChange={e => setNewConsumable({ ...newConsumable, quantity_per_product: e.target.value })} className="w-16 rounded-md px-2 py-1 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]" />
                        <button onClick={() => handleAddConsumable(product.id)} className="px-2 py-1 text-xs bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md">{t('common.add')}</button>
                      </div>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>

          {/* Desktop table view */}
          <Table className="w-full hidden md:table">
            <thead className="bg-[var(--brand-content-bg)]">
              <tr>
                <th className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">{t('common.name')}</th>
                <th className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">SKU</th>
                <th className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">{t('models.price')}</th>
                <th className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">{t('product.components')}</th>
                <th className="px-4 py-3 text-left text-sm font-medium text-[var(--brand-muted)]">{t('product.cost')}</th>
                <th className="px-4 py-3 text-right text-sm font-medium text-[var(--brand-muted)]">{t('common.actions')}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--brand-card-border)]">
              {visibleProducts.map(product => (
                <Fragment key={product.id}>
                  <tr className="hover:bg-[var(--brand-input-bg)]/50 transition-colors">
                    <td className="px-4 py-3">
                      <button
                        onClick={() => toggleExpand(product)}
                        className="font-medium flex items-center gap-1 text-[var(--brand-primary)] hover:text-[var(--brand-primary)]"
                      >
                        {product.component_count > 0 && <Layers className="w-4 h-4" />}
                        {product.name}
                      </button>
                    </td>
                    <td className="px-4 py-3 text-[var(--brand-muted)]">{product.sku || '-'}</td>
                    <td className="px-4 py-3 text-[var(--brand-text)]">{product.price != null ? money(product.price) : '-'}</td>
                    <td className="px-4 py-3">
                      <span className="px-2 py-1 rounded-md text-sm bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)]">
                        {t('product.parts', { count: product.component_count || 0 })}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-[var(--brand-text)]">
                      {product.estimated_cogs != null ? money(product.estimated_cogs) : t('common.unknown')}
                    </td>
                    <td className="px-4 py-3 text-right">
                      {canDo('products.edit') && (
                        <button
                          onClick={() => openEditModal(product)}
                          className="p-1 md:p-1.5 text-[var(--brand-muted)] hover:bg-[var(--brand-input-bg)] rounded-md transition-colors"
                          title={t('common.edit')}
                        >
                          <Pencil size={14} />
                        </button>
                      )}
                      {canDo('products.delete') && (
                        <button
                          onClick={() => handleDelete(product.id)}
                          className="p-1 md:p-1.5 text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/50 rounded-md transition-colors ml-1"
                          title={t('common.delete')}
                        >
                          <Trash2 size={14} />
                        </button>
                      )}
                    </td>
                  </tr>
                  {expandedProduct?.id === product.id && (
                    <tr>
                      <td colSpan={6} className="px-4 py-3 bg-[var(--brand-content-bg)]">
                        <div className="ml-4">
                          <h4 className="font-medium mb-2 text-[var(--brand-text)]">{t('product.printed_components')}</h4>
                          {expandedProduct.components.length === 0 ? (
                            <p className="text-sm text-[var(--brand-muted)]">{t('product.no_printed_components')}</p>
                          ) : (
                            <ul className="space-y-1">
                              {expandedProduct.components.map(comp => (
                                <li key={comp.id} className="flex items-center gap-2 text-sm text-[var(--brand-text-secondary)]">
                                  <span className="px-2 py-0.5 rounded-md bg-[var(--brand-primary)]/20 text-[var(--brand-primary)]">{comp.quantity_needed}x</span>
                                  <span>{comp.model_name || t('product.model', { model_id: comp.model_id })}</span>
                                </li>
                              ))}
                            </ul>
                          )}
                          <h4 className="font-medium mb-2 mt-4 text-[var(--brand-text)] flex items-center justify-between">
                            {t('nav.consumables')}
                            <button onClick={() => setAddingConsumable(addingConsumable === product.id ? null : product.id)} className="text-xs text-[var(--brand-primary)] hover:text-[var(--brand-primary)] flex items-center gap-1"><Plus size={14} /> {t('common.add')}</button>
                          </h4>
                          {(expandedProduct.consumables || []).length === 0 && addingConsumable !== product.id && (
                            <p className="text-sm text-[var(--brand-muted)]">{t('product.no_consumables_in_bom')}</p>
                          )}
                          <ul className="space-y-1">
                            {(expandedProduct.consumables || []).map(c => (
                              <li key={c.id} className="flex items-center justify-between text-sm text-[var(--brand-text-secondary)]">
                                <span className="flex items-center gap-2">
                                  <span className="px-2 py-0.5 rounded-md bg-amber-600/20 text-amber-400">{c.quantity_per_product}x</span>
                                  <span>{c.consumable_name || t('product.consumable', { consumable_id: c.consumable_id })}</span>
                                </span>
                                <button aria-label={t('product.remove_consumable')} onClick={() => handleRemoveConsumable(product.id, c.id)} className="p-1 text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/30 rounded-md transition-colors"><Trash2 size={12} /></button>
                              </li>
                            ))}
                          </ul>
                          {addingConsumable === product.id && (
                            <div className="flex gap-2 items-center mt-2">
                              <select value={newConsumable.consumable_id} onChange={e => setNewConsumable({ ...newConsumable, consumable_id: e.target.value })} className="flex-1 rounded-md px-2 py-1.5 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]">
                                <option value="">{t('product.select_consumable')}</option>
                                {consumableList.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
                              </select>
                              <input type="number" min="0.01" step="0.01" value={newConsumable.quantity_per_product} onChange={e => setNewConsumable({ ...newConsumable, quantity_per_product: e.target.value })} className="w-20 rounded-md px-2 py-1.5 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]" placeholder={t('order.qty')} />
                              <button onClick={() => handleAddConsumable(product.id)} className="px-3 py-1.5 text-xs bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md transition-colors">{t('common.add')}</button>
                            </div>
                          )}
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </Table>
        </div>
      )}

      {/* Create/Edit Modal */}
      {showModal && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4" onClick={closeModal}>
          <DialogSurface role="dialog" aria-modal="true" aria-labelledby="product-modal-title" className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] w-full max-w-lg max-h-[90vh] overflow-y-auto" onClick={e => e.stopPropagation()}>
            <div className="p-4 border-b border-[var(--brand-card-border)] flex justify-between items-center">
              <h2 id="product-modal-title" className="text-lg font-semibold text-[var(--brand-text)]">
                {editingProduct ? t('product.edit_product') : t('product.new_product')}
              </h2>
              <button onClick={closeModal} aria-label={editingProduct ? t('product.close_edit_product_dialog') : t('product.close_new_product_dialog')} className="p-1 text-[var(--brand-muted)] hover:text-[var(--brand-text-secondary)] hover:bg-[var(--brand-input-bg)] rounded-md transition-colors">
                <X size={18} aria-hidden="true" />
              </button>
            </div>
            <form onSubmit={handleSubmit} className="p-4 space-y-4">
              <div>
                <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('product.name')}</label>
                <input
                  type="text"
                  value={formData.name}
                  onChange={(e) => setFormData({ ...formData, name: e.target.value })}
                  className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] focus:border-[var(--brand-primary)] focus:outline-hidden"
                  required
                />
              </div>
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">SKU</label>
                  <input
                    type="text"
                    value={formData.sku}
                    onChange={(e) => setFormData({ ...formData, sku: e.target.value })}
                    className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] focus:border-[var(--brand-primary)] focus:outline-hidden"
                    placeholder="YODA-001"
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('models.price')}</label>
                  <input
                    type="number"
                    step="0.01"
                    value={formData.price}
                    onChange={(e) => setFormData({ ...formData, price: e.target.value })}
                    className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] focus:border-[var(--brand-primary)] focus:outline-hidden"
                    placeholder="15.00"
                  />
                </div>
              </div>
              <div>
                <label className="block text-sm font-medium mb-1 text-[var(--brand-text)]">{t('product.description')}</label>
                <textarea
                  value={formData.description}
                  onChange={(e) => setFormData({ ...formData, description: e.target.value })}
                  className="w-full rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)] focus:border-[var(--brand-primary)] focus:outline-hidden"
                  rows={2}
                />
              </div>

              <div>
                <div className="flex justify-between items-center mb-2">
                  <label className="block text-sm font-medium text-[var(--brand-text)]">{t('product.components_bom')}</label>
                  <button
                    type="button"
                    onClick={addComponent}
                    className="text-xs text-[var(--brand-primary)] hover:text-[var(--brand-primary)] flex items-center gap-1"
                  >
                    <Plus size={14} /> {t('common.add')}
                  </button>
                </div>
                {components.length === 0 ? (
                  <p className="text-sm text-[var(--brand-muted)]">{t('product.no_components_simple_single_print')}</p>
                ) : (
                  <div className="space-y-2">
                    {components.map((comp, i) => (
                      <div key={i} className="flex gap-2 items-center">
                        <select
                          value={comp.model_id}
                          onChange={(e) => updateComponent(i, 'model_id', e.target.value)}
                          className="flex-1 rounded-md px-2 py-1.5 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]"
                          required
                        >
                          <option value="">{t('product.select_model')}</option>
                          {modelList.map(m => (
                            <option key={m.id} value={m.id}>{m.name}</option>
                          ))}
                        </select>
                        <input
                          type="number"
                          min="1"
                          value={comp.quantity_needed}
                          onChange={(e) => updateComponent(i, 'quantity_needed', e.target.value)}
                          className="w-16 rounded-md px-2 py-1.5 text-sm bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text)]"
                          placeholder={t('order.qty')}
                        />
                        <button aria-label={t('product.remove_component')}
                          type="button"
                          onClick={() => removeComponent(i)}
                          className="p-2 text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/30 rounded-md transition-colors"
                        >
                          <X size={14} />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div className="flex justify-end gap-2 pt-4 border-t border-[var(--brand-card-border)]">
                <button
                  type="button"
                  onClick={closeModal}
                  className="px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md transition-colors text-sm"
                >
                  {t('common.cancel')}
                </button>
                <button
                  type="submit"
                  className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md transition-colors text-sm"
                >
                  {editingProduct ? t('filamentForm.save') : t('product.create_product')}
                </button>
              </div>
            </form>
          </DialogSurface>
        </div>
      )}

      <ConfirmModal
        open={!!confirmAction}
        title={confirmAction?.title || ''}
        message={confirmAction?.message || ''}
        confirmText={t('common.delete')}
        onConfirm={() => confirmAction?.onConfirm()}
        onCancel={() => setConfirmAction(null)}
      />
    </div>
  )
}
