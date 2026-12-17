import { useTranslation } from '../../contexts/I18nContext'
import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { filaments as library } from '../../api'
import type { CreateFromTagChoices, OpenPrintTag } from '../../types/inventory'
import { materialLabel } from '../../utils/shared'

export default function CreateFromTag({ tag, busy, onConfirm, onCancel }: {
  tag: OpenPrintTag; busy: boolean
  onConfirm: (choices: CreateFromTagChoices) => Promise<void>; onCancel: () => void
}) {
  const { t } = useTranslation()
  const { data: filaments, isError, refetch } = useQuery({ queryKey: ['filaments'], queryFn: library.list })
  const norm = (value?: string | null) => value?.trim().toLowerCase()
  const libraryRows = filaments?.filter(f => /^lib_\d+$/.test(String(f.id))) ?? []
  const matches = libraryRows.filter(f => tag.material && tag.brand && tag.name &&
    norm(f.brand) === norm(tag.brand) && norm(f.name) === norm(tag.name) && norm(f.material) === norm(tag.material))
  const [choice, setChoice] = useState<string | null>(null)
  const selected = choice ?? (matches.length === 1 ? String(matches[0].id) : '')
  const [material, setMaterial] = useState('')
  const [full, setFull] = useState(String(tag.net_weight_g ?? ''))
  const [remaining, setRemaining] = useState(String(tag.remaining_weight_g ?? ''))
  const [editedTare, setEditedTare] = useState<string | null>(null)
  const selectedFilament = libraryRows.find(f => String(f.id) === selected)
  const tare = editedTare ?? String(tag.empty_spool_weight_g ?? selectedFilament?.empty_spool_weight_g ?? '')
  const temps = [
    [t('spoolTag.nozzle_min'), tag.nozzle_temp_min_c], [t('spoolTag.nozzle_max'), tag.nozzle_temp_max_c],
    [t('spoolTag.bed_min'), tag.bed_temp_min_c], [t('spoolTag.bed_max'), tag.bed_temp_max_c],
    [t('spoolTag.preheat'), tag.preheat_temp_c], [t('spoolTag.chamber'), tag.chamber_temp_c], [t('spoolTag.drying'), tag.drying_temp_c],
  ] as const
  function confirm(e: FormEvent) {
    e.preventDefault()
    if (busy) return
    void onConfirm({
      ...(selected === 'new' ? { create_filament: true, ...(!tag.material && { material: material.trim() }) } :
        { filament_id: Number(selected.replace(/^lib_/, '')) }),
      initial_weight_g: full === '' ? null : Number(full),
      remaining_weight_g: remaining === '' ? null : Number(remaining),
      spool_weight_g: tare === '' ? null : Number(tare),
    })
  }
  const inputClass = 'block w-full min-w-0 rounded border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-2'
  return <form className="space-y-3 text-sm break-words" onSubmit={confirm}>
    <h3 className="font-medium">{t('spoolTag.experimental')}</h3>
    {(tag.brand || tag.name) && <p>{[tag.brand, tag.name].filter(Boolean).join(' ')}</p>}
    <p>{tag.material ? materialLabel(tag.material) : t('spoolTag.unknown')}</p>
    {tag.color_hex && <p><span aria-hidden="true" className="mr-2 inline-block h-4 w-4 rounded-full align-middle border"
      style={{ backgroundColor: '#' + tag.color_hex }} />{t('spoolTag.color', { hex: tag.color_hex })}</p>}
    {tag.diameter_assumed ? <p>{t('spoolTag.assumed')}</p> : tag.diameter_mm != null && <p>{t('spoolTag.diameter')} {tag.diameter_mm} mm</p>}
    {tag.nominal_weight_g != null && <p>{t('spoolTag.nominal')} {tag.nominal_weight_g} g</p>}
    {temps.map(([name, value]) => value != null && <p key={name}>{name} {value} °C</p>)}
    {tag.ignored_values > 0 && <p>{t('spoolTag.ignored', { count: tag.ignored_values })}</p>}
    {isError && <p role="alert">{t('spoolTag.library_failed')} <button type="button" onClick={() => refetch()}>{t('common.try_again')}</button></p>}
    <label className="block">{t('slot.filament')}
      <select className={inputClass} required value={selected} onChange={e => setChoice(e.target.value)}>
        <option value="">{t('spoolTag.pick')}</option>
        {matches.map(f => <option key={f.id} value={f.id}>{f.brand} {f.name} ({materialLabel(f.material)})</option>)}
        <option value="new">{t('spoolTag.new')}</option>
        {libraryRows.filter(f => !matches.includes(f)).map(f =>
          <option key={f.id} value={f.id}>{f.brand} {f.name} ({materialLabel(f.material)})</option>)}
      </select>
    </label>
    {selected === 'new' && !tag.material && <label className="block">{t('spools.material')}
      <input className={inputClass} required maxLength={32} value={material} onChange={e => setMaterial(e.target.value)} />
    </label>}
    <p>{t('spoolTag.blank')}</p>
    <label className="block">{t('spoolTag.full')}
      <input className={inputClass} type="number" min="0" max="100000" step="any" value={full} onChange={e => setFull(e.target.value)} />
    </label>
    <label className="block">{t('spoolTag.remaining_weight')}
      <input className={inputClass} type="number" min="0" max={full || undefined} step="any" value={remaining} onChange={e => setRemaining(e.target.value)} />
    </label>
    <label className="block">{t('spoolTag.tare')}
      <input className={inputClass} type="number" min="0" max="100000" step="any" value={tare} onChange={e => setEditedTare(e.target.value)} />
    </label>
    <div className="flex flex-wrap gap-3">
      <button disabled={busy} className="rounded bg-[var(--brand-primary)] px-3 py-2 text-white" type="submit">{t('spoolTag.create')}</button>
      <button disabled={busy} type="button" onClick={onCancel}>{t('common.cancel')}</button>
    </div>
  </form>
}
