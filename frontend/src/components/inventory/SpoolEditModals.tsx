import PrinterGramReading from './PrinterGramReading'
import { SpoolMatchNotice } from './RfidMatchNotice'
import { materialLabel } from '../../utils/shared'
import CataloguePicker from './CataloguePicker'
import { useState, useEffect } from 'react'
import { Modal } from '../ui'

// Match the existing exact material labels used by catalogue relabelling.
const catalogueMaterials = new Set('PLA PLA-S PLA-CF PLA-SILK PLA-MATTE PLA-AERO PETG PETG-CF ABS ABS-GF ASA TPU TPU-95A TPU-83A PA PA-CF PA-GF PA6 PA6-CF PA6-GF PA12-CF PC PC-ABS PC-CF PVA HIPS SUPPORT SUPPORT-W SUPPORT-G ASA-AERO ASA-CF PET-CF PPA-CF PPS-CF TPU-AMS'.split(' '))
function catalogueMaterial(value: unknown): string | null {
  if (typeof value !== 'string' || value.length > 32 || /[\x00-\x1f]/.test(value)) return null
  const material = value.trim().toUpperCase().replace(/_/g, '-')
  return catalogueMaterials.has(material) ? material : null
}

export function EditSpoolModal({ spool, filaments = [], onClose, onSave }: { spool: any; filaments?: any[]; onClose: () => void; onSave: (data: any) => void }) {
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

  const handleSubmit = (e) => {
    e.preventDefault();
    const threshold = Number(form.low_stock_threshold_g);
    if (String(form.low_stock_threshold_g).trim() === '' || !Number.isSafeInteger(threshold) || threshold < 0 || threshold > 2_147_483_647) {
      setError('Low-stock threshold must be a whole number from 0 to 2147483647.');
      return;
    }
    const spoolmanText = String(form.spoolman_spool_id).trim();
    const spoolmanId = spoolmanText === '' ? null : Number(spoolmanText);
    if (spoolmanId !== null && (!Number.isSafeInteger(spoolmanId) || spoolmanId < 1)) {
      setError('Spoolman spool ID must be a positive whole number, or blank to unlink.');
      return;
    }
    const remainingText = String(form.remaining_weight_g).trim();
    const remaining = remainingText === '' ? null : Number(remainingText);
    if (remaining !== null && (!Number.isFinite(remaining) || remaining < 0)) {
      setError('Remaining weight must be a number of grams, or blank when it is not measured.');
      return;
    }
    const coreText = String(form.spool_weight_g).trim();
    const core = coreText === '' ? null : Number(coreText);
    if ((core === null && spool.spool_weight_g != null) || (core !== null && (!Number.isFinite(core) || core < 0 || core > 10000))) {
      setError('Empty-spool weight must be from 0 to 10000 g.');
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
      name: spool.filament_name || 'Current filament', material: spool.filament_material })
  }


  return (
    <Modal isOpen={true} onClose={onClose} title="Edit Spool" size="md">
      <div className="mb-4 p-3 bg-[var(--brand-input-bg)] rounded-md">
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
            {spool.pa_profile && <div className="text-xs text-[var(--brand-text-muted)]">Stored PA profile: <span>{spool.pa_profile}</span></div>}
          </div>
        </div>
      </div>

      <PrinterGramReading reading={spool.printer_reading} balance={spool.remaining_weight_g} />
      <SpoolMatchNotice spool={spool} onResolved={onClose} />
      <form onSubmit={handleSubmit} className="space-y-4">
        {filaments.length > 0 && <>
          <CataloguePicker filaments={choices} value={form.filament_id} onChange={filament_id => setForm({ ...form, filament_id })} />
          <p className="text-sm text-[var(--brand-text-muted)]">Only the current filament and catalogue entries with the same material are shown.</p>
        </>}
        {error && <p role="alert" className="text-red-400 text-sm">{error}</p>}
        <div>
          <label htmlFor="spool-pa-profile" className="block text-sm text-[var(--brand-text-muted)] mb-1">PA Profile</label>
          <input id="spool-pa-profile" type="text" maxLength={50} value={form.pa_profile}
            onChange={e => setForm({ ...form, pa_profile: e.target.value })}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]" />
        </div>
        <div>
          <label htmlFor="spool-spoolman-id" className="block text-sm text-[var(--brand-text-muted)] mb-1">Spoolman spool ID</label>
          <input id="spool-spoolman-id" type="number" min="1" step="1" value={form.spoolman_spool_id}
            onChange={e => setForm({ ...form, spoolman_spool_id: e.target.value })}
            placeholder="Blank = not linked"
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]" />
        </div>
        <div>
          <label htmlFor="spool-low-stock" className="block text-sm text-[var(--brand-text-muted)] mb-1">Low-stock threshold (g)</label>
          <input id="spool-low-stock" type="number" min="0" max="2147483647" step="1" required value={form.low_stock_threshold_g}
            onChange={e => setForm({ ...form, low_stock_threshold_g: e.target.value })}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]" />
        </div>
        <div>
          <label htmlFor="spool-remaining" className="block text-sm text-[var(--brand-text-muted)] mb-1">Remaining Weight (g)</label>
          <input
            type="number"
            step="any"
            min="0"
            id="spool-remaining"
            value={form.remaining_weight_g}
            onChange={(e) => setForm({ ...form, remaining_weight_g: e.target.value })}
            placeholder="Not measured"
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          />
          <div className="text-xs text-[var(--brand-text-muted)] mt-1">
            Initial: {spool.initial_weight_g}g{spool.remaining_weight_g == null ? ' · Remaining is not measured; leave blank to keep it that way' : ''}
          </div>
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">Changing this sets the balance directly. To record filament you used, use Use.</p>
        </div>

        <div>
          <label htmlFor="spool-core-weight" className="block text-sm text-[var(--brand-text-muted)] mb-1">Empty spool weight (g)</label>
          <input id="spool-core-weight" type="number" min="0" max="10000" step="any" value={form.spool_weight_g}
            onChange={e => setForm({ ...form, spool_weight_g: e.target.value })}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]" />
          <div className="text-xs text-[var(--brand-text-muted)] mt-1">
            The core or refill-core weight. Used to turn a scale reading into filament weight. Remaining weight is not changed.
          </div>
        </div>

        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">Storage Location</label>
          <input
            type="text"
            value={form.storage_location}
            onChange={(e) => setForm({ ...form, storage_location: e.target.value })}
            placeholder="Shelf A, Drawer 2..."
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          />
        </div>

        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">Notes</label>
          <input
            type="text"
            value={form.notes}
            onChange={(e) => setForm({ ...form, notes: e.target.value })}
            placeholder="Any notes..."
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          />
        </div>

        <div data-modal-footer className="flex gap-3 pt-2">
          <button
            type="button"
            onClick={onClose}
            className="flex-1 px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-[var(--brand-text-secondary)]"
          >
            Cancel
          </button>
          <button
            type="submit"
            className="flex-1 px-4 py-2 bg-[var(--brand-primary)] hover:opacity-90 rounded-md text-white"
          >
            Save
          </button>
        </div>
      </form>
    </Modal>
  );
}

export function EditFilamentModal({ filament, onClose, onSave }: { filament: any; onClose: () => void; onSave: (data: any) => void }) {
  const [form, setForm] = useState({
    brand: filament?.brand || '',
    name: filament?.name || '',
    material: filament ? filament.material : 'PLA',
    color_hex: filament?.color_hex || '',
    cost_per_gram: filament?.cost_per_gram ?? ''
  })

  const handleSubmit = (e) => {
    e.preventDefault()
    // The API takes a number or null (blank = use the global default rate).
    const cost = form.cost_per_gram === '' ? null : Number(form.cost_per_gram)
    onSave({ id: filament?.id, ...form, cost_per_gram: cost })
  }

  return (
    <Modal isOpen={true} onClose={onClose} title={filament ? 'Edit Filament' : 'Add Filament'} size="md">
      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">Brand</label>
          <input
            type="text"
            value={form.brand}
            disabled={!!filament?.catalogue_code}
            onChange={(e) => setForm({ ...form, brand: e.target.value })}
            required
            placeholder="Bambu Lab, Polymaker, eSUN..."
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          />
        </div>

        <div>
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">Name</label>
          <input
            type="text"
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            required
            placeholder="Matte Black, Silk Gold..."
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          />
        </div>

        <div className="grid grid-cols-2 gap-4">
          <div>
            <label className="block text-sm text-[var(--brand-text-muted)] mb-1">Material</label>
            <select
              // Normalize only the displayed choice. An unrelated edit must
              // preserve the stored spelling; explicit choices use exact labels.
              value={['ASA_AERO', 'ASA_CF', 'PET_CF', 'PPA_CF', 'TPU_AMS'].includes(form.material)
                ? form.material.replace(/_/g, '-') : form.material ?? ''}
              disabled={!!filament?.catalogue_code}
              onChange={(e) => setForm({ ...form, material: e.target.value })}
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
            >
              {form.material == null && <option value="">Material unrecognised</option>}
              {form.material === 'OTHER' && <option value="OTHER">Other (material unrecognised)</option>}
              <option value="PLA">{materialLabel('PLA')}</option>
              <option value="PLA-S">{materialLabel('PLA-S')} (Support)</option>
              <option value="PLA-CF">{materialLabel('PLA-CF')}</option>
              <option value="PETG">{materialLabel('PETG')}</option>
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
              <option value="PVA">{materialLabel('PVA')} (Support)</option>
              <option value="HIPS">{materialLabel('HIPS')}</option>
            </select>
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-text-muted)] mb-1">Color Hex</label>
            <div className="flex gap-2">
              <input
                type="text"
                value={form.color_hex}
                onChange={(e) => setForm({ ...form, color_hex: e.target.value.replace('#', '') })}
                placeholder="FF5733"
                maxLength={6}
                className="flex-1 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] font-mono"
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
          <label className="block text-sm text-[var(--brand-text-muted)] mb-1">Cost per Gram</label>
          <input
            type="number"
            step="0.001"
            min="0"
            value={form.cost_per_gram}
            onChange={(e) => setForm({ ...form, cost_per_gram: e.target.value })}
            placeholder="0.025 (leave blank for global default)"
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)]"
          />
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">Used for cost calculation. Leave blank to use system default.</p>
        </div>

        <div data-modal-footer className="flex gap-3 pt-2">
          <button
            type="button"
            onClick={onClose}
            className="flex-1 px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-[var(--brand-text-secondary)]"
          >
            Cancel
          </button>
          <button
            type="submit"
            className="flex-1 px-4 py-2 bg-[var(--brand-primary)] hover:opacity-90 rounded-md text-white"
          >
            {filament ? 'Save Changes' : 'Add Filament'}
          </button>
        </div>
      </form>
    </Modal>
  )
}
