import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useMoney } from '../../contexts/DisplayCurrency'
import { materialLabel } from '../../utils/shared'
import PageState from '../ui/PageState'
import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Plus, Pencil, Trash2, Palette } from 'lucide-react'
import clsx from 'clsx'
import toast from 'react-hot-toast'
import { filaments as filamentApi } from '../../api'
import { canDo } from '../../permissions'
import { EditFilamentModal } from './SpoolEditModals'
import InventoryExport from './InventoryExport'
import { SpoolCustomFieldFilters, useCustomFieldDefinitions, useSpoolCustomFilters } from './CustomFieldsInputs'

export default function FilamentLibraryView() {
  const { t, formatLocale } = useTranslation()
  const money = useMoney()
  const queryClient = useQueryClient()
  const [editingFilament, setEditingFilament] = useState(null)
  const [showAddModal, setShowAddModal] = useState(false)
  const [deleteConfirm, setDeleteConfirm] = useState(null)
  // '' is every material; otherwise '=' + the material in lower case, so '=' alone is "no material".
  // The prefix keeps both apart from any real material name.
  const [materialFilter, setMaterialFilter] = useState('')
  const materialKey = (f: { material?: string | null }) => '=' + (f.material || '').toLowerCase()

  const { data: library, isLoading: libraryLoading } = useQuery({
    queryKey: ['filaments'],
    queryFn: filamentApi.list
  })
  // Same custom-field filter controls as the Spools page, from the filament definitions.
  const { data: customDefs = [] } = useCustomFieldDefinitions('filament')
  const { custom, controls } = useSpoolCustomFilters(customDefs)
  const customActive = Object.keys(custom).length > 0
  const { data: matched, isLoading: matchedLoading } = useQuery({
    queryKey: ['filaments', { custom }],
    queryFn: () => filamentApi.filtered({ custom }),
    enabled: customActive,
  })
  const filaments = customActive ? matched : library
  const isLoading = customActive ? matchedLoading : libraryLoading

  const createMutation = useMutation({
    mutationFn: filamentApi.create,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['filaments'] })
      setShowAddModal(false)
    },
    onError: err => toast.error(t('filament.create_error', { error: requestMessage(err, t) || t('common.unknown_error') })),
  })

  const updateMutation = useMutation({
    mutationFn: filamentApi.update,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['filaments'] })
      setEditingFilament(null)
    },
    onError: err => toast.error(t('filament.update_error', { error: requestMessage(err, t) || t('common.unknown_error') })),
  })

  const deleteMutation = useMutation({
    mutationFn: filamentApi.remove,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['filaments'] })
      setDeleteConfirm(null)
    },
    onError: err => toast.error(t('filament.delete_error', { error: requestMessage(err, t) || t('common.unknown_error') })),
  })

  // Get unique materials for filter (from the whole library, so a custom filter cannot drop the chosen one)
  // One choice per material whatever its letter case: the server's material filter ignores case too.
  const materials = [...new Map((library || []).map(f => [materialKey(f), f.material || ''] as const))]
  // What the list shows, as the server filters it: no material set is the empty value.
  const exportFilters = {
    ...(materialFilter === '' ? {} : { material: materialFilter.slice(1) }),
    ...(customActive ? { custom } : {}),
  }

  const filtered = filaments?.filter(f =>
    materialFilter === '' || materialKey(f) === materialFilter
  ) || []

  // Group by brand
  const grouped: Record<string, typeof filtered> = {}
  filtered.forEach(f => {
    if (!grouped[f.brand]) grouped[f.brand] = []
    grouped[f.brand].push(f)
  })

  return (
    <>
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between mb-4 md:mb-6 gap-3">
        <div>
          <p className="text-[var(--brand-text-muted)] text-sm">{t('filament.total', { count: library?.length || 0 })}</p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <InventoryExport what="filaments" run={format => filamentApi.exportList(exportFilters, format)} />
          <select aria-label={t('spools.material')}
            value={materialFilter}
            onChange={(e) => setMaterialFilter(e.target.value)}
            className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm text-[var(--brand-text-secondary)]"
          >
            <option value="">{t('filament.all')}</option>
            {materials.map(([key, name]) => (
              <option key={key} value={key}>{name ? materialLabel(name) : t('filament.unknown')}</option>
            ))}
          </select>
          {canDo('spools.edit') && (
            <button
              onClick={() => setShowAddModal(true)}
              className="flex items-center gap-2 px-4 py-2 bg-[var(--brand-primary)] hover:opacity-90 rounded-md text-white text-sm"
            >
              <Plus size={16} />
              {t('filamentForm.add')}
            </button>
          )}
        </div>
      </div>

      <SpoolCustomFieldFilters {...controls} />

      {isLoading && <PageState kind="loading" className="text-center text-[var(--brand-text-muted)] py-12">{t('filament.loading')}</PageState>}

      {!isLoading && filtered.length === 0 && (
        <PageState kind="empty" className="text-center text-[var(--brand-text-muted)] py-12 text-sm">
          {t('filament.empty')}
        </PageState>
      )}

      {/* Filament table grouped by brand */}
      {Object.entries(grouped).sort(([a], [b]) => a.localeCompare(b, formatLocale)).map(([brand, brandFilaments]) => (
        <div key={brand} className="mb-6">
          <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)] mb-2 uppercase tracking-wide">{brand}</h3>
          <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] overflow-hidden">
            {brandFilaments.map((f, idx) => (
              <div
                key={f.id}
                className={clsx(
                  "flex flex-wrap items-center justify-between px-3 md:px-4 py-2.5 md:py-3 gap-3",
                  idx > 0 && "border-t border-[var(--brand-card-border)]"
                )}
              >
                <div className="flex flex-wrap items-center gap-3 min-w-0 flex-auto">
                  {f.color_hex ? (
                    <div
                      className="w-3 h-3 rounded-full shrink-0"
                      style={{ backgroundColor: `#${f.color_hex}` }}
                    />
                  ) : (
                    <div className="w-3 h-3 rounded-full border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] shrink-0 flex items-center justify-center">
                      <Palette size={8} className="text-[var(--brand-text-muted)]" />
                    </div>
                  )}
                  <div className="min-w-0">
                    <span className="text-sm text-[var(--brand-text-primary)] break-words block">{f.name}</span>
                  </div>
                  <span className="px-2 py-0.5 bg-[var(--brand-input-bg)] rounded-md text-xs text-[var(--brand-text-muted)] shrink-0">
                    {f.material ? materialLabel(f.material) : t('filament.unknown')}
                  </span>
                  {f.cost_per_gram != null && (
                    <span className="px-2 py-0.5 bg-green-900/50 rounded-md text-xs text-green-400 shrink-0">
                      {money(f.cost_per_gram, '—', 'rate')}/g
                    </span>
                  )}
                </div>

                {canDo('spools.edit') && (
                  <div className="flex items-center gap-1.5 shrink-0">
                    <button
                      onClick={() => setEditingFilament(f)}
                      className="p-1.5 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-[var(--brand-text-secondary)] hover:text-[var(--brand-text-primary)] transition-colors"
                      title={t('common.edit')}
                    >
                      <Pencil size={14} />
                    </button>
                    {deleteConfirm === f.id ? (
                      <div className="flex items-center gap-1">
                        <button
                          onClick={() => deleteMutation.mutate(f.id)}
                          disabled={deleteMutation.isPending}
                          className="px-2 py-1 bg-red-600 hover:bg-red-500 rounded-md text-white text-xs font-medium"
                        >
                          {t('common.delete')}
                        </button>
                        <button
                          onClick={() => setDeleteConfirm(null)}
                          className="px-2 py-1 bg-[var(--brand-card-border)] hover:bg-[var(--brand-input-bg)] rounded-md text-[var(--brand-text-secondary)] text-xs"
                        >
                          {t('common.no')}
                        </button>
                      </div>
                    ) : (
                      <button
                        onClick={() => setDeleteConfirm(f.id)}
                        className="p-1.5 bg-[var(--brand-input-bg)] hover:bg-red-900 rounded-md text-[var(--brand-text-secondary)] hover:text-red-400 transition-colors"
                        title={t('common.delete')}
                      >
                        <Trash2 size={14} />
                      </button>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      ))}

      {/* Modals */}
      {showAddModal && (
        <EditFilamentModal
          filament={null}
          onClose={() => setShowAddModal(false)}
          onSave={(data) => {
            const { id, ...rest } = data
            createMutation.mutate(rest)
          }}
        />
      )}

      {editingFilament && (
        <EditFilamentModal
          filament={editingFilament}
          onClose={() => setEditingFilament(null)}
          onSave={updateMutation.mutate}
        />
      )}
    </>
  )
}
