import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { labelDesigns, pieceLabelDesigns, renderUrl, type Design, type Element, type Layout, type Sheet } from '../../api/labelDesigns'
import LabelCanvas from '../../components/inventory/LabelCanvas'

const initial: Layout = { page: { width: 50.8, height: 25.4 }, elements: [] }
const sheetDefaults: Sheet = { paper: 'letter', rows: 4, columns: 2, gap_x: 0, gap_y: 0, margin_x: 5, margin_y: 5 }
const inputStyle = 'block w-full min-w-0 border rounded p-2 bg-[var(--brand-surface)]'
const button = 'rounded border px-3 py-2 disabled:opacity-50'
type CountKey = 'rows' | 'columns'
const clampCount = (value: number) => Math.min(30, Math.max(1, Math.trunc(value) || 1))

function fieldLabel(field: string, t: Translate) {
  const [entity, ...path] = field.split('.')
  const key = path[path.length - 1]
  const names: Record<string, string> = { id: 'ID', qr_code: t('labels.odin'), color_hex: t('stock.hex'),
    remaining_weight_g: t('labels.remaining'), initial_weight_g: t('labels.initial'), diameter_mm: t('filamentForm.diameter') }
  if (t.locale !== 'en') {
    const entities = { spool: t('stock.spool'), filament: t('slot.filament'), piece: t('labels.piece'), job: t('common.job'),
      printer: t('common.printer'), model: t('labels.model'), product: t('labels.product'), order: t('labels.order') }
    const subject = entities[entity] ?? entity
    if (path.length > 1) return [subject, t('labels.custom'), key].join(' · ')
    const fields = { ...names, color_name: t('stock.name'), storage_location: t('stock.location'), lot_number: t('labels.lot'),
      vendor: t('spoolForm.vendor'), notes: t('common.notes'), percent_remaining: t('spools.percent'), brand: t('spools.brand'),
      name: t('common.name'), material: t('spools.material'), article_number: t('filamentForm.article'), serial: t('labels.serial'),
      index: t('labels.index'), count: t('labels.count'), completed_at: t('labels.completed'), sku: 'SKU', number: t('labels.number') }
    return [subject, fields[key] ?? key].join(' · ')
  }
  const description = names[key] || key.replace(/_/g, ' ')
  return [entity[0].toUpperCase() + entity.slice(1), ...(path.length > 1 ? [t('labels.custom')] : []), description].join(' · ')
}

function NumberInput({ label, value, update, min = 0, max = 300, step = 'any' }: {
  label: string; value: number; update: (n: number) => void; min?: number; max?: number; step?: string
}) {
  return <label>{label}<input className={inputStyle} type="number" min={min} max={max} step={step}
    value={Number.isFinite(value) ? value : ''} onChange={e => update(e.target.valueAsNumber)} /></label>
}

export default function LabelDesigner({ audience, spools = [], orgId = null, subject = 'spool' }: {
  audience: string; subject?: 'spool' | 'piece'; orgId?: number | null; spools?: { id: number; org_id?: number | null; qr_code?: string | null }[]
}) {
  const { t } = useTranslation()
  const elementNames = { text: t('labels.text'), qr: t('labels.qr'), swatch: t('labels.swatch'), line: t('labels.line') }
  const addLabels = { text: t('labels.add_text'), qr: t('labels.add_qr'), swatch: t('labels.add_swatch'), line: t('labels.add_line') }
  const message = (error: unknown) => error instanceof Error ? requestMessage(error, t) : t('labels.failed')
  const piece = subject === 'piece'
  const api = piece ? pieceLabelDesigns : labelDesigns
  const key = piece ? 'piece-label-designs' : 'label-designs'
  const [serial, setSerial] = useState('')
  const cache = useQueryClient()
  const catalogue = useQuery({ queryKey: [key, audience, orgId], queryFn: () => api.list(orgId) })
  const [design, setDesign] = useState<Design | null>(null)
  const [name, setName] = useState('')
  const [layout, setLayout] = useState<Layout>(initial)
  const [countDraft, setCountDraft] = useState<Partial<Record<CountKey, string>>>({})
  const [shared, setShared] = useState(false)
  const [selected, select] = useState(0)
  const [sampleId, setSampleId] = useState(0)
  const [error, setError] = useState('')
  const [previewError, setPreviewError] = useState('')
  const [image, setImage] = useState('')
  const [busy, setBusy] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const builtin = design?.builtin
  const editable = !design || design.editable
  const owner = design ? design.org_id : shared ? null : catalogue.data?.org_id
  const previewOrg = owner ?? (catalogue.data?.can_share ? 0 : orgId)
  const otherOwner = owner != null && owner !== catalogue.data?.org_id
  const ownerCatalogue = useQuery({ queryKey: [key, audience, owner],
    queryFn: () => api.list(owner ?? null), enabled: otherOwner })
  const fieldCatalogue = otherOwner ? ownerCatalogue.data : catalogue.data
  const fields = (owner == null ? fieldCatalogue?.shared_fields : fieldCatalogue?.fields) || []
  const samples = spools.filter(spool => owner == null || spool.org_id == null || spool.org_id === owner)
  const spoolId = samples.find(spool => spool.id === sampleId)?.id || samples[0]?.id
  const box = layout.elements[selected]
  const page = layout.page
  const sheet = page.sheet

  useEffect(() => {
    setPreviewError('')
    if ((!piece && (!spoolId || builtin)) || owner === undefined) { setImage(''); return }
    let url = ''
    const controller = new AbortController()
    const timer = setTimeout(async () => {
      try {
        const blob = piece ? await pieceLabelDesigns.preview(layout, serial.trim(), previewOrg, controller.signal)
          : await labelDesigns.preview(layout, spoolId!, { orgId: owner ?? orgId, shared: owner === null }, controller.signal)
        if (controller.signal.aborted) return
        url = URL.createObjectURL(blob)
        setImage(url)
      } catch (e) {
        if (!controller.signal.aborted) { setPreviewError(message(e)); setImage('') }
      }
    }, 220)
    return () => { clearTimeout(timer); controller.abort(); if (url) URL.revokeObjectURL(url) }
  }, [layout, spoolId, builtin, owner, orgId, previewOrg, piece, serial, t])

  function open(row: Design | null) {
    setCountDraft({})
    setDesign(row); setName(row?.name || ''); setLayout(row?.spec || initial)
    setShared(!!row && row.org_id === null); select(0); setError(''); setDeleting(false)
  }
  function setPage(patch: Partial<Layout['page']>) { setLayout(v => ({ ...v, page: { ...v.page, ...patch } })) }
  function setSheet(patch: Partial<Sheet>) { setPage({ sheet: { ...sheetDefaults, ...sheet, ...patch } }) }
  function editCount(key: CountKey, raw: string) {
    setCountDraft(v => ({ ...v, [key]: raw }))
    const n = Number(raw)
    if (Number.isInteger(n) && n >= 1 && n <= 30) setSheet({ [key]: n })
  }
  function change(index: number, patch: Partial<Element>) {
    setLayout(v => ({ ...v, elements: v.elements.map((el, i) => i === index ? { ...el, ...patch } as Element : el) }))
  }
  function add(type: Element['type']) {
    const size = Math.min(15, page.width, page.height)
    const bounds = { x: 0, y: 0, width: type === 'text' ? page.width : size, height: type === 'line' ? 0.5 : size }
    const el: Element = type === 'text' ? { ...bounds, type, template: piece ? '{piece.serial}' : '{filament.name}', font_size: 10, bold: false, align: 'left' }
      : type === 'qr' ? { ...bounds, type, payload: 'code' } : { ...bounds, type }
    select(layout.elements.length); setLayout(v => ({ ...v, elements: [...v.elements, el] }))
  }
  async function persist(remove = false) {
    setBusy(true); setError('')
    try {
      if (remove && design) { await api.remove(design.id); open(null) }
      else {
        let spec = layout
        if (sheet) {
          const rows = clampCount(Number(countDraft.rows ?? sheet.rows))
          const columns = clampCount(Number(countDraft.columns ?? sheet.columns))
          spec = { ...layout, page: { ...page, sheet: { ...sheet, rows, columns } } }
        }
        open(design ? await api.update(design.id, name, spec) : await api.create(name, spec, owner ?? null))
      }
      await cache.invalidateQueries({ queryKey: [key, audience] })
    } catch (e) { setError(message(e)) } finally { setBusy(false) }
  }
  return <section className="max-w-5xl mx-auto p-4 space-y-4">
    <Link className="underline" to={piece ? "/jobs" : "/spools"}>{piece ? t('labels.jobs') : t('filament.back')}</Link>
    <h1 className="text-2xl font-bold">{piece ? t('labels.serial_designer') : t('spools.designer')}</h1>
    {catalogue.error && <p role="alert">{message(catalogue.error)}</p>}
    <fieldset disabled={busy} className="min-w-0 space-y-4">
      <label>{t('labels.design')}<select aria-label={t('labels.design')} className={inputStyle} value={design?.id || ''} onChange={e => open(catalogue.data?.designs.find(d => d.id === e.target.value) || null)}>
        <option value="">{t('labels.new')}</option>
        {catalogue.data?.designs.map(d => <option key={d.id} value={d.id}>{d.name}{d.builtin ? t('labels.built_in') : d.org_id === null ? t('labels.shared') : ''}</option>)}
      </select></label>
      <div className="grid md:grid-cols-2 items-start gap-6">
        <div className="min-w-0 space-y-3">
          <fieldset disabled={!editable} className="min-w-0 space-y-3">
            <label>{t('labels.name')}<input className={inputStyle} maxLength={60} value={name} onChange={e => setName(e.target.value)} /></label>
            {!design && catalogue.data?.can_share && catalogue.data.org_id !== null && <label className="block">
              <input type="checkbox" checked={shared} onChange={e => setShared(e.target.checked)} /> {t('labels.share')}</label>}
            <div className="grid grid-cols-2 gap-2">
              <NumberInput label={t('labels.width')} min={10} value={page.width} update={width => setPage({ width })} />
              <NumberInput label={t('labels.height')} min={10} value={page.height} update={height => setPage({ height })} />
            </div>
            <label className="block"><input type="checkbox" checked={!!sheet} onChange={e => {
              setCountDraft({}); setPage({ sheet: e.target.checked ? sheetDefaults : null })
            }} /> {t('labels.arrange')}</label>
            {sheet && <div className="grid grid-cols-2 gap-2">
              <label>{t('labels.paper')}<select className={inputStyle} value={sheet.paper} onChange={e => setSheet({ paper: e.target.value as Sheet['paper'] })}>
                <option value="letter">US Letter</option><option value="a4">A4</option>
              </select></label>
              {([['rows', t('labels.rows')], ['columns', t('labels.columns')]] as const).map(([key, label]) =>
                <label key={key}>{label}<input className={inputStyle} type="number" min={1} max={30} step={1}
                  value={countDraft[key] ?? sheet[key]} onChange={e => editCount(key, e.target.value)}
                  onBlur={e => editCount(key, String(clampCount(e.target.valueAsNumber)))} /></label>)}
              {([['margin_x', t('labels.sides')], ['margin_y', t('labels.vertical')],
                ['gap_x', t('labels.column_gap')], ['gap_y', t('labels.row_gap')]] as const).map(([key, label]) =>
                <NumberInput key={key} label={label} value={sheet[key]} update={n => setSheet({ [key]: n })} />)}
            </div>}
            {!builtin && <div className="flex flex-wrap gap-2">
              {(Object.keys(elementNames) as Element['type'][]).filter(type => !piece || type !== 'swatch').map(type => <button className={button} key={type}
                disabled={layout.elements.length >= 20} onClick={() => add(type)}>{addLabels[type]}</button>)}
            </div>}
          </fieldset>
          {layout.elements.length > 0 && <label>{t('labels.element')}<select aria-label={t('labels.element')} className={inputStyle} value={selected} onChange={e => select(Number(e.target.value))}>
            {layout.elements.map((el, i) => <option key={i} value={i}>{i + 1}. {elementNames[el.type]}</option>)}
          </select></label>}
          {box && <fieldset disabled={!editable} className="min-w-0 space-y-2">
            <div className="grid grid-cols-2 gap-2">
              {([['x', t('labels.left')], ['y', t('labels.top')], ['width', t('labels.box_width')], ['height', t('labels.box_height')]] as const).map(([key, label]) =>
                <NumberInput key={key} label={label + ' (mm)'} value={box[key]} update={n => change(selected, { [key]: n })} />)}
            </div>
            {box.type === 'text' && <>
              <label>{t('labels.caption')}<textarea className={inputStyle} maxLength={2000} value={box.template} onChange={e => change(selected, { template: e.target.value })} /></label>
              <label>{t('labels.insert')}<select className={inputStyle} value="" onChange={e => change(selected, { template: box.template + '{' + e.target.value + '}' })}>
                <option value="">{t('labels.choose')}</option>{fields.map(field => <option key={field} value={field}>{fieldLabel(field, t)}</option>)}
              </select></label>
              <NumberInput label={t('labels.size')} value={box.font_size} min={4} max={144} update={font_size => change(selected, { font_size })} />
              <label>{t('labels.alignment')}<select className={inputStyle} value={box.align} onChange={e => change(selected, { align: e.target.value as typeof box.align })}>
                {(['left', 'center', 'right'] as const).map(a => <option key={a} value={a}>{({ left: t('labels.left'), center: t('labels.center'), right: t('labels.right') })[a]}</option>)}
              </select></label>
              <label className="block"><input type="checkbox" checked={box.bold} onChange={e => change(selected, { bold: e.target.checked })} /> {t('labels.bold')}</label>
            </>}
            {box.type === 'qr' && <label>{t('labels.opens')}<select className={inputStyle} value={box.payload} onChange={e => change(selected, { payload: e.target.value as 'code' | 'page' })}>
              <option value="code">{piece ? t('labels.serial') : t('labels.code')}</option><option value="page">{piece ? t('labels.record') : t('labels.page')}</option>
            </select></label>}
            <button className={button} onClick={() => { setLayout({ ...layout, elements: layout.elements.filter((_, i) => i !== selected) }); select(Math.max(0, selected-1)) }}>{t('labels.remove')}</button>
          </fieldset>}
        </div>
        <div className="min-w-0 space-y-3">
          {piece ? <label>{t('labels.preview_serial')}<input className={inputStyle} placeholder={t('labels.sample')}
            value={serial} onChange={e => setSerial(e.target.value)} /></label> : <label>{t('labels.preview_spool')}<select className={inputStyle} value={spoolId || ''} onChange={e => setSampleId(Number(e.target.value))}>
            {!samples.length && <option value="">{t('labels.none')}</option>}
            {samples.map(s => <option key={s.id} value={s.id}>{s.qr_code || t('slot.spool', { id: s.id })}</option>)}
          </select></label>}
          <LabelCanvas layout={layout} image={builtin && spoolId ? renderUrl(design.id, [spoolId], 'png', undefined, orgId) : image}
            selected={selected} select={select} editable={editable} change={change} />
          {previewError && <p role="status">{previewError}</p>}
        </div>
      </div>
      {!design && catalogue.data && owner === null && !catalogue.data.can_share && <p>{t('labels.owner')}</p>}
      {error && <p role="alert">{error}</p>}
      {editable && <div className="flex flex-wrap gap-2">
        <button className={button} disabled={!catalogue.data || !name.trim() || (!design && owner === null && !catalogue.data.can_share)} onClick={() => persist()}>{t('labels.save')}</button>
        {design && (deleting ? <>
          <button className={button} onClick={() => persist(true)}>{t('labels.confirm')}</button>
          <button className={button} onClick={() => setDeleting(false)}>{t('common.cancel')}</button>
        </> : <button className={button} onClick={() => setDeleting(true)}>{t('labels.delete')}</button>)}
      </div>}
    </fieldset>
  </section>
}
