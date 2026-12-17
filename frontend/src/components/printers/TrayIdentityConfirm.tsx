import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { printers, spools as spoolApi } from '../../api'
import { sealedSpoolLabel, useSealedSlotMatches } from '../../hooks/useSealedSlotMatches'
import { canDo } from '../../permissions'

type Props = {
  printerId: number
  slot: number
  observedState: string
  boundSpool: number | null
  spools: { id: number; filament_brand: string | null; filament_name: string | null }[]
  filaments: { id: string | number; display_name: string; source: string }[]
  onConfirmed: () => void
}

export default function TrayIdentityConfirm({ printerId, slot, observedState, boundSpool, spools, filaments, onConfirmed }: Props) {
  const { t } = useTranslation()
  const [choosing, setChoosing] = useState(false)
  const [selected, setSelected] = useState('')
  const [library, setLibrary] = useState('')
  const [weight, setWeight] = useState('1000')
  const [created, setCreated] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [confirmed, setConfirmed] = useState<string | null>(null)
  const sealed = useSealedSlotMatches(printerId, slot, choosing && confirmed !== observedState, observedState)
  const sealedIds = new Set(sealed.map(s => s.id))
  if (confirmed === observedState) return null

  const confirmIdentity = async (decision: 'same' | 'new') => {
    setBusy(true)
    setError('')
    try {
      let spoolId = selected ? Number(selected) : created
      if (decision === 'new' && !spoolId && library) {
        const spool = await spoolApi.create({ filament_id: Number(library.replace(/^lib_/, '')), initial_weight_g: Number(weight), remaining_weight_g: Number(weight) })
        spoolId = spool.id
        setCreated(spoolId)
      }
      if (decision === 'new' && !spoolId) throw new Error(t('slot.create'))
      await printers.confirmTrayIdentity(printerId, slot, { observed_state: observedState, decision, ...(decision === 'new' ? { spool_id: spoolId! } : {}) })
      setConfirmed(observedState)
      onConfirmed()
    } catch (err) {
      setError(err instanceof Error ? requestMessage(err, t) ?? '' : t('slot.failed'))
    } finally {
      setBusy(false)
    }
  }

  return <div className="col-span-full min-w-0 [overflow-wrap:anywhere] rounded-md border border-amber-500/40 p-2 text-sm" onClick={e => e.stopPropagation()} onPointerDown={e => e.stopPropagation()}>
    <p>{t('slot.question', { number: slot })}</p>
    <p className="text-xs text-[var(--brand-text-muted)]">{t('slot.held')}</p>
    {canDo('printers.slots') && <>
      <div className="flex gap-3 mt-2">
        <button disabled={busy || boundSpool == null} onClick={() => confirmIdentity('same')}>{t('slot.same')}</button>
        <button disabled={busy} onClick={() => setChoosing(true)}>{t('slot.new')}</button>
      </div>
      {choosing && <div className="space-y-2 mt-2">
        <select aria-label={t('slot.new')} value={selected} disabled={busy || created != null} onChange={e => setSelected(e.target.value)} className="w-full bg-[var(--brand-input-bg)]">
          <option value="">{t('slot.pick')}</option>
          {sealed.length > 0 && <optgroup label={t('slot.sealed')}>
            {sealed.map(s => <option key={s.id} value={s.id}>{sealedSpoolLabel(s)}</option>)}
          </optgroup>}
          {spools.filter(s => s.id !== boundSpool && !sealedIds.has(s.id)).map(s => <option key={s.id} value={s.id}>#{s.id} {s.filament_brand} {s.filament_name}</option>)}
        </select>
        {!selected && canDo('spools.edit') && <>
          <label className="block">{t('slot.from_record')}
            <select aria-label={t('slot.for_new')} value={library} disabled={busy || created != null} onChange={e => setLibrary(e.target.value)} className="w-full bg-[var(--brand-input-bg)]">
              <option value="">{t('slot.pick_filament')}</option>
              {filaments.filter(f => f.source === 'library').map(f => <option key={f.id} value={f.id}>{f.display_name}</option>)}
            </select>
          </label>
          <label>{t('slot.initial')} <input aria-label={t('slot.initial')} type="number" min="1" value={weight} disabled={busy || created != null} onChange={e => setWeight(e.target.value)} className="bg-[var(--brand-input-bg)] w-24" /></label>
        </>}
        <button disabled={busy || (!selected && !created && (!library || Number(weight) <= 0))} onClick={() => confirmIdentity('new')}>{busy ? t('common.saving') : t('slot.confirm_new')}</button>
      </div>}
    </>}
    {error && <p role="alert" className="text-red-400">{error}</p>}
  </div>
}
