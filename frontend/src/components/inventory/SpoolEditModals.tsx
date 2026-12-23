import { useTranslation } from '../../contexts/I18nContext'
import SpoolHistory from './SpoolHistory'
import OpenCatalogueSearch from './OpenCatalogueSearch'
import { usedLengthText } from './spoolLength'
import type { AddedCatalogueFilament } from '../../api/inventory'
import PrinterGramReading from './PrinterGramReading'
import { SpoolMatchNotice } from './RfidMatchNotice'
import SpoolTagsSection from './SpoolTagsSection'
import { materialLabel } from '../../utils/shared'
import CataloguePicker from './CataloguePicker'
import { useState } from 'react'
import { Modal } from '../ui'
import {
  CustomFieldsFormGroup,
  buildCustomFieldsPayload,
  useCustomFieldDraft,
  useCustomFieldDefinitions,
} from './CustomFieldsInputs'

// Match the existing exact material labels used by catalogue relabelling.
const catalogueMaterials = new Set('PLA PLA-S PLA-CF PLA-SILK PLA-MATTE PLA-AERO PETG PETG-CF PCTG ABS ABS-GF ASA TPU TPU-95A TPU-83A PA PA-CF PA-GF PA6 PA6-CF PA6-GF PA12-CF PC PC-ABS PC-CF PVA HIPS SUPPORT SUPPORT-W SUPPORT-G ASA-AERO ASA-CF PET-CF PPA-CF PPS-CF TPU-AMS'.split(' '))
function catalogueMaterial(value: unknown): string | null {
  if (typeof value !== 'string' || value.length > 32 || /[\x00-\x1f]/.test(value)) return null
  const material = value.trim().toUpperCase().replace(/_/g, '-')
  return catalogueMaterials.has(material) ? material : null
}

export function EditSpoolModal({ spool, filaments = [], onClose, onSave }: { spool: any; filaments?: any[]; onClose: () => void; onSave: (data: any) => void }) {
  const { t } = useTranslation()
  const [form, setForm] = useState({
    filament_id: String(spool?.filament_id || ''),
    remaining_weight_g: spool?.remaining_weight_g ?? '',
    spool_weight_g: spool?.spool_weight_g ?? '',
    pa_profile: spool?.pa_profile ?? '',
    low_stock_threshold_g: spool?.low_stock_threshold_g ?? 50,
    notes: spool?.notes || '',
    storage_location: spool?.storage_location || '',
    spoolman_spool_id: spool?.spoolman_spool_id ?? '',
  });

  const [error, setError] = useState('');
  const { data: spoolCustomDefs = [] } = useCustomFieldDefinitions('spool', { spool_id: spool.id })
  const { draft: customDraft, setDraft: setCustomDraft, farmTime } = useCustomFieldDraft(spoolCustomDefs, spool.custom_fields)

  const handleSubmit = (e) => {
    e.preventDefault();
    const threshold = Number(form.low_stock_threshold_g);
    if (String(form.low_stock_threshold_g).trim() === '' || !Number.isSafeInteger(threshold) || threshold < 0 || threshold > 2_147_483_647) {
      setError(t('spoolForm.invalid_threshold'));
      return;
    }
    const spoolmanText = String(form.spoolman_spool_id).trim();
    const spoolmanId = spoolmanText === '' ? null : Number(spoolmanText);
    if (spoolmanId !== null && (!Number.isSafeInteger(spoolmanId) || spoolmanId < 1)) {
      setError(t('spoolForm.invalid_id'));
      return;
    }
    const remainingText = String(form.remaining_weight_g).trim();
    const remaining = remainingText === '' ? null : Number(remainingText);
    if (remaining !== null && (!Number.isFinite(remaining) || remaining < 0)) {
      setError(t('spoolForm.invalid_weight'));
      return;
    }
    const coreText = String(form.spool_weight_g).trim();
    const core = coreText === '' ? null : Number(coreText);
    if ((core === null && spool.spool_weight_g != null) || (core !== null && (!Number.isFinite(core) || core < 0 || core > 10000))) {
      setError(t('spoolForm.invalid_tare'));
      return;
    }
    const { payload: customPayload, error: customError } = buildCustomFieldsPayload(
      spoolCustomDefs, customDraft, farmTime.zone, false, t
    );
    if (customError) {
      setError(customError);
      return;
    }
    onSave({
      id: spool.id,
      ...(form.filament_id !== String(spool.filament_id || '') ? { filament_id: Number(form.filament_id) } : {}),
      ...(core !== null && core !== spool.spool_weight_g ? { spool_weight_g: core } : {}),
      // Only a changed link is sent: an existing (possibly duplicate) link is not re-written.
      ...(spoolmanId !== (spool.spoolman_spool_id ?? null) ? { spoolman_spool_id: spoolmanId } : {}),
      pa_profile: form.pa_profile || null,
      low_stock_threshold_g: threshold,
      // A blank (not measured) or unchanged balance is never sent, so unknown is not overwritten with 0.
      ...(remaining !== null && remaining !== spool.remaining_weight_g ? { remaining_weight_g: remaining } : {}),
      notes: form.notes || null,
      storage_location: form.storage_location || null,
      ...(customPayload ? { custom_fields: customPayload } : {}),
    });
  };

  if (!spool) return null;

  const material = catalogueMaterial(spool.filament_material)
  const choices = filaments.filter(f => f.source !== 'spoolman' && (
    String(f.id).replace('lib_', '') === String(spool.filament_id) ||
    (f.catalogue_code != null && material !== null && catalogueMaterial(f.material) === material)
  ))
  if (!choices.some(f => String(f.id).replace('lib_', '') === String(spool.filament_id))) {
    choices.unshift({ id: spool.filament_id, brand: spool.filament_brand,
      name: spool.filament_name || t('spoolForm.current_filament'), material: spool.filament_material })
  }


  return (
    <Modal closeLabel={t('common.close')} isOpen={true} onClose={onClose} title={t('spoolForm.edit_title')} size="md">
      <div className="mb-4 p-3 [overflow-wrap:anywhere] bg-[var(--brand-input-bg)] rounded-md">
        <div className="flex items-center gap-3 mb-2">
          {spool.filament_color_hex && (
            <div
              className="w-8 h-8 rounded-full border border-[var(--brand-card-border)] shrink-0"
              style={{ backgroundColor: '#' + spool.filament_color_hex }}
            />
          )}
          <div>
            <div className="text-[var(--brand-text-secondary)] font-medium">
              {spool.filament_brand} {spool.filament_name}
            </div>
            <div className="text-xs text-[var(--brand-text-muted)] font-mono">{spool.qr_code}</div>
            {spool.pa_profile && <div className="text-xs text-[var(--brand-text-muted)]">{t('spoolForm.stored_pa')} <span>{spool.pa_profile}</span></div>}
          </div>
        </div>
      </div>

      <PrinterGramReading reading={spool.printer_reading} balance={spool.remaining_weight_g} />
      <SpoolMatchNotice spool={spool} onResolved={onClose} />
      <SpoolHistory key={spool.id} spoolId={spool.id} />
      <form onSubmit={handleSubmit} className="space-y-4">
        {filaments.length > 0 && <>
          <CataloguePicker filaments={choices} value={form.filament_id} onChange={filament_id => setForm({ ...form, filament_id })} />
          <p className="text-sm text-[var(--brand-text-muted)]">{t('spoolForm.same')}</p>
        </>}
        {error && <p role="alert" className="text-red-400 text-sm">{error}</p>}
        <div>
          <label htmlFor="spool-pa-profile" className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.profile')}</label>
          <input id="spool-pa-profile" type="text" maxLength={50} value={form.pa_profile}
            onChange={e => setForm({ ...form, pa_profile: e.target.value })}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]" />
        </div>
        <div>
          <label htmlFor="spool-spoolman-id" className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.spoolman_id')}</label>
          <input id="spool-spoolman-id" type="number" min="1" step="1" value={form.spoolman_spool_id}
            onChange={e => setForm({ ...form, spoolman_spool_id: e.target.value })}
            placeholder={t('spoolForm.blank')}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]" />
        </div>
        <div>
          <label htmlFor="spool-low-stock" className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.threshold')}</label>
          <input id="spool-low-stock" type="number" min="0" max="2147483647" step="1" required value={form.low_stock_threshold_g}
            onChange={e => setForm({ ...form, low_stock_threshold_g: e.target.value })}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]" />
        </div>
        <div>
          <label htmlFor="spool-remaining" className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.remaining_weight')}</label>
          <input
            type="number"
            step="any"
            min="0"
            id="spool-remaining"
            value={form.remaining_weight_g}
            onChange={(e) => setForm({ ...form, remaining_weight_g: e.target.value })}
            placeholder={t('spoolForm.not_measured')}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          />
          <div className="text-xs text-[var(--brand-text-muted)] mt-1">
            {t('spoolForm.initial', { weight: spool.initial_weight_g ?? '' })}{spool.remaining_length_mm != null ? t('spoolForm.remaining_length', { length: (spool.remaining_length_mm / 1000).toFixed(1), used: usedLengthText(spool, t) }) : ''}{spool.remaining_weight_g == null ? t('spoolForm.keep_unknown') : ''}
          </div>
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('spoolForm.direct')}</p>
        </div>

        <div>
          <label htmlFor="spool-core-weight" className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.core')}</label>
          <input id="spool-core-weight" type="number" min="0" max="10000" step="any" value={form.spool_weight_g}
            onChange={e => setForm({ ...form, spool_weight_g: e.target.value })}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]" />
          <div className="text-xs text-[var(--brand-text-muted)] mt-1">
            {t('spoolForm.core_help')}
          </div>
        </div>

        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.storage')}</label>
          <input
            type="text"
            value={form.storage_location}
            onChange={(e) => setForm({ ...form, storage_location: e.target.value })}
            placeholder={t('spoolForm.drawer')}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          />
        </div>

        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('common.notes')}</label>
          <input
            type="text"
            value={form.notes}
            onChange={(e) => setForm({ ...form, notes: e.target.value })}
            placeholder={t('spoolForm.any_notes')}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          />
        </div>

        <CustomFieldsFormGroup
          definitions={spoolCustomDefs}
          draft={customDraft}
          onChange={setCustomDraft}
          farmTime={farmTime}
          idPrefix="edit-spool"
        />

        <div data-modal-footer className="flex flex-wrap gap-3 pt-2">
          <button
            type="button"
            onClick={onClose}
            className="flex-1 px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-[var(--brand-text-secondary)]"
          >
            {t('common.cancel')}
          </button>
          <button
            type="submit"
            className="flex-1 px-4 py-2 bg-[var(--brand-primary)] hover:opacity-90 rounded-md text-white"
          >
            {t('common.save')}
          </button>
        </div>
      </form>
      <SpoolTagsSection
        key={spool.id}
        spoolId={spool.id}
        orgId={spool.org_id ?? null}
        initialTags={spool.tags}
        editable={spool.org_write_allowed !== false}
      />
    </Modal>
  );
}

function parseOptionalNumber(raw: string | number | null | undefined): number | null {
  const text = String(raw ?? '').trim()
  if (text === '') return null
  return Number(text)
}

function parseOptionalText(raw: string | null | undefined): string | null {
  const text = String(raw ?? '').trim()
  return text === '' ? null : text
}

function parseOptionalBool(raw: string): boolean | null {
  if (raw === 'true') return true
  if (raw === 'false') return false
  return null
}

function formatBoolSelect(val: boolean | null | undefined): string {
  if (val === true) return 'true'
  if (val === false) return 'false'
  return ''
}

export function EditFilamentModal({ filament, onClose, onSave }: { filament: any; onClose: () => void; onSave: (data: any) => void }) {
  const { t } = useTranslation()
  const [selected, setSelected] = useState<AddedCatalogueFilament | null>(null)
  const isCatalogue = !!filament?.catalogue_code
  const [detailsOpen, setDetailsOpen] = useState(false)
  const [formError, setFormError] = useState('')
  const [form, setForm] = useState({
    brand: filament?.brand || '',
    name: filament?.name || '',
    material: filament ? filament.material : 'PLA',
    color_hex: filament?.color_hex || '',
    cost_per_gram: filament?.cost_per_gram ?? '',
    density_g_cm3: filament?.density_g_cm3 ?? '',
    diameter_mm: filament?.diameter_mm ?? '',
    net_weight_g: filament?.net_weight_g ?? '',
    empty_spool_weight_g: filament?.empty_spool_weight_g ?? '',
    nozzle_temp_min_c: filament?.nozzle_temp_min_c ?? '',
    nozzle_temp_max_c: filament?.nozzle_temp_max_c ?? '',
    bed_temp_min_c: filament?.bed_temp_min_c ?? '',
    bed_temp_max_c: filament?.bed_temp_max_c ?? '',
    chamber_temp_c: filament?.chamber_temp_c ?? '',
    drying_temp_c: filament?.drying_temp_c ?? '',
    drying_hours: filament?.drying_hours ?? '',
    article_number: filament?.article_number || '',
    finish: filament?.finish || '',
    pattern: filament?.pattern || '',
    translucent: formatBoolSelect(filament?.translucent),
    glow: formatBoolSelect(filament?.glow),
    multi_color_direction: filament?.multi_color_direction || '',
  })
  const [multiColors, setMultiColors] = useState<string[]>(
    Array.isArray(filament?.multi_color_hexes) ? [...filament.multi_color_hexes] : []
  )
  const { data: filamentCustomDefs = [] } = useCustomFieldDefinitions('filament')
  const { draft: customDraft, setDraft: setCustomDraft, farmTime } = useCustomFieldDraft(filamentCustomDefs, filament?.custom_fields)

  const hasColourPair = (colors: string[]) => colors.filter(color => color.trim()).length >= 2
  const updateColors = (colors: string[]) => {
    setMultiColors(colors)
    if (!hasColourPair(colors)) setForm(prev => ({ ...prev, multi_color_direction: '' }))
  }

  const handleSubmit = (e) => {
    e.preventDefault()
    setFormError('')
    // The API takes a number or null (blank = use the global default rate).
    const cost = form.cost_per_gram === '' ? null : Number(form.cost_per_gram)
    const nozzleMin = parseOptionalNumber(form.nozzle_temp_min_c)
    const nozzleMax = parseOptionalNumber(form.nozzle_temp_max_c)
    if (nozzleMin !== null && nozzleMax !== null && nozzleMin > nozzleMax) {
      setFormError(t('filamentForm.nozzle_error'))
      return
    }
    const bedMin = parseOptionalNumber(form.bed_temp_min_c)
    const bedMax = parseOptionalNumber(form.bed_temp_max_c)
    if (bedMin !== null && bedMax !== null && bedMin > bedMax) {
      setFormError(t('filamentForm.bed_error'))
      return
    }

    const payload: Record<string, any> = {
      id: filament?.id,
      brand: form.brand,
      name: form.name,
      material: form.material,
      color_hex: form.color_hex,
      cost_per_gram: cost,
      density_g_cm3: parseOptionalNumber(form.density_g_cm3),
      diameter_mm: parseOptionalNumber(form.diameter_mm),
      net_weight_g: parseOptionalNumber(form.net_weight_g),
      empty_spool_weight_g: parseOptionalNumber(form.empty_spool_weight_g),
      nozzle_temp_min_c: nozzleMin,
      nozzle_temp_max_c: nozzleMax,
      bed_temp_min_c: bedMin,
      bed_temp_max_c: bedMax,
      chamber_temp_c: parseOptionalNumber(form.chamber_temp_c),
      drying_temp_c: parseOptionalNumber(form.drying_temp_c),
      drying_hours: parseOptionalNumber(form.drying_hours),
      article_number: parseOptionalText(form.article_number),
      finish: parseOptionalText(form.finish),
      pattern: parseOptionalText(form.pattern),
      translucent: parseOptionalBool(form.translucent),
      glow: parseOptionalBool(form.glow),
    }

    if (!isCatalogue) {
      const cleanedColors = multiColors
        .map(c => c.trim().replace(/^#/, '').toUpperCase())
        .filter(c => c.length > 0)
      const direction = form.multi_color_direction || null
      if (cleanedColors.length === 0) {
        payload.multi_color_hexes = null
        payload.multi_color_direction = null
      } else {
        if (cleanedColors.length < 2 || cleanedColors.length > 8) {
          setFormError(t('filamentForm.colors_error'))
          return
        }
        if (cleanedColors.some(c => !/^[0-9A-F]{6}$/.test(c))) {
          setFormError(t('filamentForm.hex_error'))
          return
        }
        if (!direction) {
          setFormError(t('filamentForm.arrange'))
          return
        }
        payload.multi_color_hexes = cleanedColors
        payload.multi_color_direction = direction
      }
    }

    const { payload: customPayload, error: customError } = buildCustomFieldsPayload(
      filamentCustomDefs, customDraft, farmTime.zone, !filament, t
    )
    if (customError) {
      setFormError(customError)
      return
    }
    if (customPayload) {
      payload.custom_fields = customPayload
    }

    onSave(payload)
  }

  const inputClass = 'w-full min-w-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]'

  return (
    <Modal closeLabel={t('common.close')} isOpen={true} onClose={onClose} title={filament ? t('filamentForm.edit') : t('filamentForm.add')} size="md">
      {selected ? <div className="space-y-4 min-w-0">
        <p role="status" className="break-words">{selected.existing
          ? t('filamentForm.existing', { name: `${selected.brand} · ${selected.name} · ${materialLabel(selected.material)}` })
          : t('filamentForm.added', { name: `${selected.brand} · ${selected.name} · ${materialLabel(selected.material)}` })}</p>
        <button type="button" className="min-h-11 px-4" onClick={onClose}>{t('common.done')}</button>
      </div> : <form onSubmit={handleSubmit} className="space-y-4 min-w-0">
        {!filament && <OpenCatalogueSearch onSelect={setSelected} />}
        {formError && <p role="alert" className="text-red-400 text-sm">{formError}</p>}
        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spools.brand')}</label>
          <input
            type="text"
            value={form.brand}
            disabled={isCatalogue}
            onChange={(e) => setForm({ ...form, brand: e.target.value })}
            required
            placeholder="Bambu Lab, Polymaker, eSUN..."
            className={inputClass}
          />
        </div>

        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('common.name')}</label>
          <input
            type="text"
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            required
            placeholder={t('filamentForm.example')}
            className={inputClass}
          />
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div className="min-w-0">
            <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spools.material')}</label>
            <select
              // Normalize only the displayed choice. An unrelated edit must
              // preserve the stored spelling; explicit choices use exact labels.
              value={['ASA_AERO', 'ASA_CF', 'PET_CF', 'PPA_CF', 'TPU_AMS'].includes(form.material)
                ? form.material.replace(/_/g, '-') : form.material ?? ''}
              disabled={isCatalogue}
              onChange={(e) => setForm({ ...form, material: e.target.value })}
              className={inputClass}
            >
              {form.material == null && <option value="">{t('filamentForm.unknown')}</option>}
              {form.material === 'OTHER' && <option value="OTHER">{t('filamentForm.other_material')}</option>}
              <option value="PLA">{materialLabel('PLA')}</option>
              <option value="PLA-S">{materialLabel('PLA-S')} {t('filamentForm.support')}</option>
              <option value="PLA-CF">{materialLabel('PLA-CF')}</option>
              <option value="PETG">{materialLabel('PETG')}</option>
              <option value="PCTG">{materialLabel('PCTG')}</option>
              <option value="PETG_CF">{materialLabel('PETG_CF')}</option>
              <option value="ABS">{materialLabel('ABS')}</option>
              <option value="ASA">{materialLabel('ASA')}</option>
              <option value="ASA-AERO">{materialLabel('ASA-AERO')}</option>
              <option value="ASA-CF">{materialLabel('ASA-CF')}</option>
              <option value="PET-CF">{materialLabel('PET-CF')}</option>
              <option value="PPA-CF">{materialLabel('PPA-CF')}</option>
              <option value="TPU-AMS">{materialLabel('TPU-AMS')}</option>
              <option value="TPU">{materialLabel('TPU')}</option>
              <option value="PA">Nylon ({materialLabel('PA')})</option>
              <option value="NYLON_CF">{materialLabel('NYLON_CF')}</option>
              <option value="NYLON_GF">{materialLabel('NYLON_GF')}</option>
              <option value="PC">{materialLabel('PC')} (Polycarbonate)</option>
              <option value="PC_ABS">{materialLabel('PC_ABS')}</option>
              <option value="PC_CF">{materialLabel('PC_CF')}</option>
              <option value="PPS">{materialLabel('PPS')}</option>
              {/* PPS-CF existed before the other five: its stored value stays PPS_CF. */}
              <option value="PPS_CF">{materialLabel('PPS_CF')}</option>
              <option value="PVA">{materialLabel('PVA')} {t('filamentForm.support')}</option>
              <option value="HIPS">{materialLabel('HIPS')}</option>
            </select>
          </div>
          <div className="min-w-0">
            <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('filamentForm.hex')}</label>
            <div className="flex gap-2 min-w-0">
              <input
                type="text"
                value={form.color_hex}
                onChange={(e) => setForm({ ...form, color_hex: e.target.value.replace('#', '') })}
                placeholder="FF5733"
                maxLength={6}
                className="flex-1 min-w-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] font-mono"
              />
              {form.color_hex && form.color_hex.length >= 3 && (
                <div
                  className="w-10 h-10 rounded-md border border-[var(--brand-card-border)] shrink-0"
                  style={{ backgroundColor: `#${form.color_hex}` }}
                />
              )}
            </div>
          </div>
        </div>

        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('filamentForm.cost')}</label>
          <input
            type="number"
            step="0.001"
            min="0"
            value={form.cost_per_gram}
            onChange={(e) => setForm({ ...form, cost_per_gram: e.target.value })}
            placeholder={t('filamentForm.default')}
            className={inputClass}
          />
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('filamentForm.cost_help')}</p>
        </div>

        <div className="border border-[var(--brand-card-border)] rounded-md">
          <button
            type="button"
            aria-expanded={detailsOpen}
            aria-controls="filament-material-details"
            onClick={() => setDetailsOpen(open => !open)}
            className="w-full min-h-[44px] flex items-center justify-between px-3 py-2 text-sm font-medium text-[var(--brand-text-secondary)] hover:text-[var(--brand-text-primary)]"
          >
            <span>{t('filamentForm.details')}</span>
            <span aria-hidden="true">{detailsOpen ? '−' : '+'}</span>
          </button>

          {detailsOpen && (
            <div id="filament-material-details" className="px-3 pb-3 pt-2 border-t border-[var(--brand-card-border)] space-y-3 min-w-0">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="min-w-0">
                  <label htmlFor="fil-density" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.density')}</label>
                  <input id="fil-density" type="number" step="any" min="0.1" max="25" value={form.density_g_cm3}
                    onChange={e => setForm({ ...form, density_g_cm3: e.target.value })} placeholder={t('filamentForm.example_number', { value: '1.24' })} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-diameter" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.diameter')}</label>
                  <input id="fil-diameter" type="number" step="any" min="0.5" max="5" value={form.diameter_mm}
                    onChange={e => setForm({ ...form, diameter_mm: e.target.value })} placeholder={t('filamentForm.example_number', { value: '1.75' })} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-net-weight" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.net')}</label>
                  <input id="fil-net-weight" type="number" step="any" min="0" max="100000" value={form.net_weight_g}
                    onChange={e => setForm({ ...form, net_weight_g: e.target.value })} placeholder={t('filamentForm.example_number', { value: '1000' })} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-empty-weight" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('spoolForm.core')}</label>
                  <input id="fil-empty-weight" type="number" step="any" min="0" max="100000" value={form.empty_spool_weight_g}
                    onChange={e => setForm({ ...form, empty_spool_weight_g: e.target.value })} placeholder={t('filamentForm.example_number', { value: '250' })} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-nozzle-min" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.nozzle_min')}</label>
                  <input id="fil-nozzle-min" type="number" step="1" min="0" max="600" value={form.nozzle_temp_min_c}
                    onChange={e => setForm({ ...form, nozzle_temp_min_c: e.target.value })} placeholder={t('filamentForm.example_number', { value: '190' })} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-nozzle-max" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.nozzle_max')}</label>
                  <input id="fil-nozzle-max" type="number" step="1" min="0" max="600" value={form.nozzle_temp_max_c}
                    onChange={e => setForm({ ...form, nozzle_temp_max_c: e.target.value })} placeholder={t('filamentForm.example_number', { value: '220' })} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-bed-min" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.bed_min')}</label>
                  <input id="fil-bed-min" type="number" step="1" min="0" max="600" value={form.bed_temp_min_c}
                    onChange={e => setForm({ ...form, bed_temp_min_c: e.target.value })} placeholder={t('filamentForm.example_number', { value: '50' })} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-bed-max" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.bed_max')}</label>
                  <input id="fil-bed-max" type="number" step="1" min="0" max="600" value={form.bed_temp_max_c}
                    onChange={e => setForm({ ...form, bed_temp_max_c: e.target.value })} placeholder={t('filamentForm.example_number', { value: '65' })} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-chamber-temp" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.chamber')}</label>
                  <input id="fil-chamber-temp" type="number" step="1" min="0" max="600" value={form.chamber_temp_c}
                    onChange={e => setForm({ ...form, chamber_temp_c: e.target.value })} placeholder={t('filamentForm.example_number', { value: '45' })} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-drying-temp" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.drying')}</label>
                  <input id="fil-drying-temp" type="number" step="1" min="0" max="600" value={form.drying_temp_c}
                    onChange={e => setForm({ ...form, drying_temp_c: e.target.value })} placeholder={t('filamentForm.example_number', { value: '55' })} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-drying-hours" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.hours')}</label>
                  <input id="fil-drying-hours" type="number" step="any" min="0" max="240" value={form.drying_hours}
                    onChange={e => setForm({ ...form, drying_hours: e.target.value })} placeholder={t('filamentForm.example_number', { value: '6' })} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-article-number" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.article')}</label>
                  <input id="fil-article-number" type="text" maxLength={64} value={form.article_number}
                    onChange={e => setForm({ ...form, article_number: e.target.value })} placeholder={t('filamentForm.sku')} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-finish" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.finish')}</label>
                  <input id="fil-finish" type="text" maxLength={32} value={form.finish}
                    onChange={e => setForm({ ...form, finish: e.target.value })} placeholder={t('filamentForm.finish_example')} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-pattern" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.pattern')}</label>
                  <input id="fil-pattern" type="text" maxLength={32} value={form.pattern}
                    onChange={e => setForm({ ...form, pattern: e.target.value })} placeholder={t('filamentForm.pattern_example')} className={inputClass} />
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-translucent" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.translucent')}</label>
                  <select id="fil-translucent" value={form.translucent}
                    onChange={e => setForm({ ...form, translucent: e.target.value })} className={inputClass}>
                    <option value="">{t('spools.unset')}</option>
                    <option value="true">{t('common.yes')}</option>
                    <option value="false">{t('common.no')}</option>
                  </select>
                </div>
                <div className="min-w-0">
                  <label htmlFor="fil-glow" className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('filamentForm.glow')}</label>
                  <select id="fil-glow" value={form.glow}
                    onChange={e => setForm({ ...form, glow: e.target.value })} className={inputClass}>
                    <option value="">{t('spools.unset')}</option>
                    <option value="true">{t('common.yes')}</option>
                    <option value="false">{t('common.no')}</option>
                  </select>
                </div>
              </div>

              {!isCatalogue && (
                <div className="pt-2 border-t border-[var(--brand-card-border)] space-y-2 min-w-0">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-medium text-[var(--brand-text-secondary)]">{t('filamentForm.multi')}</span>
                    <button
                      type="button"
                      disabled={multiColors.length >= 8}
                      onClick={() => setMultiColors(prev => [...prev, ''])}
                      className="px-2.5 py-1.5 min-h-[44px] sm:min-h-0 text-xs bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] disabled:opacity-50 rounded-md text-[var(--brand-text-secondary)]"
                    >
                      {t('filamentForm.add_color')}
                    </button>
                  </div>

                  {multiColors.length > 0 && (
                    <div className="space-y-2">
                      {multiColors.map((hex, index) => (
                        <div key={index} className="flex items-center gap-2 min-w-0">
                          <input
                            type="text"
                            aria-label={t('filamentForm.color_hex', { number: index + 1 })}
                            value={hex}
                            maxLength={6}
                            placeholder="FF5733"
                            onChange={e => {
                              const next = [...multiColors]
                              next[index] = e.target.value.replace('#', '')
                              updateColors(next)
                            }}
                            className="flex-1 min-w-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm text-[var(--brand-text-primary)] font-mono"
                          />
                          {hex.length === 6 && /^[0-9A-Fa-f]{6}$/.test(hex) && (
                            <div
                              className="w-8 h-8 rounded-md border border-[var(--brand-card-border)] shrink-0"
                              style={{ backgroundColor: `#${hex}` }}
                            />
                          )}
                          <button
                            type="button"
                            aria-label={t('filamentForm.remove_color', { number: index + 1 })}
                            onClick={() => updateColors(multiColors.filter((_, i) => i !== index))}
                            className="px-2 py-1.5 min-h-[44px] sm:min-h-0 text-xs bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-[var(--brand-text-secondary)] shrink-0"
                          >
                            {t('common.remove')}
                          </button>
                        </div>
                      ))}
                    </div>
                  )}

                  {hasColourPair(multiColors) && (
                    <fieldset className="space-y-1.5">
                      <legend className="text-xs text-[var(--brand-text-muted)]">{t('filamentForm.arrangement')}</legend>
                      <div className="flex flex-wrap gap-3">
                        <label className="flex items-center gap-2 text-xs text-[var(--brand-text-secondary)] min-h-[44px] sm:min-h-0">
                          <input
                            type="radio"
                            name="multi-color-direction"
                            value="longitudinal"
                            checked={form.multi_color_direction === 'longitudinal'}
                            onChange={() => setForm({ ...form, multi_color_direction: 'longitudinal' })}
                          />
                          <span>{t('filamentForm.side')}</span>
                        </label>
                        <label className="flex items-center gap-2 text-xs text-[var(--brand-text-secondary)] min-h-[44px] sm:min-h-0">
                          <input
                            type="radio"
                            name="multi-color-direction"
                            value="coaxial"
                            checked={form.multi_color_direction === 'coaxial'}
                            onChange={() => setForm({ ...form, multi_color_direction: 'coaxial' })}
                          />
                          <span>{t('filamentForm.inside')}</span>
                        </label>
                      </div>
                    </fieldset>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        <CustomFieldsFormGroup
          definitions={filamentCustomDefs}
          draft={customDraft}
          onChange={setCustomDraft}
          farmTime={farmTime}
          idPrefix="edit-filament"
        />

        <div data-modal-footer className="flex flex-wrap gap-3 pt-2">
          <button
            type="button"
            onClick={onClose}
            className="flex-1 px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-[var(--brand-text-secondary)]"
          >
            {t('common.cancel')}
          </button>
          <button
            type="submit"
            className="flex-1 px-4 py-2 bg-[var(--brand-primary)] hover:opacity-90 rounded-md text-white"
          >
            {filament ? t('filamentForm.save') : t('filamentForm.add')}
          </button>
        </div>
      </form>}
    </Modal>
  )
}
