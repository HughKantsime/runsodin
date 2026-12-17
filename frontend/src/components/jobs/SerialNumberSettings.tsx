import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { getCurrentUser } from '../../permissions'
import { serialSequences, type Sequence, type SequenceDraft } from '../../api/serialSequences'

const field = 'block w-full rounded border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2'
const button = 'rounded border border-[var(--brand-card-border)] px-3 py-2'
const empty = (org: number): SequenceDraft => ({
  org_id: org || null, name: '', scope_kind: 'all', scope_id: null, prefix: '', date_part: '',
  pad: 4, reset: 'never', next_value: 1, active: true,
})

function SequenceForm({ org, existing, onSaved, onCancel }: {
  org: number; existing: Sequence | null; onSaved: (saved: Sequence) => void; onCancel: () => void
}) {
  const { t } = useTranslation()
  const [draft, setDraft] = useState<SequenceDraft>(() => {
    if (!existing) return empty(org)
    const { id, ...values } = existing
    return values
  })
  const [preview, setPreview] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const change = <K extends keyof SequenceDraft>(k: K, value: SequenceDraft[K]) => setDraft(prev => ({ ...prev, [k]: value }))
  useEffect(() => {
    let current = true
    setPreview('')
    const timer = setTimeout(async () => {
      try {
        const result = await serialSequences.preview({ ...draft, name: draft.name || 'Preview' }, existing?.id)
        if (current) setPreview(t('serial.next', { value: result.serials.join(', ') }))
      } catch (err) { if (current) setPreview(err instanceof Error ? err.message : t('serial.preview_unavailable')) }
    }, 200)
    return () => { current = false; clearTimeout(timer) }
  }, [draft, existing])
  return <form className="space-y-3" onSubmit={async e => {
    e.preventDefault(); setSaving(true); setError('')
    try {
      const { name, prefix, date_part, pad, reset, next_value, active } = draft
      const changes = { name, prefix, date_part, pad, reset, active,
        ...(next_value === existing?.next_value ? {} : { next_value }) }
      const saved = existing ? await serialSequences.edit(existing.id, changes) : await serialSequences.create(draft)
      onSaved(saved)
    } catch (err) { setError(err instanceof Error ? err.message : t('serial.could_not_save_the_sequence')); setSaving(false) }
  }}>
    <div className="grid gap-3 sm:grid-cols-3">
      <label>{t('common.name')}<input className={field} required maxLength={80} value={draft.name} onChange={e => change('name', e.target.value)} /></label>
      <label>{t('serial.number_pieces_for')}<select className={field} disabled={!!existing} value={draft.scope_kind} onChange={e => setDraft(d => ({...d, scope_kind: e.target.value as SequenceDraft['scope_kind'], scope_id: null}))}>
        <option value="all">{t('serial.all_prints')}</option><option value="product">{t('serial.one_product')}</option><option value="model">{t('serial.one_model')}</option>
      </select></label>
      {draft.scope_kind !== 'all' && <label>{draft.scope_kind === 'product' ? t('piece.product_id') : t('serial.model_id')}<input className={field} required disabled={!!existing} type="number" min="1" value={draft.scope_id ?? ''} onChange={e => change('scope_id', Number(e.target.value) || null)} /></label>}
      <label>{t('serial.prefix')}<input className={field} maxLength={16} value={draft.prefix} onChange={e => change('prefix', e.target.value)} /></label>
      <label>{t('serial.date_in_serial')}<select className={field} value={draft.date_part} onChange={e => change('date_part', e.target.value as SequenceDraft['date_part'])}>
        <option value="">{t('common.none')}</option>{['YYYY', 'YYYYMM', 'YYYYMMDD'].map(v => <option key={v}>{v}</option>)}</select></label>
      <label>{t('serial.minimum_counter_digits')}<input className={field} type="number" required min={1} max={12} value={draft.pad || ''} onChange={e => change('pad', Number(e.target.value))} /></label>
      <label>{t('serial.next_number')}<input className={field} type="number" required min={existing?.next_value ?? 1} max={Number.MAX_SAFE_INTEGER}
        disabled={!!existing && existing.next_value > Number.MAX_SAFE_INTEGER} value={draft.next_value || ''} onChange={e => change('next_value', Number(e.target.value))} /></label>
      <label>{t('serial.reset_counter')}<select className={field} value={draft.reset} onChange={e => change('reset', e.target.value as SequenceDraft['reset'])}>
        {(['never','yearly','monthly','daily'] as const).map(v => <option value={v} key={v}>{({ never: t('serial.never'), yearly: t('serial.yearly'), monthly: t('serial.monthly'), daily: t('serial.daily') })[v]}</option>)}</select></label>
      <label><input type="checkbox" checked={draft.active} onChange={e => change('active', e.target.checked)} /> {t('jobs.active')}</label>
    </div>
    <p>{t('serial.a_date_is_followed_by')}</p>
    {preview && <p className="break-all" aria-live="polite">{preview}</p>}
    {error && <p role="alert">{error}</p>}
    <button disabled={saving} className={button}>{t('serial.save_sequence')}</button> <button type="button" className={button} onClick={onCancel}>{t('common.cancel')}</button>
  </form>
}

function SequenceList({ org }: { org: number }) {
  const { t } = useTranslation()
  const [sequences, setSequences] = useState<Sequence[]>([])
  const [edit, setEdit] = useState<Sequence | null | undefined>(undefined)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    let current = true
    serialSequences.list(org).then(value => { if (current) setSequences(value) })
      .catch(e => { if (current) setError(e.message) }).finally(() => { if (current) setLoading(false) })
    return () => { current = false }
  }, [org])
  const saved = (seq: Sequence) => {
    setSequences(list => [...list.filter(s => s.id !== seq.id), seq]); setEdit(undefined); setError('')
  }
  return <>
    {loading && <p role="status">{t('serial.loading_sequences')}</p>}
    {error && <p role="alert">{error}</p>}
    {!loading && !error && !sequences.length && <p>{t('serial.no_sequences_yet')}</p>}
    <ul>{sequences.map(seq => <li key={seq.id} className="flex flex-wrap items-center gap-3">
      <span>{seq.name} · {seq.scope_kind === 'all' ? t('serial.all_prints') : (t.locale === 'en' ? seq.scope_kind : seq.scope_kind === 'model' ? t('printers.model') : t('labels.product')) + ' ' + seq.scope_id} · {seq.active ? t('jobs.active') : t('serial.inactive')}</span>
      <span className="hidden sm:inline-flex gap-2"><button className={button} onClick={() => setEdit(seq)}>{t('common.edit')}</button>
        {seq.active && <button className={button} onClick={async () => {
          try { saved(await serialSequences.edit(seq.id, { active: false })) } catch (e) { setError(e instanceof Error ? e.message : t('serial.could_not_deactivate_the_sequence')) }
        }}>{t('serial.deactivate')}</button>}</span>
    </li>)}</ul>
    <div className="hidden sm:block">{edit === undefined
      ? <button className={button} onClick={() => setEdit(null)}>{t('serial.add_sequence')}</button>
      : <SequenceForm key={edit?.id ?? 'new'} org={org} existing={edit} onSaved={saved} onCancel={() => setEdit(undefined)} />}</div>
  </>
}

export default function SerialNumberSettings() {
  const { t } = useTranslation()
  const actor = getCurrentUser()
  const [opened, setOpened] = useState(false)
  const [org, setOrg] = useState(String(actor?.group_id ?? 0))
  if (actor?.role !== 'admin') return null
  return <details onToggle={e => setOpened(e.currentTarget.open)}><summary>{t('piece.serial_numbers')}</summary>
    {opened && <div className="mt-3 space-y-3">
      <Link className="hidden sm:inline underline" to={'/jobs?view=serial-label-designer' + (Number(org) ? '&org_id=' + Number(org) : '')}>{t('serial.serial_label_designs')}</Link>
      {actor.group_id == null && <label>{t('serial.organization_id_0_for_installation')}<input className={field} type="number" min="0" value={org} onChange={e => setOrg(e.target.value)} /></label>}
      {/^\d+$/.test(org) && <SequenceList key={org} org={Number(org)} />}
    </div>}
  </details>
}
