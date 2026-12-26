import { useTranslation } from '../../contexts/I18nContext'
import { JobStartFields, jobTimeValues } from './JobStartFields'
import { JobAmsMappingPanel } from './JobAmsMapping'
import { useState, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle } from 'lucide-react'
import clsx from 'clsx'
import { modelRevisions } from '../../api'
import { localizedPriorities } from './jobUtils'
import { Modal } from '../ui'

function BedMismatchWarning({ modelId, printerId, modelsData, printersData }: { modelId: any; printerId: any; modelsData: any[]; printersData: any[] }) {
  const { t } = useTranslation()
  if (!modelId || !printerId || !modelsData || !printersData) return null
  const model = modelsData.find(m => m.id === Number(modelId))
  const printer = printersData.find(p => p.id === Number(printerId))
  if (!model || !printer) return null
  const modelX = model.bed_x_mm
  const modelY = model.bed_y_mm
  const printerX = printer.bed_x_mm
  const printerY = printer.bed_y_mm
  if (modelX == null || modelY == null || printerX == null || printerY == null) return null
  const TOLERANCE = 2
  if (modelX <= printerX + TOLERANCE && modelY <= printerY + TOLERANCE) return null
  return (
    <div className="flex items-start gap-2 p-3 bg-yellow-900/30 border border-yellow-700/40 rounded-md text-xs text-yellow-300">
      <AlertTriangle size={14} className="mt-0.5 shrink-0 text-yellow-400" />
      <span>
        {t('jobForm.bed_warning', { modelX, modelY, printerX, printerY })}
      </span>
    </div>
  )
}

export function CreateJobModal({ isOpen, onClose, onSubmit, onSavePreset, modelsData, printersData }: { isOpen: boolean; onClose: () => void; onSubmit: (data: any) => void; onSavePreset?: (data: any) => void; modelsData?: any[]; printersData?: any[] }) {
  const { t } = useTranslation()
  const [formData, setFormData] = useState({
    item_name: '',
    model_id: '',
    model_revision_id: '',
    priority: 3,
    quantity: 1 as number | string,
    duration_hours: '',
    colors_required: '',
    notes: '',
    due_date: '',
    required_tags: '',
    printer_id: '',
    target_type: 'specific',
    target_filter: '',
  })
  const [presetName, setPresetName] = useState('')
  const [showPresetInput, setShowPresetInput] = useState(false)

  const { data: revisions } = useQuery({
    queryKey: ['model-revisions', formData.model_id],
    queryFn: () => modelRevisions.list(Number(formData.model_id)),
    enabled: !!formData.model_id,
  })

  const handleSubmit = (e) => {
    e.preventDefault()
    const tags = formData.required_tags ? formData.required_tags.split(',').map(t => t.trim()).filter(Boolean) : []
    onSubmit({
      ...formData,
      model_id: formData.model_id ? Number(formData.model_id) : null,
      model_revision_id: formData.model_revision_id ? Number(formData.model_revision_id) : null,
      duration_hours: formData.duration_hours ? Number(formData.duration_hours) : null,
      quantity: formData.quantity ? Number(formData.quantity) : 1,
      ...jobTimeValues(e.currentTarget),
      required_tags: tags,
      printer_id: formData.printer_id ? Number(formData.printer_id) : null,
      target_type: formData.target_type || 'specific',
      target_filter: formData.target_filter || null,
    })
    setFormData({ item_name: '', model_id: '', model_revision_id: '', priority: 3, quantity: 1, duration_hours: '', colors_required: '', notes: '', due_date: '', required_tags: '', printer_id: '', target_type: 'specific', target_filter: '' })
    onClose()
  }

  const handleModelSelect = (modelId) => {
    const model = modelsData?.find(m => m.id === Number(modelId))
    setFormData(prev => ({
      ...prev,
      model_id: modelId,
      model_revision_id: '',
      item_name: model?.name || prev.item_name,
      duration_hours: model?.build_time_hours || prev.duration_hours,
      colors_required: model?.required_colors?.join(', ') || prev.colors_required,
    }))
  }

  return (
    <Modal isOpen={isOpen} onClose={onClose} title={t('jobForm.create_new_job')} size="lg">
      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.model_optional')}</label>
          <select value={formData.model_id} onChange={(e) => handleModelSelect(e.target.value)} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
            <option value="">{t('jobForm.select_a_model')}</option>
            {modelsData?.map(model => (
              <option key={model.id} value={model.id}>{model.name}</option>
            ))}
          </select>
        </div>
        {formData.model_id && revisions?.length > 0 && (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.revision')}</label>
            <select value={formData.model_revision_id} onChange={(e) => setFormData(prev => ({ ...prev, model_revision_id: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
              <option value="">{t('jobForm.latest')}</option>
              {revisions.map(rev => (
                <option key={rev.id} value={rev.id}>v{rev.revision_number}{rev.changelog ? ` — ${rev.changelog}` : ''}</option>
              ))}
            </select>
          </div>
        )}
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.required_name')}</label>
          <input type="text" required value={formData.item_name} onChange={(e) => setFormData(prev => ({ ...prev, item_name: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
        </div>
        <div className="grid grid-cols-3 gap-3">
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.priority')}</label>
            <select value={formData.priority} onChange={(e) => setFormData(prev => ({ ...prev, priority: Number(e.target.value) }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
              {localizedPriorities(t).map(opt => (
                <option key={opt.value} value={opt.value}>{opt.label}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.quantity')}</label>
            <input type="number" min="1" value={formData.quantity} onChange={(e) => setFormData(prev => ({ ...prev, quantity: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.duration_hours')}</label>
            <input type="number" step="0.5" value={formData.duration_hours} onChange={(e) => setFormData(prev => ({ ...prev, duration_hours: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
          </div>
        </div>
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.printer_target')}</label>
          <div className="flex gap-2 mb-2">
            {[
              { value: 'specific', label: t('jobForm.specific_printer') },
              { value: 'model', label: t('jobForm.any_model_type') },
              { value: 'protocol', label: t('jobForm.any_protocol') },
            ].map(opt => (
              <button
                key={opt.value}
                type="button"
                onClick={() => setFormData(prev => ({ ...prev, target_type: opt.value, printer_id: '', target_filter: '' }))}
                className={`px-3 py-1 rounded text-xs border transition-colors ${formData.target_type === opt.value ? 'border-[var(--brand-primary)] bg-[var(--brand-primary)]/10 text-[var(--brand-primary)]' : 'border-[var(--brand-card-border)] text-[var(--brand-text-secondary)] hover:border-[var(--brand-text-muted)]'}`}
              >
                {opt.label}
              </button>
            ))}
          </div>
          {formData.target_type === 'specific' && (
            <>
              <select value={formData.printer_id} onChange={(e) => setFormData(prev => ({ ...prev, printer_id: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
                <option value="">{t('jobForm.auto_assign')}</option>
                {printersData?.map(p => (
                  <option key={p.id} value={p.id}>{p.nickname || p.name}</option>
                ))}
              </select>
              <BedMismatchWarning modelId={formData.model_id} printerId={formData.printer_id} modelsData={modelsData} printersData={printersData} />
            </>
          )}
          {formData.target_type === 'model' && (
            <select value={formData.target_filter} onChange={(e) => setFormData(prev => ({ ...prev, target_filter: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
              <option value="">{t('jobForm.select_machine_type')}</option>
              {[...new Set((printersData || []).map(p => p.machine_type).filter(Boolean))].map(mt => (
                <option key={mt} value={mt}>{mt}</option>
              ))}
            </select>
          )}
          {formData.target_type === 'protocol' && (
            <select value={formData.target_filter} onChange={(e) => setFormData(prev => ({ ...prev, target_filter: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
              <option value="">{t('jobForm.select_protocol')}</option>
              {[...new Set((printersData || []).map(p => p.api_type).filter(Boolean))].map(pt => (
                <option key={pt} value={pt}>{pt}</option>
              ))}
            </select>
          )}
        </div>
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.colors_required')}</label>
          <input type="text" value={formData.colors_required} onChange={(e) => setFormData(prev => ({ ...prev, colors_required: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('jobForm.colors_example')} />
        </div>
        <JobStartFields dueLabel={t('jobForm.due_date_optional')} date={formData.due_date}
          setDate={due_date => setFormData(prev => ({ ...prev, due_date }))} />
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.printer_tags_optional')}</label>
          <input type="text" value={formData.required_tags} onChange={(e) => setFormData(prev => ({ ...prev, required_tags: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('jobForm.tags_example')} />
          <p className="text-xs text-[var(--brand-text-muted)] mt-0.5">{t('jobForm.tags_help')}</p>
        </div>
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('common.notes')}</label>
          <textarea value={formData.notes} onChange={(e) => setFormData(prev => ({ ...prev, notes: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" rows={2} />
        </div>
        <div data-modal-footer className="flex justify-end gap-3 pt-4">
          <button type="button" onClick={onClose} className="px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-sm">{t('common.cancel')}</button>
          {onSavePreset && formData.item_name && !showPresetInput && (
            <button
              type="button"
              onClick={() => { setPresetName(formData.item_name); setShowPresetInput(true) }}
              className="px-4 py-2 bg-amber-600 hover:bg-amber-500 rounded-md text-sm"
            >
              {t('jobForm.save_preset')}
            </button>
          )}
          {showPresetInput && (
            <div className="flex items-center gap-2">
              <input
                type="text"
                value={presetName}
                onChange={(e) => setPresetName(e.target.value)}
                className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm w-40"
                placeholder={t('jobForm.preset_name')}
                autoFocus
                onKeyDown={(e) => {
                  if (e.key === 'Escape') { setShowPresetInput(false); setPresetName('') }
                  if (e.key === 'Enter') {
                    e.preventDefault()
                    if (presetName.trim()) {
                      const tags = formData.required_tags ? formData.required_tags.split(',').map(t => t.trim()).filter(Boolean) : []
                      onSavePreset({
                        name: presetName.trim(),
                        model_id: formData.model_id ? Number(formData.model_id) : null,
                        item_name: formData.item_name,
                        priority: formData.priority,
                        duration_hours: formData.duration_hours ? Number(formData.duration_hours) : null,
                        colors_required: formData.colors_required || null,
                        required_tags: tags,
                        notes: formData.notes || null,
                      })
                      setShowPresetInput(false)
                      setPresetName('')
                    }
                  }
                }}
              />
              <button
                type="button"
                onClick={() => {
                  if (presetName.trim()) {
                    const tags = formData.required_tags ? formData.required_tags.split(',').map(t => t.trim()).filter(Boolean) : []
                    onSavePreset({
                      name: presetName.trim(),
                      model_id: formData.model_id ? Number(formData.model_id) : null,
                      item_name: formData.item_name,
                      priority: formData.priority,
                      duration_hours: formData.duration_hours ? Number(formData.duration_hours) : null,
                      colors_required: formData.colors_required || null,
                      required_tags: tags,
                      notes: formData.notes || null,
                    })
                    setShowPresetInput(false)
                    setPresetName('')
                  }
                }}
                className="px-3 py-2 bg-amber-600 hover:bg-amber-500 rounded-md text-sm"
              >
                {t('common.save')}
              </button>
            </div>
          )}
          <button type="submit" className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/80 rounded-md text-sm">{t('jobForm.create_job')}</button>
        </div>
      </form>
    </Modal>
  )
}

export function RejectModal({ isOpen, onClose, onSubmit }: { isOpen: boolean; onClose: () => void; onSubmit: (reason: string) => void }) {
  const { t } = useTranslation()
  const [reason, setReason] = useState('')

  const handleClose = () => { onClose(); setReason('') }

  return (
    <Modal isOpen={isOpen} onClose={handleClose} title={t('alerts.reject')} size="md">
      <div className="mb-4">
        <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.reason_required')}</label>
        <textarea
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder={t('jobForm.rejection_example')}
          className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm"
          rows={3}
          autoFocus
        />
      </div>
      <div data-modal-footer className="flex justify-end gap-3">
        <button onClick={handleClose} className="px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-sm">{t('common.cancel')}</button>
        <button
          onClick={() => { if (reason.trim()) { onSubmit(reason.trim()); setReason(''); onClose() } }}
          disabled={!reason.trim()}
          className="px-4 py-2 bg-red-600 hover:bg-red-500 disabled:opacity-50 rounded-md text-sm text-white"
        >
          {t('outcome.reject')}
        </button>
      </div>
    </Modal>
  )
}

const KEEP_PIN = '__keep_unresolved_pin__'

// The edit field shows the current explicit pin; a deleted/invalid pin is shown as such
// (never silently presented as "Any printer").
function pinFieldValue(job) {
  if (!job) return ''
  if (job.pinned_printer_id != null) return String(job.pinned_printer_id)
  if (job.pinned_printer_issue === 'pinned_printer_deleted' || job.pinned_printer_issue === 'pinned_target_invalid') return KEEP_PIN
  return ''
}

function numberChanged(value: number | string, saved: number | null) {
  return (value === '' || value == null ? null : Number(value)) !== (saved ?? null)
}

export function EditJobModal({ isOpen, onClose, onSubmit, job, printersData, modelsData }: { isOpen: boolean; onClose: () => void; onSubmit: (id: number, data: any) => void; job: any; printersData?: any[]; modelsData?: any[] }) {
  const { t } = useTranslation()
  const [formData, setFormData] = useState<Record<string, string | number> & { due_date?: string }>({})

  useEffect(() => {
    if (job) {
      setFormData({
        item_name: job.item_name || '',
        quantity: job.quantity ?? '',
        priority: job.priority ?? 3,
        duration_hours: job.duration_hours || '',
        colors_required: job.colors_list?.join(', ') || '',
        filament_type: job.filament_type || '',
        notes: job.notes || '',
        due_date: job.due_date ? job.due_date.split('T')[0] : '',
        pinned_printer_id: pinFieldValue(job),
      })
    }
  }, [job])

  const handleSubmit = (e) => {
    e.preventDefault()
    onSubmit(job.id, {
      item_name: formData.item_name,
      ...(formData.quantity !== '' && formData.quantity != null ? { quantity: Number(formData.quantity) } : {}),
      priority: Number(formData.priority),
      duration_hours: formData.duration_hours ? Number(formData.duration_hours) : null,
      colors_required: formData.colors_required || null,
      filament_type: formData.filament_type || null,
      notes: formData.notes || null,
      ...jobTimeValues(e.currentTarget, job),
      // Send a pin only when the user changed it: a printer id, or null for any printer.
      // An untouched field (including a deleted/invalid pin) is never sent, so model and
      // protocol targets and unresolved pins survive every other edit.
      ...(formData.pinned_printer_id !== pinFieldValue(job)
        ? { pinned_printer_id: formData.pinned_printer_id && formData.pinned_printer_id !== KEEP_PIN ? Number(formData.pinned_printer_id) : null }
        : {}),
    })
    onClose()
  }

  if (!job) return null

  return (
    <Modal isOpen={isOpen} onClose={onClose} title={t('jobForm.edit', { id: job.id })} size="lg">
      {isOpen && job.ams_mapping !== undefined && <JobAmsMappingPanel jobId={job.id} />}
      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.required_name')}</label>
          <input type="text" required value={formData.item_name} onChange={(e) => setFormData(prev => ({ ...prev, item_name: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.priority')}</label>
            <select value={formData.priority} onChange={(e) => setFormData(prev => ({ ...prev, priority: Number(e.target.value) }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
              {localizedPriorities(t).map(opt => (
                <option key={opt.value} value={opt.value}>{opt.label}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.quantity')}</label>
            <input aria-label={t('jobForm.quantity')} placeholder={job.quantity == null ? t('common.unknown') : undefined} type="number" min="1" value={formData.quantity} onChange={(e) => setFormData(prev => ({ ...prev, quantity: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
          </div>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.duration_hours')}</label>
            <input type="number" step="0.5" value={formData.duration_hours} onChange={(e) => setFormData(prev => ({ ...prev, duration_hours: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.pinned_printer')}</label>
            <select value={formData.pinned_printer_id} onChange={(e) => setFormData(prev => ({ ...prev, pinned_printer_id: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
              <option value="">{t('jobForm.any_printer')}</option>
              {pinFieldValue(job) === KEEP_PIN && (
                <option value={KEEP_PIN}>{job.pinned_printer_issue === 'pinned_printer_deleted' ? t('jobForm.deleted_printer_choose_another') : t('jobForm.invalid_pin_choose_a_printer')}</option>
              )}
              {printersData?.map(p => (
                <option key={p.id} value={p.id}>{p.nickname || p.name}</option>
              ))}
            </select>
            <BedMismatchWarning
              modelId={job?.model_id}
              printerId={formData.pinned_printer_id}
              modelsData={modelsData}
              printersData={printersData}
            />
          </div>
        </div>
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('jobForm.colors_required')}</label>
          <input type="text" value={formData.colors_required} onChange={(e) => setFormData(prev => ({ ...prev, colors_required: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('jobForm.colors_example')} />
        </div>
        <JobStartFields key={job.id} jobId={job.id} notBefore={job.not_before} due={job.due_date} dueLabel={t('jobForm.due_date')} date={formData.due_date}
          printChanged={numberChanged(formData.quantity, job.quantity) || numberChanged(formData.duration_hours, job.duration_hours || null)}
          setDate={due_date => setFormData(prev => ({ ...prev, due_date }))} />
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('common.notes')}</label>
          <textarea value={formData.notes} onChange={(e) => setFormData(prev => ({ ...prev, notes: e.target.value }))} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" rows={2} />
        </div>
        <div data-modal-footer className="flex justify-end gap-3 pt-4">
          <button type="button" onClick={onClose} className="px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-sm">{t('common.cancel')}</button>
          <button type="submit" className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/80 rounded-md text-sm">{t('filamentForm.save')}</button>
        </div>
      </form>
    </Modal>
  )
}
