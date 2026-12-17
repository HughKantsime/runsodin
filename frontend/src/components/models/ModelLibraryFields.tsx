import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useMoney } from '../../contexts/DisplayCurrency'
import { materialLabel } from '../../utils/shared'
import ModelPlates from './ModelPlates'
import { FileFactChips, PrinterFitLine } from './FileFacts'
import { useState, useEffect, useRef } from 'react'
import { Pencil, Trash2, Clock, Scale, Star, Package, CalendarPlus, History, X, ChevronDown, Palette, DollarSign, EyeOff, Layers } from 'lucide-react'
import clsx from 'clsx'
import { canDo } from '../../permissions'
import { fetchAPI } from '../../api/client'
import { useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { formatGrams, formatHours } from '../../utils/shared'

export function ModelCard({  model, onEdit, onDelete, onSchedule, onToggleFavorite, onView3D, onRevisions, onPlates = undefined, submitForApproval = false, pricingConfigured = true, actualCost = undefined }) {
  const { t } = useTranslation()
  const [actualBefore, actualAfter] = t('library.actual_cost_over_count_prints', { count: actualCost?.jobs_with_full_cost ?? 0 }).split('{cost}')
  const money = useMoney()
  const queryClient = useQueryClient()
  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] overflow-hidden hover:border-[var(--brand-card-border)] transition-colors">
      <div className="h-28 md:h-32 bg-[var(--brand-content-bg)] flex items-center justify-center">
        {model.thumbnail_b64 ? (
          <img
            src={`data:image/png;base64,${model.thumbnail_b64}`}
            alt={model.name}
            className="h-full w-full object-contain p-1"
          />
        ) : model.thumbnail_url ? (
          <img
            src={model.thumbnail_url}
            alt={model.name}
            className="h-full w-full object-cover"
          />
        ) : (
          <Package size={36} className="text-[var(--brand-muted)]" />
        )}
      </div>
      <div className="p-3 md:p-4">
        <div className="flex flex-col mb-2 gap-2">
          <div className="min-w-0 w-full">
            <h3 className="font-medium text-sm md:text-base truncate">{model.name}</h3>
            <div className="flex items-center gap-2 mt-0.5">
              {model.default_filament_type && (
                <span className="text-xs px-1.5 py-0.5 bg-[var(--brand-input-bg)] text-[var(--brand-muted)] rounded-md">{materialLabel(model.default_filament_type)}</span>
              )}
              {model.variant_count > 1 && (
                <span className="text-xs px-1.5 py-0.5 bg-blue-500/20 text-blue-300 rounded-md">{t('library.count_variants', { count: model.variant_count })}</span>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-0.5">
            <button
              onClick={() => onView3D(model)}
              className="p-1.5 md:p-2 text-[var(--brand-muted)] hover:bg-[var(--brand-input-bg)] rounded-md transition-colors"
              aria-label={t('library.view_3d_preview')} title={t('library.view_3d_preview')}
            >
              <Package size={14} />
            </button>
            <button
              onClick={() => onToggleFavorite(model)}
              className={clsx("p-1.5 md:p-2 rounded-md transition-colors", model.is_favorite ? "text-yellow-400" : "text-[var(--brand-muted)] hover:text-yellow-400")}
              aria-label={model.is_favorite ? t('library.remove_from_favorites') : t('library.add_to_favorites')}
              title={model.is_favorite ? t('library.remove_from_favorites') : t('library.add_to_favorites')}
            >
              <Star size={14} fill={model.is_favorite ? "currentColor" : "none"} />
            </button>

            {canDo('models.edit') && <button
              onClick={() => onEdit(model)}
              className="p-1.5 md:p-2 text-[var(--brand-muted)] hover:bg-[var(--brand-input-bg)] rounded-md transition-colors"
              aria-label={t('library.edit_model_2')} title={t('library.edit_model_2')}
            >
              <Pencil size={14} />
            </button>}
            <button
              onClick={() => onRevisions(model)}
              className="p-1.5 md:p-2 text-[var(--brand-muted)] hover:bg-[var(--brand-input-bg)] rounded-md transition-colors"
              aria-label={t('library.view_revisions')} title={t('library.view_revisions')}
            >
              <History size={14} />
            </button>
            {canDo('models.edit') && <button aria-label={t('library.hide_from_library')} title={t('library.hide_from_library')} onClick={async () => {
              try {
                const result = await fetchAPI<{ hidden: boolean }>(`/models/${model.id}/hide`, { method: 'POST' })
                toast.success(result.hidden ? t('library.hidden_from_library') : t('library.model_remains_visible_while_education_work'))
                await queryClient.invalidateQueries({ queryKey: ['models'] })
              }
              catch (error) { toast.error(error instanceof Error ? requestMessage(error, t) : t('library.hide_failed')) }
            }}><EyeOff size={14} /></button>}
            {onPlates && <button
              onClick={() => onPlates(model)}
              className="p-1.5 md:p-2 text-[var(--brand-muted)] hover:bg-[var(--brand-input-bg)] rounded-md transition-colors"
              aria-label={t('library.view_plates')}
            >
              <Layers size={14} />
            </button>}
            {canDo('models.delete') && <button
              onClick={() => onDelete(model.id)}
              className="p-1.5 md:p-2 text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/50 rounded-md transition-colors"
              aria-label={t('library.delete_model_2')} title={t('library.delete_model_2')}
            >
              <Trash2 size={14} />
            </button>}
          </div>
        </div>

        <div className="flex items-center gap-3 md:gap-4 text-xs md:text-sm text-[var(--brand-muted)] mt-3">
          {model.build_time_hours > 0 && (
            <div className="flex items-center gap-1">
              <Clock size={12} />
              <span>{formatHours(model.build_time_hours, t)}</span>
            </div>
          )}
          {model.total_filament_grams > 0 && (
            <div className="flex items-center gap-1">
              <Scale size={12} />
              <span>{formatGrams(model.total_filament_grams)}</span>
            </div>
          )}
        </div>

        {model.units_per_bed > 1 && (
          <p className="mt-2 text-xs text-[var(--brand-muted)]">{t('library.count_per_plate', { count: model.units_per_bed })}</p>
        )}

        <PrinterFitLine fit={model.printer_fit} className="mt-2" />
        <FileFactChips facts={model.file_facts} className="mt-2" />

        {canDo('models.plates') && <ModelPlates model={model} onSchedule={onSchedule} />}

        {canDo('jobs.submit') && <button
          onClick={() => onSchedule(model)}
          className="mt-3 w-full flex items-center justify-center gap-2 rounded-md px-3 py-1.5 text-sm font-medium bg-[var(--brand-primary)] text-[var(--brand-on-primary)] hover:bg-[var(--brand-accent)] transition-colors"
          aria-label={submitForApproval ? t('library.submit_for_approval') : t('library.schedule_print_job')}
        >
          <CalendarPlus size={14} />{submitForApproval ? t('library.submit_for_approval') : t('library.schedule_print_2')}
        </button>}

        {pricingConfigured && (model.estimated_cost > 0 || model.suggested_price > 0) && (
          <div className="flex flex-wrap items-center justify-between gap-2 mt-3 pt-3 border-t border-[var(--brand-card-border)]">
            <div className="text-xs text-[var(--brand-muted)]">
              {t('library.cost_per_item_2')} <span className="text-[var(--brand-text-secondary)]">{money(model.estimated_cost, '—')}</span>
            </div>
            <div className="text-xs font-medium text-green-400">
              {t('library.price_per_item_value', { value: money(model.suggested_price, '—') })}
            </div>
          </div>
        )}

        {pricingConfigured && actualCost?.average_actual_per_piece != null && (
          <div className="mt-2 text-xs text-[var(--brand-muted)]" data-testid="model-actual-cost">
            {actualBefore}<span className="text-[var(--brand-text-secondary)]">{t('library.value_per_piece', { value: money(actualCost.average_actual_per_piece) })}</span>{actualAfter}
            {actualCost.variance_percent != null && actualCost.variance_percent !== 0 && (
              <span className="block">{actualCost.variance_percent > 0 ? t('library.prints_cost_value_more_than_estimated', { value: Math.abs(actualCost.variance_percent) }) : t('library.prints_cost_value_less_than_estimated', { value: Math.abs(actualCost.variance_percent) })}</span>
            )}
          </div>
        )}

        {model.required_colors?.length > 0 && (
          <div className="flex flex-wrap gap-1 mt-3">
            {model.required_colors.map((color, i) => (
              <div
                key={i}
                className="w-5 h-5 rounded-full border border-[var(--brand-card-border)]"
                style={{ backgroundColor: color }}
                title={color}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

export function FilamentSelector({ value, onChange, filamentData, placeholder }) {
  const { t } = useTranslation()
  const [isOpen, setIsOpen] = useState(false)
  const [search, setSearch] = useState('')
  const [displayValue, setDisplayValue] = useState(value || '')
  const containerRef = useRef(null)

  useEffect(() => { setDisplayValue(value || '') }, [value])

  useEffect(() => {
    const handleClickOutside = (e) => {
      if (containerRef.current && !containerRef.current.contains(e.target)) {
        setIsOpen(false)
        setSearch('')
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [])

  const filterText = isOpen ? search : ''
  const filteredFilaments = (filamentData || []).filter(f => {
    if (!filterText) return true
    return f.display_name?.toLowerCase().includes(filterText.toLowerCase()) ||
      f.name?.toLowerCase().includes(filterText.toLowerCase()) ||
      f.brand?.toLowerCase().includes(filterText.toLowerCase())
  })

  const spoolmanFilaments = filteredFilaments.filter(f => f.source === 'spoolman')
  const libraryFilaments = filteredFilaments.filter(f => f.source === 'library')

  const handleSelect = (filament) => {
    const colorName = filament.display_name || `${filament.brand} ${filament.name} (${filament.material})`
    onChange(colorName)
    setDisplayValue(colorName)
    setSearch('')
    setIsOpen(false)
  }

  const handleInputChange = (e) => {
    const val = e.target.value
    setSearch(val)
    setDisplayValue(val)
    onChange(val)
  }

  const handleFocus = () => { setIsOpen(true); setSearch('') }
  const handleBlur = () => { setTimeout(() => { setIsOpen(false); setSearch('') }, 150) }

  return (
    <div className="relative" ref={containerRef}>
      <div className="relative">
        <input
          type="text"
          value={isOpen ? search : displayValue}
          onChange={handleInputChange}
          onFocus={handleFocus}
          onBlur={handleBlur}
          className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm pr-8"
          placeholder={isOpen ? t('library.type_to_search') : placeholder}
          aria-label={placeholder}
        />
        <button aria-label={isOpen ? t('library.close_filament_list') : t('library.open_filament_list')}
          type="button"
          onMouseDown={(e) => {
            e.preventDefault()
            if (isOpen) { setIsOpen(false); setSearch('') } else { setIsOpen(true); setSearch('') }
          }}
          className="field-action absolute right-2 top-1/2 -translate-y-1/2 text-[var(--brand-muted)] hover:text-[var(--brand-text-secondary)]"
        >
          <ChevronDown size={16} className={clsx(isOpen && "rotate-180 transition-transform")} />
        </button>
      </div>

      {isOpen && (spoolmanFilaments.length > 0 || libraryFilaments.length > 0) && (
        <div className="absolute z-50 mt-1 w-full max-h-56 overflow-auto bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md shadow-lg">
          {spoolmanFilaments.length > 0 && (
            <>
              <div className="text-xs text-[var(--brand-primary)] font-medium px-3 py-1 bg-[var(--brand-card-bg)] sticky top-0">{t('slot.spoolman')}</div>
              {spoolmanFilaments.slice(0, 15).map(f => (
                <div key={f.id} onMouseDown={(e) => { e.preventDefault(); handleSelect(f) }} className="flex items-center gap-2 px-3 py-1.5 hover:bg-[var(--brand-card-border)] cursor-pointer">
                  <div className="w-4 h-4 rounded-md border border-[var(--brand-card-border)] shrink-0" style={{ backgroundColor: f.color_hex ? `#${f.color_hex}` : '#666' }} />
                  <span className="text-sm truncate flex-1">{f.name}</span>
                  {f.remaining_weight && <span className="text-xs text-[var(--brand-muted)]">{Math.round(f.remaining_weight)}g</span>}
                </div>
              ))}
            </>
          )}
          {libraryFilaments.length > 0 && (
            <>
              <div className="text-xs text-[var(--brand-muted)] font-medium px-3 py-1 bg-[var(--brand-card-bg)] sticky top-0">{t('slot.library')}</div>
              {libraryFilaments.slice(0, 20).map(f => (
                <div key={f.id} onMouseDown={(e) => { e.preventDefault(); handleSelect(f) }} className="flex items-center gap-2 px-3 py-1.5 hover:bg-[var(--brand-card-border)] cursor-pointer">
                  <div className="w-4 h-4 rounded-md border border-[var(--brand-card-border)] shrink-0" style={{ backgroundColor: f.color_hex ? `#${f.color_hex}` : '#666' }} />
                  <span className="text-sm truncate">{f.display_name}</span>
                </div>
              ))}
            </>
          )}
        </div>
      )}
    </div>
  )
}

export function ColorSlotInput({ index, color, grams, onChange, onRemove, filamentData }) {
  const { t } = useTranslation()
  return (
    <div className="flex items-center gap-2">
      <div className="flex-1">
        <FilamentSelector value={color} onChange={(val) => onChange(index, 'color', val)} filamentData={filamentData} placeholder={t('library.color_value', { value: index + 1 })} />
      </div>
      <div className="w-20 md:w-24">
        <input aria-label={t('library.color_value_grams', { value: index + 1 })} type="number" min="0" step="0.1" value={grams} onChange={(e) => onChange(index, 'grams', e.target.value)} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 md:px-3 py-2 text-sm" placeholder="g" />
      </div>
      <button aria-label={t('library.remove_color_value', { value: index + 1 })} type="button" onClick={() => onRemove(index)} className="p-2 text-[var(--brand-muted)] hover:text-red-400 hover:bg-red-900/30 rounded-md transition-colors">
        <X size={16} />
      </button>
    </div>
  )
}

