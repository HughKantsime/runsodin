import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { filaments as library } from '../../api'
import type { CreateFromTagChoices, OpenPrintTag } from '../../types/inventory'
import { materialLabel } from '../../utils/shared'

export default function CreateFromTag({ tag, busy, onConfirm, onCancel }: {
  tag: OpenPrintTag; busy: boolean
  onConfirm: (choices: CreateFromTagChoices) => Promise<void>; onCancel: () => void
}) {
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
    ['Minimum nozzle', tag.nozzle_temp_min_c], ['Maximum nozzle', tag.nozzle_temp_max_c],
    ['Minimum bed', tag.bed_temp_min_c], ['Maximum bed', tag.bed_temp_max_c],
    ['Preheat', tag.preheat_temp_c], ['Chamber', tag.chamber_temp_c], ['Drying', tag.drying_temp_c],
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
    <h3 className="font-medium">Create a spool from this tag (Experimental)</h3>
    {(tag.brand || tag.name) && <p>{[tag.brand, tag.name].filter(Boolean).join(' ')}</p>}
    <p>{tag.material ? materialLabel(tag.material) : 'Unknown material'}</p>
    {tag.color_hex && <p><span aria-hidden="true" className="mr-2 inline-block h-4 w-4 rounded-full align-middle border"
      style={{ backgroundColor: '#' + tag.color_hex }} />Colour #{tag.color_hex}</p>}
    {tag.diameter_assumed ? <p>Diameter assumed 1.75 mm</p> : tag.diameter_mm != null && <p>Diameter {tag.diameter_mm} mm</p>}
    {tag.nominal_weight_g != null && <p>Nominal full weight {tag.nominal_weight_g} g</p>}
    {temps.map(([name, value]) => value != null && <p key={name}>{name} {value} °C</p>)}
    {tag.ignored_values > 0 && <p>Some tag values could not be used ({tag.ignored_values}).</p>}
    {isError && <p role="alert">Could not load the filament library. <button type="button" onClick={() => refetch()}>Try again</button></p>}
    <label className="block">Filament
      <select className={inputClass} required value={selected} onChange={e => setChoice(e.target.value)}>
        <option value="">Choose a filament</option>
        {matches.map(f => <option key={f.id} value={f.id}>{f.brand} {f.name} ({materialLabel(f.material)})</option>)}
        <option value="new">Create a new filament</option>
        {libraryRows.filter(f => !matches.includes(f)).map(f =>
          <option key={f.id} value={f.id}>{f.brand} {f.name} ({materialLabel(f.material)})</option>)}
      </select>
    </label>
    {selected === 'new' && !tag.material && <label className="block">Material
      <input className={inputClass} required maxLength={32} value={material} onChange={e => setMaterial(e.target.value)} />
    </label>}
    <p>Leave a missing weight blank if you haven’t weighed the spool yet.</p>
    <label className="block">Full filament weight (g)
      <input className={inputClass} type="number" min="0" max="100000" step="any" value={full} onChange={e => setFull(e.target.value)} />
    </label>
    <label className="block">Remaining filament weight (g)
      <input className={inputClass} type="number" min="0" max={full || undefined} step="any" value={remaining} onChange={e => setRemaining(e.target.value)} />
    </label>
    <label className="block">Empty spool weight (g, optional)
      <input className={inputClass} type="number" min="0" max="100000" step="any" value={tare} onChange={e => setEditedTare(e.target.value)} />
    </label>
    <div className="flex flex-wrap gap-3">
      <button disabled={busy} className="rounded bg-[var(--brand-primary)] px-3 py-2 text-white" type="submit">Create spool</button>
      <button disabled={busy} type="button" onClick={onCancel}>Cancel</button>
    </div>
  </form>
}
