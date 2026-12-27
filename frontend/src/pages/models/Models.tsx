import { displayName } from '../../utils/displayName'
import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../../components/ui/PageState'
import { supportsFilamentMapping } from '../../utils/printerMapping'
import { pricingIsConfigured } from '../../utils/pricingConfigured'
import AmsMappingEditor, { useAmsMapping } from '../../components/shared/AmsMappingEditor'
import type { Model } from '../../api/models'
import { ModelCard, ColorSlotInput } from '../../components/models/ModelLibraryFields'
import { fileFactLabels } from '../../components/models/FileFacts'
import { useState, useEffect, useRef, useCallback, lazy, Suspense } from 'react'
import { useSearchParams, Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  Plus,
  Pencil,
  Trash2,
  Clock,
  Palette,
  DollarSign,
  Scale,
  X,
  ChevronDown,
  CalendarPlus,
  Printer as PrinterIcon,
  Star, Box, History, Upload, AlertTriangle, Package } from 'lucide-react'
const ModelViewer = lazy(() => import('../../components/models/ModelViewer'))
import ModelRevisionPanel from '../../components/models/ModelRevisionPanel'
import ModelPlatesPanel from '../../components/models/ModelPlatesPanel'
import ModelSearchFilters, { EMPTY_FILTERS, activeFilterCount } from '../../components/models/ModelSearchFilters'
import clsx from 'clsx'
import toast from 'react-hot-toast'
import ConfirmModal from '../../components/shared/ConfirmModal'
import { PageHeader, SearchInput, StatCard, TabBar, Button, EmptyState, Modal } from '../../components/ui'

import { models, filaments, printers, printFiles, getApprovalSetting, pricingConfig, analytics } from '../../api'
import { useLicense } from '../../LicenseContext'
import { canDo } from '../../permissions'
import { useOrg } from '../../contexts/OrgContext'
import { formatHours } from '../../utils/shared'

function ModelModal({ isOpen, onClose, onSubmit, editingModel }) {
  const { t } = useTranslation()
  const [formData, setFormData] = useState({ name: '', category: '', build_time_hours: '', cost_per_item: '', notes: '', units_per_bed: 1 as number | string, markup_percent: 300 as number | string })
  const [colorSlots, setColorSlots] = useState<{ color: string; grams: string | number }[]>([{ color: '', grams: '' }])

  const { data: filamentData } = useQuery({ queryKey: ['filaments-combined'], queryFn: filaments.combined, enabled: isOpen })

  useEffect(() => {
    if (editingModel) {
      setFormData({ name: editingModel.name || '', category: editingModel.category || '', build_time_hours: editingModel.build_time_hours || '', cost_per_item: editingModel.cost_per_item || '', notes: editingModel.notes || '', units_per_bed: editingModel.units_per_bed || 1, markup_percent: editingModel.markup_percent || 300 })
      if (editingModel.color_requirements && Object.keys(editingModel.color_requirements).length > 0) {
        const slots = Object.values(editingModel.color_requirements as NonNullable<Model['color_requirements']>).map(c => ({ color: c.color || '', grams: c.grams || '' }))
        setColorSlots(slots.length > 0 ? slots : [{ color: '', grams: '' }])
      } else if (editingModel.required_colors?.length > 0) {
        setColorSlots(editingModel.required_colors.map(c => ({ color: c, grams: '' })))
      } else {
        setColorSlots([{ color: '', grams: '' }])
      }
    } else {
      setFormData({ name: '', category: '', build_time_hours: '', cost_per_item: '', notes: '', units_per_bed: 1 as number | string, markup_percent: 300 as number | string })
      setColorSlots([{ color: '', grams: '' }])
    }
  }, [editingModel])

  const handleColorChange = (index, field, value) => {
    setColorSlots(prev => { const updated = [...prev]; updated[index] = { ...updated[index], [field]: value }; return updated })
  }
  const addColorSlot = () => {
    if (colorSlots.length >= 4) {
      toast.error(t('library.maximum_4_color_slots_allowed'))
      return
    }
    setColorSlots(prev => [...prev, { color: '', grams: '' }])
  }
  const removeColorSlot = (index) => { setColorSlots(prev => prev.filter((_, i) => i !== index)) }
  const totalFilament = colorSlots.reduce((sum, slot) => sum + (parseFloat(String(slot.grams)) || 0), 0)

  const handleSubmit = (e) => {
    e.preventDefault()
    const color_requirements = {}
    colorSlots.forEach((slot, i) => {
      if (slot.color.trim()) {
        color_requirements[`color${i + 1}`] = { color: slot.color.trim(), grams: parseFloat(String(slot.grams)) || 0 }
      }
    })
    onSubmit({
      name: formData.name, category: formData.category || null, build_time_hours: formData.build_time_hours ? Number(formData.build_time_hours) : null, cost_per_item: formData.cost_per_item ? Number(formData.cost_per_item) : null, notes: formData.notes || null, color_requirements: Object.keys(color_requirements).length > 0 ? color_requirements : null, units_per_bed: formData.units_per_bed ? Number(formData.units_per_bed) : 1, markup_percent: formData.markup_percent ? Number(formData.markup_percent) : 300,
    }, editingModel?.id)
    setFormData({ name: '', category: '', build_time_hours: '', cost_per_item: '', notes: '', units_per_bed: 1 as number | string, markup_percent: 300 as number | string })
    setColorSlots([{ color: '', grams: '' }])
    onClose()
  }

  return (
    <Modal isOpen={isOpen} onClose={onClose} title={editingModel ? t('library.edit_model') : t('library.add_new_model')} size="lg">
      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label className="block text-sm text-[var(--brand-muted)] mb-1">{t('library.model_name')}</label>
          <input type="text" required value={formData.name} onChange={(e) => setFormData(prev => ({ ...prev, name: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('library.e_g_crocodile_mini_critter')} />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-sm text-[var(--brand-muted)] mb-1">{t('library.category')}</label>
            <input type="text" value={formData.category} onChange={(e) => setFormData(prev => ({ ...prev, category: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('library.e_g_mini_critters')} />
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-muted)] mb-1">{t('library.build_time_hours')}</label>
            <input type="number" step="any" min="0" value={formData.build_time_hours} onChange={(e) => setFormData(prev => ({ ...prev, build_time_hours: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('library.e_g_15_5')} />
          </div>
        </div>
        <div>
          <div className="flex items-center justify-between mb-2">
            <label className="block text-sm text-[var(--brand-muted)]">{t('library.filament_colors_usage')}</label>
            {colorSlots.length < 4 ? (
              <button type="button" onClick={addColorSlot} className="text-xs text-[var(--brand-primary)] hover:text-[var(--brand-primary)] flex items-center gap-1">
                <Plus size={14} /> {t('library.add_color')}
              </button>
            ) : (
              <span className="text-xs text-[var(--brand-muted)]">{t('library.max_4_colors')}</span>
            )}
          </div>
          <div className="space-y-2">
            {colorSlots.map((slot, i) => (
              <ColorSlotInput key={i} index={i} color={slot.color} grams={slot.grams} onChange={handleColorChange} onRemove={removeColorSlot} filamentData={filamentData} />
            ))}
          </div>
          {totalFilament > 0 && (
            <div className="mt-2 text-sm text-[var(--brand-muted)] flex items-center gap-2">
              <Scale size={14} /> {t('library.total')} <span className="text-white font-medium">{totalFilament.toFixed(1)}g</span>
            </div>
          )}
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-sm text-[var(--brand-muted)] mb-1">{t('library.cost_per_item')}</label>
            <input type="number" step="0.01" min="0" value={formData.cost_per_item} onChange={(e) => setFormData(prev => ({ ...prev, cost_per_item: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('library.e_g_5_50')} />
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-muted)] mb-1">{t('library.on_bed')}</label>
            <input type="number" min="1" value={formData.units_per_bed} onChange={(e) => setFormData(prev => ({ ...prev, units_per_bed: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
          </div>
        </div>
        <div>
          <label className="block text-sm text-[var(--brand-muted)] mb-1">{t('library.markup')}</label>
          <input type="number" min="0" value={formData.markup_percent} onChange={(e) => setFormData(prev => ({ ...prev, markup_percent: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
        </div>
        <div>
          <label className="block text-sm text-[var(--brand-muted)] mb-1">{t('common.notes')}</label>
          <textarea value={formData.notes} onChange={(e) => setFormData(prev => ({ ...prev, notes: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 h-20 text-sm" placeholder={t('library.optional_notes')} />
        </div>
        <div data-modal-footer className="flex justify-end gap-3 pt-4">
          <button type="button" onClick={onClose} className="px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md transition-colors text-sm">{t('common.cancel')}</button>
          <button type="submit" className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md transition-colors text-sm">{editingModel ? t('filamentForm.save') : t('library.add_model')}</button>
        </div>
      </form>
    </Modal>
  )
}

export function ScheduleModal({ isOpen, onClose, model, onConfirm, isScheduling, submitForApproval = false }) {
  const { t } = useTranslation()
  const canChooseControls = canDo('jobs.create') || submitForApproval
  const { data: printersData, isFetching: checkingPrinters, error: printerError } = useQuery({
    queryKey: ['printers', 'active'],
    queryFn: () => printers.list(true),
    ...(model?.fileId && { staleTime: 0 }),
    enabled: isOpen && canChooseControls
  })
  const { data: variantsData } = useQuery({
    queryKey: ['model-variants', model?.id],
    queryFn: () => models.getVariants(model.id),
    enabled: isOpen && !!model?.id
  })
  const { data: modelPayload, isLoading: loadingPayload, error: payloadError } = useQuery({
    queryKey: ['model-schedule-options', model?.id],
    queryFn: () => models.scheduleOptions(model.id),
    enabled: isOpen && !!model?.id,
    staleTime: 0,
  })
  // A tied return can be a different file from the model's current scheduling default.
  const payloadOptions = model?.fileId
    ? { print_file_id: model.fileId, payload_sha256: undefined, plate_indices: [] }
    : modelPayload
  const { data: plateData, isLoading: loadingPlates, error: plateError } = useQuery({
    queryKey: ['model-plates', model?.id], queryFn: () => models.plates(model.id), enabled: isOpen && canChooseControls && canDo('models.plates') && !!model?.id, staleTime: 0,
  })
  useEffect(() => {
    const indices = modelPayload?.plate_indices || []
    if (indices.length) setScheduleOpts(prev => ({ ...prev, plate_index: indices.includes(prev.plate_index) ? prev.plate_index : indices[0] }))
  }, [modelPayload])
  const boundPrinter = model?.targetPrinterId ?? plateData?.target_printer_id
  const [selectedPrinter, setSelectedPrinter] = useState(null)
  // True once the person picks a printer or Auto-assign: a single fitting printer is then never put back.
  const [printerChosen, setPrinterChosen] = useState(false)
  const [scheduleOpts, setScheduleOpts] = useState({ priority: 3, quantity: 1 as number | string, due_date: '', notes: '', hold: false, plate_index: null })

  useEffect(() => {
    if (isOpen) {
      setSelectedPrinter(model?.initialPrinterId ?? null)
      setPrinterChosen(false)
      setScheduleOpts({ priority: 3, quantity: 1 as number | string, due_date: '', notes: '', hold: false, plate_index: model?.selectedPlateIndex ?? null })
    }
  }, [isOpen, model?.id, model?.selectedPlateIndex, model?.initialPrinterId, model?.fileId])

  useEffect(() => {
    if (isOpen && boundPrinter) setSelectedPrinter(boundPrinter)
  }, [boundPrinter, isOpen, model?.id])
  const activePrinters = printersData?.filter(p => p.is_active && (!boundPrinter || p.id === boundPrinter)) || []
  const variants = variantsData?.variants || []
  // The printers this file runs on, as the server counts them with the scheduler's checks.
  const fit = variantsData?.printer_fit
  const onlyFit = fit?.count === 1 && fit.printers.length === 1 ? fit.printers[0].id : null
  useEffect(() => {
    // Exactly one printer fits and nothing has been chosen: select it.
    if (!isOpen || printerChosen || boundPrinter || selectedPrinter !== null || onlyFit === null) return
    if (printersData?.some(p => p.is_active && p.id === onlyFit)) setSelectedPrinter(onlyFit)
  }, [isOpen, printerChosen, boundPrinter, selectedPrinter, onlyFit, printersData])
  const choosePrinter = (id) => { setPrinterChosen(true); setSelectedPrinter(id) }
  const variantProfiles = new Set(variants.map(v => v.printer_model?.toLowerCase()).filter(p => p && p !== 'unknown'))
  const hasMatch = (printer) => {
    if (fit) return fit.printers.some(p => p.id === printer.id)
    if (!printer.model) return false
    const pm = printer.model.toLowerCase()
    for (const profile of variantProfiles) {
      if (pm.includes(profile)) return true
    }
    return false
  }
  const sortedPrinters = [...activePrinters].sort((a,b) => Number(hasMatch(b)) - Number(hasMatch(a)))
  const canMapFilaments = canChooseControls && supportsFilamentMapping(activePrinters.find(p => p.id === selectedPrinter))
  const { data: mappingFile, isLoading: mappingLoading, isError: mappingError } = useQuery({
    queryKey: ['schedule-ams', payloadOptions?.print_file_id, selectedPrinter],
    queryFn: () => printFiles.get(payloadOptions!.print_file_id!, selectedPrinter),
    enabled: isOpen && canMapFilaments && !!payloadOptions?.print_file_id,
  })
  const mapping = useAmsMapping(mappingFile?.ams_preview, `${model?.id}:${payloadOptions?.print_file_id}:${selectedPrinter}`)


  const confirm = () => onConfirm(canChooseControls ? selectedPrinter : null, {
    quantity: Number(scheduleOpts.quantity),
    due_date: scheduleOpts.due_date ? scheduleOpts.due_date + 'T00:00:00Z' : null,
    notes: scheduleOpts.notes || null,
    print_file_id: payloadOptions?.print_file_id,
    payload_sha256: payloadOptions?.payload_sha256,
    ...(canChooseControls && { priority: scheduleOpts.priority, hold: scheduleOpts.hold, plate_index: scheduleOpts.plate_index }),
    ...(canMapFilaments && mapping.value && { ams_mapping: mapping.value }),
  })

  if (!model) return null

  const filePrinterBlocked = model.fileId && (checkingPrinters || !printersData || !!printerError ||
    (selectedPrinter === null ? !printerChosen : !activePrinters.some(p => p.id === selectedPrinter)))
  let printerNotice = ''
  if (model.fileId && printersData) {
    const planned = printersData.find(p => p.id === model.initialPrinterId)
    if (!planned?.is_active) {
      printerNotice = t('plans.printerUnavailable', { printer: planned?.name || t('jobs.printer_id', { id: model.initialPrinterId }) })
    } else if (selectedPrinter !== planned.id && (selectedPrinter !== null || printerChosen)) {
      const selection = selectedPrinter === null ? t('jobForm.auto_assign')
        : printersData.find(p => p.id === selectedPrinter)?.name || t('jobs.printer_id', { id: selectedPrinter })
      printerNotice = t('plans.differentPrinter', { printer: planned.name, selection })
    }
  }

  return (
    <Modal isOpen={isOpen} onClose={onClose} title={t('library.schedule_print')} size="md">
      {(payloadError || plateError || (model.fileId && printerError)) && <p role="alert">{t('library.unable_to_load_scheduling_details_refresh')}</p>}
      <p className="text-sm break-all text-[var(--brand-muted)] mb-2">{model.name}</p>
      {model.fileId && <p className="text-sm mb-2">{t('plans.firstPlate')}</p>}
      {printerNotice && <p role="alert" className="text-sm mb-2 font-medium break-words">{printerNotice}</p>}
      {boundPrinter && <p className="text-sm mb-2">{t('library.bound_to_printer_number', { number: boundPrinter })}</p>}

        {variants.length > 0 && (
          <div className="flex flex-col gap-1.5 mb-3">
            {variants.map(v => (
              <div key={v.id} className="flex flex-wrap items-center gap-1">
                <span className="px-2 py-0.5 bg-blue-500/20 text-blue-300 rounded-md text-xs">{v.printer_model}</span>
                {v.bed_x_mm != null && v.bed_y_mm != null && (
                  <span className="px-2 py-0.5 bg-[var(--brand-card-border)]/60 text-[var(--brand-text-secondary)] rounded-md text-xs">{v.bed_x_mm}x{v.bed_y_mm}mm</span>
                )}
                {v.compatible_api_types === 'bambu' ? (
                  <span className="px-2 py-0.5 bg-blue-600/20 text-blue-400 rounded-md text-xs">{t('library.bambu_only')}</span>
                ) : v.compatible_api_types ? (
                  <span className="px-2 py-0.5 bg-green-600/20 text-green-400 rounded-md text-xs">Moonraker / PrusaLink</span>
                ) : null}
                {fileFactLabels(v.file_facts, t).map(label => (
                  <span key={label} className="px-2 py-0.5 bg-[var(--brand-card-border)]/60 text-[var(--brand-text-secondary)] rounded-md text-xs">{label}</span>
                ))}
                {v.bed_x_mm == null && !v.compatible_api_types && (
                  <span title={t('library.no_slicer_metadata_re_upload_to')} className="text-yellow-500 flex items-center">
                    <AlertTriangle size={12} />
                  </span>
                )}
              </div>
            ))}
          </div>
        )}

        {model.thumbnail_b64 && (
          <div className="h-32 bg-[var(--brand-content-bg)] rounded-md mb-4 flex items-center justify-center overflow-hidden">
            <img src={`data:image/png;base64,${model.thumbnail_b64}`} alt={model.name} className="h-full object-contain" />
          </div>
        )}

        <div className="flex items-center gap-4 text-sm text-[var(--brand-muted)] mb-4">
          {model.build_time_hours && (
            <div className="flex items-center gap-1">
              <Clock size={14} />
              <span>{formatHours(model.build_time_hours, t)}</span>
            </div>
          )}
          {model.total_filament_grams > 0 && (
            <div className="flex items-center gap-1">
              <Scale size={14} />
              <span>{model.total_filament_grams}g</span>
            </div>
          )}
          {model.default_filament_type && (
            <div className="flex items-center gap-1">
              <Palette size={14} />
              <span>{model.default_filament_type}</span>
            </div>
          )}
        </div>

        {!model.fileId && <>
        <div className="grid grid-cols-2 gap-3 mb-4">
          {canChooseControls && <div>
            <label className="block text-xs text-[var(--brand-muted)] mb-1">{t('jobForm.priority')}</label>
            <select value={scheduleOpts.priority} onChange={(e) => setScheduleOpts(prev => ({ ...prev, priority: Number(e.target.value) }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm">
              <option value={1}>{t('jobAction.1_highest')}</option>
              <option value={2}>{t('jobAction.2_high')}</option>
              <option value={3}>{t('jobAction.3_normal')}</option>
              <option value={4}>{t('jobAction.4_low')}</option>
              <option value={5}>{t('jobAction.5_lowest')}</option>
            </select>
          </div>}
          <div>
            <label className="block text-xs text-[var(--brand-muted)] mb-1">{t('jobForm.quantity')}</label>
            <input type="number" min="1" value={scheduleOpts.quantity} onChange={(e) => setScheduleOpts(prev => ({ ...prev, quantity: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm" />
          </div>
        </div>
        <div className="mb-4">
          <label className="block text-xs text-[var(--brand-muted)] mb-1">{t('jobForm.due_date_optional')}</label>
          <input type="date" value={scheduleOpts.due_date} onChange={(e) => setScheduleOpts(prev => ({ ...prev, due_date: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm" />
        </div>
        <div className="mb-4">
          <label className="block text-xs text-[var(--brand-muted)] mb-1">{t('spoolForm.notes')}</label>
          <textarea value={scheduleOpts.notes} onChange={(e) => setScheduleOpts(prev => ({ ...prev, notes: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm" rows={2} />
        </div>

        </>}

        {/* Plate selector for multi-plate files */}
        {canChooseControls && (() => {
          const plateIndices = payloadOptions?.plate_indices || []
          const summaries = plateData?.plates || plateIndices.map(i => ({ plate_index: i, is_sliced: true }))
          if (!summaries.length) return null
          return (
            <div className="mb-4">
              <label className="block text-xs text-[var(--brand-muted)] mb-1">{t('library.plate')}</label>
              <div className="flex flex-wrap gap-2">
                {summaries.map(plate => { const i = plate.plate_index; return (
                  <button
                    key={i}
                    type="button"
                    disabled={!plate.is_sliced || !plateIndices.includes(i)}
                    onClick={() => setScheduleOpts(prev => ({ ...prev, plate_index: i }))}
                    className={clsx('px-3 py-1 rounded text-xs border transition-colors',
                      scheduleOpts.plate_index === i
                        ? 'border-[var(--brand-primary)] bg-[var(--brand-primary)]/10 text-[var(--brand-primary)]'
                        : 'border-[var(--brand-card-border)] text-[var(--brand-muted)] hover:border-[var(--brand-card-border)]'
                    )}
                  >
                    {t('library.plate_number', { number: i + 1 })} — {plate.is_sliced ? `${plate.print_time_seconds != null ? formatHours(plate.print_time_seconds / 3600, t) : t('library.time_unknown')} · ${plate.filament_grams != null ? plate.filament_grams + ' g' : t('library.filament_unknown')}` : t('library.requires_slicing')}
                  </button>
                )})}
              </div>
            </div>
          )
        })()}

        {canChooseControls && <>
        <p className="text-sm text-[var(--brand-muted)] mb-2">{t('library.assign_to_printer')}</p>
        <div className="flex flex-wrap gap-2 mb-6">
          <button
            disabled={!!boundPrinter}
            onClick={() => choosePrinter(null)}
            className={clsx('px-3 py-1.5 rounded-md border text-sm transition-colors',
              selectedPrinter === null ? 'border-[var(--brand-primary)] bg-[var(--brand-primary)]/10 text-[var(--brand-primary)]' : 'border-[var(--brand-card-border)] hover:border-[var(--brand-card-border)]'
            )}
          >
            {t('jobForm.auto_assign')}
          </button>
          {sortedPrinters.map(p => {
            const compat = hasMatch(p)
            return (
              <button
                key={p.id}
                onClick={() => choosePrinter(p.id)}
                className={clsx('px-3 py-1.5 rounded-md border text-sm transition-colors flex items-center gap-1.5',
                  selectedPrinter === p.id ? 'border-[var(--brand-primary)] bg-[var(--brand-primary)]/10 text-[var(--brand-primary)]' : 'border-[var(--brand-card-border)] hover:border-[var(--brand-card-border)]',
                )}
                title={fit ? (compat ? t('library.this_file_runs_on_this_printer') : t('library.this_file_does_not_fit_this')) : compat ? t('library.has_matching_variant') : variants.length > 0 ? t('library.no_matching_variant') : ''}
              >
                {compat && <span className="w-1.5 h-1.5 rounded-full bg-green-400" />}
                {p.name}
              </button>
            )
          })}
          {activePrinters.length === 0 && (
            <p className="text-xs text-[var(--brand-muted)] py-1">{t('library.no_active_printers_found')}</p>
          )}
        </div>

      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={scheduleOpts.hold} onChange={e => setScheduleOpts(prev => ({ ...prev, hold: e.target.checked }))} />{t('library.hold_for_planned_filament_load')}</label>
        </>}
      {payloadError && <p role="alert" className="text-red-400 text-sm mb-3">{t('library.scheduling_options_could_not_be_loaded', { message: requestMessage(payloadError, t) })}</p>}
      {canMapFilaments && payloadOptions?.print_file_id && <AmsMappingEditor planned={scheduleOpts.hold} preview={mappingFile?.ams_preview} loading={mappingLoading} error={mappingError} {...mapping} />}
      <div data-modal-footer className="flex justify-end gap-3">
        <button onClick={onClose} disabled={isScheduling} className="px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-sm transition-colors">{t('common.cancel')}</button>
        <button onClick={confirm} disabled={isScheduling || filePrinterBlocked || (canMapFilaments && (mappingLoading || mappingError || (mapping.enabled && !mapping.valid))) || loadingPayload || loadingPlates || !!payloadError || !!plateError || (canChooseControls && !!payloadOptions?.plate_indices?.length && !payloadOptions.plate_indices.includes(scheduleOpts.plate_index)) || !Number.isInteger(Number(scheduleOpts.quantity)) || Number(scheduleOpts.quantity) < 1} className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md text-sm transition-colors">
          {isScheduling ? t('library.scheduling') : t('jobForm.create_job')}
        </button>
      </div>
    </Modal>
  )
}

export default function Models() {
  const { t } = useTranslation()
  const [pricingBefore, pricingAfter] = t('library.link_to_see_cost_and_price').split('{link}')
  const org = useOrg()
  const queryClient = useQueryClient()
  const [showModal, setShowModal] = useState(false)
  const [editingModel, setEditingModel] = useState(null)
  const [scheduleModel, setScheduleModel] = useState(null)
  const [viewerModelId, setViewerModelId] = useState(null)
  const [viewerModelName, setViewerModelName] = useState('')
  const [searchParams, setSearchParams] = useSearchParams()
  const [categoryFilter, _setCategoryFilter] = useState(() => searchParams.get('category') || '')
  const [showFavoritesOnly, _setShowFavoritesOnly] = useState(() => searchParams.get('favorites') === 'true')
  const [revisionModel, setRevisionModel] = useState(null)
  const [searchQuery, _setSearchQuery] = useState(() => searchParams.get('q') || '')
  const [deleteConfirm, setDeleteConfirm] = useState(null)
  const [libraryFilters, setLibraryFilters] = useState(EMPTY_FILTERS)
  const [platesModel, setPlatesModel] = useState(null)

  const updateSearchParams = useCallback((updates: Record<string, string>) => {
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      Object.entries(updates).forEach(([key, value]) => {
        if (value && value !== '' && value !== 'false') {
          next.set(key, value)
        } else {
          next.delete(key)
        }
      })
      return next
    }, { replace: true })
  }, [setSearchParams])

  const setCategoryFilter = useCallback((value) => {
    _setCategoryFilter(value)
    updateSearchParams({ category: value })
  }, [updateSearchParams])

  const setShowFavoritesOnly = useCallback((value) => {
    _setShowFavoritesOnly(value)
    updateSearchParams({ favorites: value ? 'true' : '' })
  }, [updateSearchParams])

  const setSearchQuery = useCallback((value) => {
    _setSearchQuery(value)
    updateSearchParams({ q: value })
  }, [updateSearchParams])

  const { data: modelsData, isLoading, error: modelsError, refetch } = useQuery({ queryKey: ['models', categoryFilter, org.orgId, libraryFilters], queryFn: () => models.listWithPricing(categoryFilter || null, org.orgId, libraryFilters) })
  // Costs and prices are shown only once someone has saved pricing settings; before that they
  // are generic defaults. Nothing is shown until the settings have actually loaded (while they
  // load, or if the request fails, the answer is not known). An older server whose answer does
  // not say is treated as configured.
  const { data: pricingSettings } = useQuery({ queryKey: ['pricing-config'], queryFn: () => pricingConfig.get(), staleTime: 60000 })
  const [statsOpen, setStatsOpen] = useState(() => { try { return localStorage.getItem('odin.models.stats') === '1' } catch { return false } })
  const pricingConfigured = pricingIsConfigured(pricingSettings)
  // Pro: what each model's completed prints actually cost per piece (shown from 3 prints with full cost records).
  const { hasFeature } = useLicense()
  const analyticsLicensed = hasFeature('analytics')
  const { data: costPerPrint } = useQuery({ queryKey: ['cost-per-print', 'model'], queryFn: () => analytics.costPerPrint('model'), enabled: analyticsLicensed && pricingConfigured, retry: false, staleTime: 60000 })
  const actualCosts = analyticsLicensed && pricingConfigured && Array.isArray(costPerPrint?.rows) ? costPerPrint.rows : []
  const { data: principal } = useQuery<{ role: string }>({ queryKey: ['auth', 'me'], enabled: false })
  const isViewer = principal?.role === 'viewer'
  const { data: approvalSetting } = useQuery({ queryKey: ['approval-setting'], queryFn: () => getApprovalSetting(), enabled: isViewer })
  const submitForApproval = isViewer && !!approvalSetting?.require_job_approval

  const fileId = Number(searchParams.get('scheduleFile'))
  const initialPrinterId = Number(searchParams.get('printer'))
  const planner = hasFeature('plate_planner') && canDo('plate_plans.manage')
  const openFile = planner && fileId > 0 && initialPrinterId > 0 && canDo('upload.schedule') && canDo('jobs.create')
  const file = useQuery({
    queryKey: ['print-file', fileId], queryFn: () => printFiles.get(fileId), enabled: openFile, retry: false, staleTime: 0,
  })
  useEffect(() => {
    if (!openFile || !file.data || file.isFetching || file.error) return
    setScheduleModel({ fileId, name: displayName(file.data, t('common.unnamed_print')), initialPrinterId, targetPrinterId: file.data.target_printer_id })
    updateSearchParams({ scheduleFile: '', printer: '' })
  }, [openFile, fileId, initialPrinterId, file.data, file.isFetching, file.error, updateSearchParams, t])

  // Auto-open schedule modal if ?schedule=modelId is present
  useEffect(() => {
    const scheduleId = searchParams.get('schedule')
    if (scheduleId && modelsData) {
      const model = modelsData.find(m => m.id === parseInt(scheduleId))
      if (model) {
        setScheduleModel(model)
        setSearchParams(prev => {
          const next = new URLSearchParams(prev)
          next.delete('schedule')
          return next
        }, { replace: true })
      }
    }
  }, [searchParams, modelsData, setSearchParams])
  const createModel = useMutation({
    mutationFn: models.create,
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['models'] }); toast.success(t('library.model_created')) },
    onError: (err) => toast.error(t('library.create_model_failed_message', { message: requestMessage(err, t) })),
  })
  const updateModel = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Parameters<typeof models.update>[1] }) => models.update(id, data),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['models'] }); toast.success(t('library.model_updated')) },
    onError: (err) => toast.error(t('library.update_model_failed_message', { message: requestMessage(err, t) })),
  })
  const deleteModel = useMutation({
    mutationFn: models.delete,
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['models'] }); toast.success(t('library.model_deleted')) },
    onError: (err) => toast.error(t('library.delete_model_failed_message', { message: requestMessage(err, t) })),
  })
  const scheduleMutation = useMutation({
    mutationFn: async ({ modelId, fileId, printerId, options }: { modelId?: number; fileId?: number; printerId?: number; options: Parameters<typeof models.schedule>[2] }) => {
      if (fileId) await printFiles.schedule(fileId, printerId, { hold: options.hold, ams_mapping: options.ams_mapping })
      else await models.schedule(modelId, printerId, options)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['jobs'] })
      if (scheduleModel?.fileId) queryClient.invalidateQueries({ queryKey: ['print-files'] })
      setScheduleModel(null)
      toast.success(submitForApproval ? t('upload.approval') : t('library.job_created_find_it_on_the'))
    },
    onError: (err) => toast.error(t('library.schedule_failed_message', { message: requestMessage(err, t) })),
  })

  const handleSubmit = (data, modelId) => { if (modelId) { updateModel.mutate({ id: modelId, data }) } else { createModel.mutate(data) } }
  const handleEdit = (model) => { setEditingModel(model); setShowModal(true) }
  const handleDelete = (modelId) => {
    setDeleteConfirm(modelId)
  }
  const handleScheduleClick = (model) => { setScheduleModel(model) }
  const handleToggleFavorite = async (model) => {
    await updateModel.mutateAsync({ id: model.id, data: { is_favorite: !model.is_favorite } })
  }
  const handleScheduleConfirm = (printerId, options) => {
    if (scheduleModel) {
      scheduleMutation.mutate({ modelId: scheduleModel.id, fileId: scheduleModel.fileId, printerId, options })
    }
  }

  const categories = [...new Set(modelsData?.map(m => m.category).filter(Boolean))]

  // Count models per category
  const categoryCounts = {}
  modelsData?.forEach(m => { if (m.category) categoryCounts[m.category] = (categoryCounts[m.category] || 0) + 1 })
  const favCount = modelsData?.filter(m => m.is_favorite).length || 0
  const libraryStatsAvailable = !!modelsData?.length && modelsData.every(m => m.job_statistics != null)
  const libraryHours = modelsData?.reduce((sum, m) => sum + (m.job_statistics?.actual_print_hours ?? 0), 0) ?? 0
  const libraryUnknown = modelsData?.reduce((sum, m) => sum + (m.job_statistics?.unknown_timing_job_count ?? 0), 0) ?? 0
  const mostPrinted = libraryStatsAvailable ? [...modelsData].filter(m => m.job_statistics.completed_job_count > 0)
    .sort((a, b) => b.job_statistics.completed_job_count - a.job_statistics.completed_job_count || a.id - b.id)[0] : null

  // Filter by search query
  const selectedModelId = searchParams.get('model')
  const filteredModels = modelsData?.filter(m => {
    if (selectedModelId !== null && Number(selectedModelId) !== m.id) return false
    if (showFavoritesOnly && !m.is_favorite) return false
    if (searchQuery && ![m.name, m.default_filament_type].some(value =>
      value?.toLowerCase().includes(searchQuery.toLowerCase()))) return false
    return true
  })

  const statisticsAvailable = filteredModels?.every(m => m.job_statistics != null) ?? false
  const selectedStats = filteredModels?.reduce((sum, m) => ({
    jobs: sum.jobs + (m.job_statistics?.completed_job_count ?? 0),
    hours: sum.hours + (m.job_statistics?.actual_print_hours ?? 0),
    unknown: sum.unknown + (m.job_statistics?.unknown_timing_job_count ?? 0),
  }), { jobs: 0, hours: 0, unknown: 0 }) ?? { jobs: 0, hours: 0, unknown: 0 }

  return (
    <div className="p-4 md:p-6">
      <PageHeader icon={Box} title={t('nav.models')} subtitle={t('library.print_model_library')}>
        {planner && (
          <Link to="/plate-plans" className="rounded-md border border-[var(--brand-card-border)] px-3 py-2 text-sm">{t('nav.plate_plans')}</Link>
        )}
        {canDo('models.create') && (
          <Button icon={Plus} onClick={() => { setEditingModel(null); setShowModal(true) }}>
            {t('library.add_model')}
          </Button>
        )}
      </PageHeader>

      {openFile && file.error && <p role="alert">{requestMessage(file.error, t)}</p>}
      {/* Prompt only when the server confirms pricing has never been saved. */}
      {pricingSettings?.configured === false && canDo('settings.edit') && (
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4" data-testid="pricing-prompt">
          {pricingBefore}<Link to="/calculator" className="text-[var(--brand-primary)] hover:underline">{t('library.set_up_pricing')}</Link>{pricingAfter}
        </p>
      )}

      {/* Search */}
      <SearchInput
        value={searchQuery}
        onChange={(e) => setSearchQuery(e.target.value)}
        placeholder={t('library.search_models')}
        className="max-w-md mb-4"
      />

      <ModelSearchFilters value={libraryFilters} onChange={setLibraryFilters} resultCount={isLoading || modelsError ? null : (modelsData?.length ?? null)} />

      {categories.length > 0 && (
        <div className="flex flex-wrap gap-2 mb-4 md:mb-6 items-center">
          <TabBar
            tabs={[
              { value: '', label: t('alerts.all'), count: modelsData?.length || 0 },
              ...categories.map(cat => ({
                value: cat,
                label: cat,
                count: categoryCounts[cat] || 0,
              })),
            ]}
            active={categoryFilter}
            onChange={(val) => setCategoryFilter(val)}
          />
          <Button
            variant={showFavoritesOnly ? 'warning' : 'secondary'}
            size="sm"
            icon={Star}
            onClick={() => setShowFavoritesOnly(!showFavoritesOnly)}
          >
            {t('library.favorites_count', { count: favCount })}
          </Button>
        </div>
      )}

      {/* Library statistics sit behind a fold so the page opens on the models themselves. The
          choice is remembered. */}
      {modelsData?.length > 0 && (
        <details className="mb-4" open={statsOpen} onToggle={e => { const open = (e.currentTarget as HTMLDetailsElement).open; setStatsOpen(open); try { localStorage.setItem('odin.models.stats', open ? '1' : '0') } catch { /* not remembered */ } }}>
          <summary className="cursor-pointer text-sm text-[var(--brand-text-secondary)] mb-3">{t('library.library_statistics')}</summary>
      {/* Model Library Summary */}
      {modelsData?.length > 0 && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2 md:gap-3 mb-6">
          <StatCard label={t('nav.models')} value={modelsData.length} icon={Box} color="blue" />
          <StatCard label={t('models.favorites')} value={modelsData.filter(m => m.is_favorite).length} icon={Star} color="amber" />
          <StatCard label={t('library.categories')} value={categories.length} color="green" />
          {pricingConfigured && <StatCard label={t('library.costed')} value={modelsData.filter(m => m.estimated_cost).length} color="purple" />}
          <StatCard label={t('library.total_print_hours')} value={!libraryStatsAvailable ? t('camera.unavailable') : libraryUnknown && libraryHours === 0 ? t('common.unknown') : t('library.hours', { value: libraryHours.toFixed(1) })} icon={Clock} color="blue" />
          <StatCard label={t('library.most_printed')} value={!libraryStatsAvailable ? t('camera.unavailable') : mostPrinted ? <span className="block break-words text-sm" title={mostPrinted.name}>{mostPrinted.name}</span> : t('common.none')} subtitle={mostPrinted ? t('library.count_completed_jobs', { count: mostPrinted.job_statistics.completed_job_count }) : undefined} icon={PrinterIcon} color="green" />
        </div>
      )}
      {modelsData?.length > 0 && <p className="text-xs text-[var(--brand-muted)] mb-4">{t('library.totals_count_the_finished_prints_you')}{libraryStatsAvailable && libraryUnknown > 0 ? t('library.timing_is_unknown_for_count_completed', { count: libraryUnknown }) : ''}</p>}

      {modelsData?.length > 0 && (
        <div className="mb-6" aria-label={t('library.selected_model_job_statistics')}>
          <p className="text-xs text-[var(--brand-muted)] mb-2">{t('library.finished_prints_for_the_models_shown')}</p>
          <div className="grid grid-cols-2 gap-2 md:gap-3">
            <StatCard label={t('library.completed_jobs')} value={statisticsAvailable ? selectedStats.jobs : t('camera.unavailable')} icon={PrinterIcon} color="green" />
            <StatCard label={t('library.actual_print_hours')} value={!statisticsAvailable ? t('camera.unavailable') : selectedStats.unknown > 0 && selectedStats.hours === 0 ? t('common.unknown') : t('library.hours', { value: selectedStats.hours.toFixed(1) })} icon={Clock} color="blue" />
          </div>
          {statisticsAvailable && selectedStats.unknown > 0 && (
            <p className="text-xs text-[var(--brand-muted)] mt-2">{t('library.timing_unknown_for_count_completed_jobs', { count: selectedStats.unknown })}</p>
          )}
        </div>
      )}

        </details>
      )}

      {selectedModelId !== null && <p className="mb-3">{t('library.showing_one_model')}{' '}
        {!isLoading && !modelsError && !modelsData?.some(m => m.id === Number(selectedModelId)) && <>{t('product.not_found').trimEnd()}{' '}</>}
        <button className="underline" onClick={() => updateSearchParams({ model: '' })}>{t('product.show_all')}</button></p>}
      {isLoading ? (
        <PageState kind="loading" className="text-center py-12 text-[var(--brand-muted)] text-sm">{t('library.loading_models')}</PageState>
      ) : modelsError ? (
        <PageState kind="error" role="alert" className="text-center py-12 text-sm">
          <p>{t('library.could_not_load_models_message', { message: requestMessage(modelsError, t) })}</p>
          <Button onClick={() => refetch()} className="mt-3">{t('common.retry')}</Button>
        </PageState>
      ) : modelsData?.length === 0 && activeFilterCount(libraryFilters) === 0 ? (
        <EmptyState
          icon={Upload}
          title={t('library.no_models_defined_yet')}
          description={t('library.upload_a_3mf_file_or_add')}
        >
          <Link to="/upload">
            <Button variant="success">{t('models.upload')}</Button>
          </Link>
          <Button onClick={() => setShowModal(true)}>{t('library.add_manually')}</Button>
        </EmptyState>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3 md:gap-4">
          {filteredModels?.map((model) => (
            <ModelCard key={model.id} pricingConfigured={pricingConfigured} actualCost={actualCosts.find(row => row.id === model.id)} model={model} onEdit={handleEdit} onDelete={handleDelete} onSchedule={handleScheduleClick} onToggleFavorite={handleToggleFavorite} onView3D={(m) => { setViewerModelId(m.id); setViewerModelName(m.name) }} onRevisions={(m) => setRevisionModel(m)} onPlates={(m) => setPlatesModel(m)} submitForApproval={submitForApproval} />
          ))}
        </div>
      )}

      <ModelModal isOpen={showModal} onClose={() => { setShowModal(false); setEditingModel(null) }} onSubmit={handleSubmit} editingModel={editingModel} />

      <ScheduleModal
        isOpen={!!scheduleModel}
        onClose={() => setScheduleModel(null)}
        model={scheduleModel}
        onConfirm={handleScheduleConfirm}
        isScheduling={scheduleMutation.isPending}
        submitForApproval={submitForApproval}
      />

      {viewerModelId && (
        <Suspense fallback={<PageState kind="loading" className="flex items-center justify-center p-8 text-[var(--brand-muted)]">{t('library.loading_3d_viewer')}</PageState>}>
          <ModelViewer
            modelId={viewerModelId}
            modelName={viewerModelName}
            onClose={() => { setViewerModelId(null); setViewerModelName('') }}
          />
        </Suspense>
      )}

      {platesModel && (
        <ModelPlatesPanel modelId={platesModel.id} modelName={platesModel.name} onClose={() => setPlatesModel(null)} />
      )}

      {revisionModel && (
        <ModelRevisionPanel
          modelId={revisionModel.id}
          modelName={revisionModel.name}
          onClose={() => setRevisionModel(null)}
        />
      )}

      <ConfirmModal
        open={!!deleteConfirm}
        onConfirm={() => { deleteModel.mutate(deleteConfirm); setDeleteConfirm(null) }}
        onCancel={() => setDeleteConfirm(null)}
        title={t('library.delete_model')}
        message={t('library.permanently_delete_this_model_and_its')}
        confirmText={t('library.delete_model')}
        confirmVariant="danger"
      />
    </div>
  )
}
