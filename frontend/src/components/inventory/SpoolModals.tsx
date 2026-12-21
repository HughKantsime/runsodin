import { useTranslation } from '../../contexts/I18nContext'
import OpenCatalogueSearch from './OpenCatalogueSearch'
import { usedLengthText } from './spoolLength'
import type { AddedCatalogueFilament } from '../../api/inventory'
import { materialLabel, spoolSlotNumbers } from '../../utils/shared'
import CataloguePicker from './CataloguePicker'
import { useFoundry } from '../../hooks/themePreferences'
import SlotTile from '../foundry/SlotTile'
import { useState, useEffect } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { spools as spoolsApi } from '../../api'
import { Modal } from '../ui'
import { PurchaseFields, PURCHASE_CURRENCIES, validPurchaseDecimal, purchaseAudience, type PurchasePrincipal } from './PurchaseEvidenceModal'
import type { PurchaseInput } from '../../types/inventory'
import { parseServerDate } from '../../utils/shared'
import {
  CustomFieldsFormGroup,
  buildCustomFieldsPayload,
  useCustomFieldDraft,
  useCustomFieldDefinitions,
} from './CustomFieldsInputs'

const HYGROSCOPIC_TYPES = new Set([
  'PA', 'NYLON_CF', 'NYLON_GF', 'PPS', 'PPS_CF',
  'PETG', 'PCTG', 'PETG_CF', 'PC', 'PC_ABS', 'PC_CF', 'TPU', 'PVA',
])

const defaultWeights = { initial_weight_g: 1000, spool_weight_g: 250 }

type CreateSpoolProps = { filaments: any[]; onClose: () => void; onCreate: (data: any, audience: string) => void; pending?: boolean }
export function CreateSpoolModal(props: CreateSpoolProps) {
  const { data: principal } = useQuery<PurchasePrincipal | null>({ queryKey: ['auth', 'me'], enabled: false })
  const owner = purchaseAudience(principal)
  return owner ? <CreateSpoolForm key={owner} {...props} owner={owner} /> : null
}
function CreateSpoolForm({ filaments, onClose, onCreate, pending = false, owner }: CreateSpoolProps & { owner: string }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [form, setForm] = useState({
    filament_id: '',
    ...defaultWeights,
    vendor: '',
    price: '',
    storage_location: ''
  })

  const [added, setAdded] = useState<AddedCatalogueFilament | null>(null)
  const choices = filaments || []
  const hasAdded = added && choices.some(f => String(f.id).replace('lib_', '') === String(added.id))
  const [purchaseEnabled, setPurchaseEnabled] = useState(false)
  const [purchase, setPurchase] = useState({ currency: '', price: '', weight: '' })
  const [purchaseError, setPurchaseError] = useState('')
  const { data: spoolCustomDefs = [] } = useCustomFieldDefinitions('spool', { for_new: true })
  const { draft: customDraft, setDraft: setCustomDraft, farmTime } = useCustomFieldDraft(spoolCustomDefs)

  const handleSubmit = (e) => {
    e.preventDefault()
    if (pending || purchaseAudience(queryClient.getQueryData<PurchasePrincipal | null>(['auth', 'me'])) !== owner) return
    if (purchaseEnabled && (!PURCHASE_CURRENCIES.includes(purchase.currency as PurchaseInput['currency']) || !validPurchaseDecimal(purchase.price, false) || !validPurchaseDecimal(purchase.weight, true))) {
      setPurchaseError(t('spoolForm.purchase_error')); return
    }
    const { payload: customPayload, error: customError } = buildCustomFieldsPayload(
      spoolCustomDefs, customDraft, farmTime.zone, true, t
    )
    if (customError) {
      setPurchaseError(customError); return
    }
    setPurchaseError('')
    onCreate({
      ...form,
      filament_id: parseInt(form.filament_id),
      price: form.price ? parseFloat(form.price) : null,
      ...(purchaseEnabled ? { purchase_evidence: { currency: purchase.currency, price: purchase.price, net_weight_g: purchase.weight } } : {}),
      ...(customPayload ? { custom_fields: customPayload } : {}),
    }, owner)
  }

  return (
    <Modal closeLabel={t('common.close')} isOpen={true} onClose={onClose} title={t('spoolForm.new')} size="md">
      <form onSubmit={handleSubmit} className="space-y-4">
        <OpenCatalogueSearch onSelect={entry => {
          setAdded(entry)
          setForm(previous => ({ ...previous, filament_id: String(entry.id),
            initial_weight_g: entry.net_weight_g ?? defaultWeights.initial_weight_g,
            spool_weight_g: entry.empty_spool_weight_g ?? defaultWeights.spool_weight_g }))
        }} />
        <CataloguePicker filaments={added && !hasAdded ? [...choices, added] : choices} value={form.filament_id} onChange={filament_id => setForm({ ...form, filament_id })} />

        <div className="grid grid-cols-2 gap-4">
          <div>
            <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.net')}</label>
            <input
              type="number"
              value={form.initial_weight_g}
              onChange={(e) => setForm({ ...form, initial_weight_g: parseInt(e.target.value) })}
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
            />
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.tare')}</label>
            <input
              type="number"
              value={form.spool_weight_g}
              onChange={(e) => setForm({ ...form, spool_weight_g: parseInt(e.target.value) })}
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
            />
          </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
          <div>
            <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.vendor')}</label>
            <input
              type="text"
              value={form.vendor}
              onChange={(e) => setForm({ ...form, vendor: e.target.value })}
              placeholder="Amazon, MatterHackers..."
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
            />
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('models.price')}</label>
            <input
              type="number"
              step="0.01"
              value={form.price}
              onChange={(e) => setForm({ ...form, price: e.target.value })}
              placeholder="24.99"
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
            />
          </div>
        </div>

        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.storage')}</label>
          <input
            type="text"
            value={form.storage_location}
            onChange={(e) => setForm({ ...form, storage_location: e.target.value })}
            placeholder={t('spoolForm.shelf')}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          />
        </div>

        <label className="block"><input type="checkbox" checked={purchaseEnabled} onChange={e => setPurchaseEnabled(e.target.checked)} /> {t('spoolForm.explicit')}</label>
        {purchaseEnabled && <PurchaseFields {...purchase} onChange={(field, value) => setPurchase({ ...purchase, [field]: value })} />}
        <CustomFieldsFormGroup
          definitions={spoolCustomDefs}
          draft={customDraft}
          onChange={setCustomDraft}
          farmTime={farmTime}
          idPrefix="create-spool"
        />
        {purchaseError && <p role="alert">{purchaseError}</p>}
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
            disabled={pending}
            className="flex-1 px-4 py-2 bg-[var(--brand-primary)] hover:opacity-90 rounded-md text-white"
          >
            {t('spools.add')}
          </button>
        </div>
      </form>
    </Modal>
  )
}

export function LoadSpoolModal({ spool, printers, onClose, onLoad }: { spool: any; printers: any[]; onClose: () => void; onLoad: (data: any) => void }) {
  const { t } = useTranslation()
  const foundry = useFoundry()
  const [form, setForm] = useState({
    printer_id: '',
    slot_number: ''
  })

  const selectedPrinter = printers?.find(p => p.id === parseInt(form.printer_id))

  const handleSubmit = (e) => {
    e.preventDefault()
    onLoad({
      id: spool.id,
      printer_id: parseInt(form.printer_id),
      slot_number: parseInt(form.slot_number)
    })
  }

  return (
    <Modal closeLabel={t('common.close')} isOpen={true} onClose={onClose} title={t('spoolForm.load_title')} size="md">
      <div className="mb-4 p-3 bg-[var(--brand-input-bg)] rounded-md flex items-center gap-3">
        {spool.filament_color_hex && (
          <div
            className="w-6 h-6 rounded-full border border-[var(--brand-card-border)] shrink-0"
            style={{ backgroundColor: `#${spool.filament_color_hex}` }}
          />
        )}
        <span className="text-[var(--brand-text-secondary)] truncate">
          {spool.filament_brand} {spool.filament_name}
        </span>
      </div>

      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('common.printer')}</label>
          <select
            value={form.printer_id}
            onChange={(e) => setForm({ ...form, printer_id: e.target.value, slot_number: '' })}
            required
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          >
            <option value="">{t('spoolForm.pick_printer')}</option>
            {printers?.map(p => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select>
        </div>

        {selectedPrinter && (
          <div>
            <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('tray.slot')}</label>
            {foundry ? <div className="f-slots" role="group" aria-label={t('tray.slot')}>
              {(selectedPrinter.filament_slots || []).map(slot => <label key={slot.slot_number} className="f-slot-choice">
                <input type="radio" name="foundry-slot" required value={slot.slot_number} checked={form.slot_number === String(slot.slot_number)} onChange={e => setForm({ ...form, slot_number: e.target.value })} />
                <SlotTile expandable={false} slot={slot} apiType={selectedPrinter.api_type} />
              </label>)}
            </div> : (            <select
              value={form.slot_number}
              onChange={(e) => setForm({ ...form, slot_number: e.target.value })}
              required
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
            >
              <option value="">{t('spoolForm.pick_slot')}</option>
              {spoolSlotNumbers(selectedPrinter).map(n => {
                const slot = selectedPrinter.filament_slots?.find(s => s.slot_number === n)
                return (
                  <option key={n} value={n}>
                    {t('slot.name', { number: n })} {slot?.color ? `(${slot.color})` : t('spoolForm.empty_slot')}{slot?.reported_by_printer === false && ` · ${t('slot.missing')}`}
                  </option>
                )
              })}
            </select>)}
          </div>
        )}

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
            {t('spools.load')}
          </button>
        </div>
      </form>
    </Modal>
  )
}

export function UseSpoolModal({ spool, onClose, onUse, error }: { spool: any; onClose: () => void; onUse: (data: any) => void; error?: string | null }) {
  const { t } = useTranslation()
  const hasLengthSpecs = spool.can_use_by_length
  const unknownWeight = spool.remaining_weight_g == null
  const [mode, setMode] = useState<'weight' | 'length'>('weight')
  const [form, setForm] = useState({
    weight_used_g: '',
    length_m: '',
    notes: ''
  })

  const handleSubmit = (e) => {
    e.preventDefault()
    if (unknownWeight) return
    if (mode === 'length' && hasLengthSpecs) {
      const lengthMm = Number((parseFloat(form.length_m) * 1000).toPrecision(12))
      onUse({
        id: spool.id,
        length_mm: lengthMm,
        notes: form.notes
      })
      return
    }
    onUse({
      id: spool.id,
      weight_used_g: parseFloat(form.weight_used_g),
      notes: form.notes
    })
  }

  const noticeMessage = unknownWeight
    ? t('spoolForm.weigh')
    : (error || null)

  return (
    <Modal closeLabel={t('common.close')} isOpen={true} onClose={onClose} title={t('spoolForm.usage_title')} size="md">
      <div className="mb-4 p-3 bg-[var(--brand-input-bg)] rounded-md">
        <div className="flex items-center gap-3 mb-2">
          {spool.filament_color_hex && (
            <div
              className="w-6 h-6 rounded-full border border-[var(--brand-card-border)] shrink-0"
              style={{ backgroundColor: `#${spool.filament_color_hex}` }}
            />
          )}
          <span className="text-[var(--brand-text-secondary)] truncate">
            {spool.filament_brand} {spool.filament_name}
          </span>
        </div>
        <div className="text-sm text-[var(--brand-text-muted)]">
          {unknownWeight
            ? t('spoolForm.current_unknown')
            : t('spoolForm.current', {
                amount: `${spool.remaining_weight_g?.toFixed(0)}g${spool.remaining_length_mm != null ? ` · ${(spool.remaining_length_mm / 1000).toFixed(1)} m` : ''}`,
                used: spool.remaining_length_mm != null ? usedLengthText(spool, t) : '',
              })}
        </div>
      </div>

      {noticeMessage && (
        <p
          role="alert"
          className="mb-4 p-3 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] text-sm text-[var(--brand-text-primary)]"
        >
          {noticeMessage}
        </p>
      )}

      <form onSubmit={handleSubmit} className="space-y-4 min-w-0">
        <fieldset className="space-y-1.5">
          <legend className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.amount')}</legend>
          <div className="flex flex-wrap gap-3">
            <label className="flex items-center gap-2 text-sm text-[var(--brand-text-secondary)] min-h-[44px] sm:min-h-0">
              <input
                type="radio"
                name="spool-use-mode"
                value="weight"
                checked={mode === 'weight'}
                onChange={() => setMode('weight')}
              />
              <span>{t('spoolForm.by_weight')}</span>
            </label>
            <label className={`flex items-center gap-2 text-sm min-h-[44px] sm:min-h-0 ${hasLengthSpecs ? 'text-[var(--brand-text-secondary)]' : 'text-[var(--brand-text-muted)] opacity-60'}`}>
              <input
                type="radio"
                name="spool-use-mode"
                value="length"
                disabled={!hasLengthSpecs}
                checked={mode === 'length'}
                onChange={() => setMode('length')}
              />
              <span>{t('spoolForm.by_length')}</span>
            </label>
          </div>
          {!hasLengthSpecs && (
            <p className="text-xs text-[var(--brand-text-muted)]">
              {t('spoolForm.specs')}
            </p>
          )}
        </fieldset>

        {mode === 'length' && hasLengthSpecs ? (
          <div>
            <label htmlFor="use-length-m" className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.length_used')}</label>
            <input
              id="use-length-m"
              type="number"
              step="any"
              min="0.001"
              max="2000"
              value={form.length_m}
              onChange={(e) => setForm({ ...form, length_m: e.target.value })}
              required
              placeholder="10"
              className="w-full min-w-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
            />
          </div>
        ) : (
          <div>
            <label htmlFor="use-weight-g" className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.weight_used')}</label>
            <input
              id="use-weight-g"
              type="number"
              step="0.1"
              value={form.weight_used_g}
              onChange={(e) => setForm({ ...form, weight_used_g: e.target.value })}
              required
              placeholder="50"
              className="w-full min-w-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
            />
          </div>
        )}

        <div>
          <label htmlFor="use-notes" className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.notes')}</label>
          <input
            id="use-notes"
            type="text"
            value={form.notes}
            onChange={(e) => setForm({ ...form, notes: e.target.value })}
            placeholder={t('spoolForm.example_usage')}
            className="w-full min-w-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          />
        </div>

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
            disabled={unknownWeight}
            className="flex-1 px-4 py-2 bg-[var(--brand-primary)] hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed rounded-md text-white"
          >
            {t('spoolForm.usage_title')}
          </button>
        </div>
      </form>
    </Modal>
  )
}

export function DryingModal({ spool, onClose, onSubmit }: { spool: any; onClose: () => void; onSubmit: (data: any) => void }) {
  const { t, formatLocale } = useTranslation()
  const [form, setForm] = useState({ duration_hours: '', temp_c: '', method: 'dryer', notes: '' })
  const [history, setHistory] = useState([])
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    if (spool) {
      spoolsApi.dryingHistory(spool.id)
        .then(setHistory)
        .catch(() => {})
        .finally(() => setLoading(false))
    }
  }, [spool])

  const handleSubmit = (e) => {
    e.preventDefault()
    onSubmit({ id: spool.id, ...form, duration_hours: parseFloat(form.duration_hours), temp_c: form.temp_c ? parseFloat(form.temp_c) : null })
  }

  return (
    <Modal closeLabel={t('common.close')} isOpen={true} onClose={onClose} title={t('spoolForm.drying_title')} size="md">
      <div className="mb-4 p-3 bg-[var(--brand-input-bg)] rounded-md">
        <div className="flex items-center gap-3">
          {spool.filament_color_hex && (
            <div className="w-6 h-6 rounded-full border border-[var(--brand-card-border)] shrink-0" style={{ backgroundColor: `#${spool.filament_color_hex}` }} />
          )}
          <span className="text-[var(--brand-text-secondary)] truncate">{spool.filament_brand} {spool.filament_name}</span>
          <span className="text-xs text-[var(--brand-text-muted)] ml-auto">{spool.filament_material && materialLabel(spool.filament_material)}</span>
        </div>
      </div>

      <form onSubmit={handleSubmit} className="space-y-3">
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.duration')}</label>
            <input type="number" step="0.5" required value={form.duration_hours} onChange={(e) => setForm({ ...form, duration_hours: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]" placeholder="4" />
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('drying.temp')}</label>
            <input type="number" value={form.temp_c} onChange={(e) => setForm({ ...form, temp_c: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]" placeholder="55" />
          </div>
        </div>
        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('spoolForm.method')}</label>
          <select value={form.method} onChange={(e) => setForm({ ...form, method: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]">
            <option value="dryer">{t('spoolForm.dryer')}</option>
            <option value="oven">{t('spoolForm.oven')}</option>
            <option value="desiccant">{t('spoolForm.desiccant')}</option>
          </select>
        </div>
        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">{t('common.notes')}</label>
          <input type="text" value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]" placeholder={t('spoolForm.example_dry')} />
        </div>
        <div data-modal-footer className="flex flex-wrap gap-3 pt-2">
          <button type="button" onClick={onClose} className="flex-1 px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-[var(--brand-text-secondary)]">{t('common.cancel')}</button>
          <button type="submit" className="flex-1 px-4 py-2 bg-amber-600 hover:bg-amber-500 rounded-md text-white">{t('spoolForm.drying')}</button>
        </div>
      </form>

      {/* History */}
      {history.length > 0 && (
        <div className="mt-4 border-t border-[var(--brand-card-border)] pt-4">
          <h3 className="text-sm font-medium text-[var(--brand-text-secondary)] mb-2">{t('spoolForm.history')}</h3>
          <div className="space-y-1.5 max-h-40 overflow-y-auto">
            {history.map(h => (
              <div key={h.id} className="flex items-center justify-between text-xs text-[var(--brand-text-muted)]">
                <span>{h.dried_at ? parseServerDate(h.dried_at).toLocaleDateString(formatLocale) : '—'}</span>
                <span>{h.duration_hours}h @ {h.temp_c ? h.temp_c + '°C' : '—'}</span>
                <span className="capitalize">{t.locale === 'en' ? h.method : ({ dryer: t('spoolForm.dryer'), oven: t('spoolForm.oven'), desiccant: t('spoolForm.desiccant') })[h.method] ?? h.method}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </Modal>
  )
}

// EditSpoolModal and EditFilamentModal are in SpoolEditModals.jsx
