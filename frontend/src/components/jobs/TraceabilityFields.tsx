import { useEffect, useState } from 'react'
import { useTranslation } from '../../contexts/I18nContext'
import { canDo, getCurrentUser } from '../../permissions'
import { traceability, type FieldDefinition, type FieldKind, type FieldSettings, type TraceabilityRecord } from '../../api/traceability'

const input = 'block min-w-0 w-full rounded border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2'
const button = 'max-w-full rounded border border-[var(--brand-card-border)] px-3 py-2 disabled:opacity-50'
const sections = ['file', 'model_revision', 'printer', 'nozzle', 'filament', 'slicer_settings', 'timestamps', 'operators', 'timelapses', 'provenance']
const kinds = { text: 'labels.text', number: 'reset.number', date: 'order.date', choice: 'customFields.choice' }

type Actions = { busy: boolean; run: (action: () => Promise<unknown>) => Promise<void> }

export function FieldValues({ record, busy, run, onSaved, onDirty }: Actions & {
  record: TraceabilityRecord; onSaved: (record: TraceabilityRecord) => void; onDirty: (dirty: boolean) => void
}) {
  const { t } = useTranslation()
  const [changes, setChanges] = useState<Record<string, string>>({})
  useEffect(() => {
    const keys = new Set(record.custom_field_definitions?.map(field => field.key))
    const pending = Object.entries(changes).filter(([key]) => keys.has(key))
    if (pending.length !== Object.keys(changes).length) setChanges(Object.fromEntries(pending))
    onDirty(pending.length > 0)
  }, [changes, record.custom_field_definitions, onDirty])
  const active = record.custom_field_definitions ?? []
  const values = record.custom_fields ?? []
  const locked = !!record.delivery.delivered_at
  const editable = !locked && canDo('jobs.inspect')
  const history = values.filter(v => !editable || !active.some(field => field.key === v.key && field.label === v.label))
  return <section className="space-y-2">
    <h4 className="font-semibold">{t('trace.fields')}</h4>
    {locked && <p>{t('trace.locked')}</p>}
    {!active.length && !values.length && <p>{t('trace.empty')}</p>}
    {history.map(v => <p key={v.key} className="whitespace-pre-wrap"><strong>{v.label}:</strong> {v.value}</p>)}
    {editable && active.length > 0 && <form className="space-y-2" onSubmit={event => {
      event.preventDefault()
      void run(async () => {
        const values = Object.fromEntries(Object.entries(changes).map(([k, v]) => [k, v.trim() ? v : null]))
        onSaved(await traceability.saveValues(record.job_id, record.attempt, values))
        setChanges({})
      })
    }}>
      {active.map(field => {
        const saved = values.find(v => v.key === field.key)?.value
        const control = {
          className: input, value: changes[field.key] ?? saved ?? '', disabled: busy,
          'aria-required': field.required,
          onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) => {
            const next = { ...changes, [field.key]: event.target.value }
            if (event.target.value === (saved ?? '')) delete next[field.key]
            setChanges(next)
          },
        }
        return <label key={field.key} className="block">
          {field.label}{field.required && ' (' + t('piece.required') + ')'}
          {field.kind === 'choice' ? <select {...control}>
            <option value="">—</option>
            {saved && !field.choices?.includes(saved) && <option disabled value={saved}>{saved}</option>}
            {field.choices?.map(option => <option key={option} value={option}>{option}</option>)}
          </select> : field.kind === 'text' ? <textarea {...control} rows={2} />
            : <input {...control} type={field.kind} step={field.kind === 'number' ? 'any' : undefined} />}
        </label>
      })}
      <button className={button} disabled={busy || !Object.keys(changes).length}>{t('trace.save_values')}</button>
    </form>}
  </section>
}

function moved<T>(items: T[], index: number, delta: number) {
  const next = [...items]
  next.splice(index + delta, 0, ...next.splice(index, 1))
  return next
}

function Move({ label, index, count, move }: { label: string; index: number; count: number; move: (delta: number) => void }) {
  const { t } = useTranslation()
  return <>
    <button type="button" className={button} aria-label={t('customFields.move_label_up', { label })} disabled={!index} onClick={() => move(-1)}>{t('customFields.up')}</button>
    <button type="button" className={button} aria-label={t('customFields.move_label_down', { label })} disabled={index === count - 1} onClick={() => move(1)}>{t('customFields.down')}</button>
  </>
}

export function FieldSetup({ busy, run, refresh }: Actions & { refresh: () => Promise<void> }) {
  const { t } = useTranslation()
  const actor = getCurrentUser()
  const [org, setOrg] = useState(String(actor?.group_id ?? 0))
  const [settings, setSettings] = useState<FieldSettings>()
  const [order, setOrder] = useState(sections)
  // Literal calls: the translation census only counts keys it can read in a t() call.
  const sectionLabels: Record<string, string> = {
    file: t('trace.section.file'), model_revision: t('trace.section.model_revision'), printer: t('trace.section.printer'),
    nozzle: t('trace.section.nozzle'), filament: t('trace.section.filament'), slicer_settings: t('trace.section.slicer_settings'),
    timestamps: t('trace.section.timestamps'), operators: t('trace.section.operators'), timelapses: t('trace.section.timelapses'),
    provenance: t('trace.section.provenance'),
  }
  const [saved, setSaved] = useState(false)
  const fields = settings?.fields ?? []
  const selected = settings?.layout ?? sections
  function update(fields: FieldDefinition[]) {
    if (settings) setSettings({ ...settings, fields })
    setSaved(false)
  }
  function change(index: number, patch: Partial<FieldDefinition>) {
    update(fields.map((field, i) => i === index ? { ...field, ...patch } : field))
  }
  function layout(next: string[], checked: string[]) {
    setOrder(next)
    if (settings) setSettings({ org_id: settings.org_id, fields, layout: next.filter(name => checked.includes(name)) })
    setSaved(false)
  }
  return <details>
    <summary className="cursor-pointer">{t('trace.setup')}</summary>
    <form className="mt-3 space-y-2" onSubmit={e => {
      e.preventDefault()
      void run(async () => {
        const loaded = await traceability.fields(Number(org))
        setSettings(loaded)
        setOrder([...new Set([...(loaded.layout ?? []), ...sections])])
        setSaved(false)
      })
    }}>
      {actor?.group_id == null && <label className="block">{t('trace.org')}
        <input className={input} type="number" min="0" required disabled={busy} value={org}
          onChange={e => { setOrg(e.target.value); setSettings(undefined) }} />
      </label>}
      <button disabled={busy} className={button}>{t('trace.load')}</button>
    </form>
    {settings && <form className="mt-3" onSubmit={e => {
      e.preventDefault()
      setSaved(false)
      void run(async () => {
        const cleaned = fields.map(field => field.kind === 'choice'
          ? { ...field, choices: field.choices?.filter(option => option.trim()) }
          : field)
        setSettings(await traceability.saveFields({ ...settings, fields: cleaned }))
        setSaved(true)
        await refresh()
      })
    }}>
      <fieldset disabled={busy} className="min-w-0 space-y-3">
        <legend className="font-semibold">{t('trace.fields')}</legend>
        {fields.map((field, i) => <fieldset key={field.key ?? i} className="min-w-0 space-y-2 border border-[var(--brand-card-border)] rounded p-3">
          <legend>{t('trace.field_number', { number: i + 1 })}</legend>
          <label className="block">{t('customFields.label')}
            <input className={input} value={field.label} maxLength={80} required onChange={e => change(i, { label: e.target.value })} />
          </label>
          <label className="block">{t('common.type')}
            <select className={input} value={field.kind} onChange={e => change(i, { kind: e.target.value as FieldKind, choices: null })}>
              {Object.entries(kinds).map(([kind, key]) => <option key={kind} value={kind}>{t(key)}</option>)}
            </select>
          </label>
          {field.kind === 'choice' && <label className="block">{t('customFields.choices_one_per_line')}
            <textarea className={input} required value={field.choices?.join('\n') ?? ''} onChange={e => change(i, { choices: e.target.value.split('\n') })} />
          </label>}
          <div className="flex flex-wrap items-center gap-3">
            <label><input type="checkbox" checked={field.required} onChange={e => change(i, { required: e.target.checked })} /> {t('piece.required')}</label>
            <label><input type="checkbox" checked={field.retired} onChange={e => change(i, { retired: e.target.checked })} /> {t('trace.retired')}</label>
          </div>
          <div className="flex flex-wrap gap-2">
            <Move label={field.label || t('trace.field_number', { number: i + 1 })} index={i} count={fields.length} move={delta => update(moved(fields, i, delta))} />
            <button className={button} type="button" onClick={() => update(fields.filter((_, j) => i !== j))}>{t('common.remove')}</button>
          </div>
        </fieldset>)}
        <button type="button" className={button} disabled={fields.length >= 200 || fields.filter(f => !f.retired).length >= 30} onClick={() => update([...fields, {
          label: '', kind: 'text', required: false, retired: false,
        }])}>{t('customFields.add_field')}</button>
        <h4 className="font-semibold">{t('trace.sections')}</h4>
        {settings.layout != null && <button type="button" className={button} onClick={() => {
          setOrder(sections)
          setSettings({ org_id: settings.org_id, fields, reset_layout: true })
          setSaved(false)
        }}>{t('trace.reset_layout')}</button>}
        {order.map((section, index) => {
          const label = sectionLabels[section] ?? section
          return <div className="flex flex-wrap items-center gap-2" key={section}>
            <label className="flex-1 min-w-28"><input type="checkbox" checked={selected.includes(section)}
              onChange={e => layout(order, e.target.checked ? [...selected, section] : selected.filter(s => s !== section))} /> {label}</label>
            <Move label={label} index={index} count={order.length} move={delta => layout(moved(order, index, delta), selected)} />
          </div>
        })}
        <button className={button}>{t('trace.save_settings')}</button>
        {saved && <p role="status">{t('vis.settings_saved')}</p>}
      </fieldset>
    </form>}
  </details>
}
