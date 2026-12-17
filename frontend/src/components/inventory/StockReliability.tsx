import StockSection from './StockSection'
import SpoolColor, { colorCode } from './SpoolColor'
import type { Spool } from '../../types'
import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { materialLabel } from '../../utils/shared'
import Table from '../ui/Table'
import BulkReceive from './BulkReceive'
import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { spools, filaments } from '../../api/inventory'
import type { ReorderRow } from '../../api/inventory'
import { Button, Modal } from '../ui'
import { canDo } from '../../permissions'
import type { PurchasePrincipal } from './PurchaseEvidenceModal'

function stockColorKey(material: string | null | undefined, color: string) {
  return [material?.trim() || 'UNKNOWN', color.trim().replace(/^#+/, '')].join(':').toUpperCase()
}

export default function StockReliability({ orgId, inventory = [] }: { orgId?: number | null; inventory?: Spool[] }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const { data: principal } = useQuery<PurchasePrincipal | null>({ queryKey: ['auth', 'me'], enabled: false })
  // The selected org is a read filter; receiving and policy edits use the
  // authenticated org. Don't offer writes from a different org's view.
  const editable = canDo('spools.edit') && (orgId == null || orgId === principal?.group_id)
  const [bulk, setBulk] = useState(false)
  const [receiving, setReceiving] = useState(false)
  const [editing, setEditing] = useState<ReorderRow | null>(null)
  const [threshold, setThreshold] = useState('1000')
  const [received, setReceived] = useState<number[]>([])
  const [form, setForm] = useState({ filament_id: '', color_name: '', color_hex: '', quantity: '1', initial_weight_g: '1000', storage_location: '', sealed: true })
  const rollup = useQuery({ queryKey: ['spools', 'reorder', orgId], queryFn: () => spools.reorder(orgId) })
  const library = useQuery({ queryKey: ['filaments', 'receiving'], queryFn: filaments.list, enabled: receiving })
  const policy = useMutation({ mutationFn: spools.setReorderPolicy, retry: false,
    onSuccess: () => { client.invalidateQueries({ queryKey: ['spools'] }); setEditing(null) } })
  const receive = useMutation({ mutationFn: spools.receive, retry: false,
    onSuccess: result => { client.invalidateQueries({ queryKey: ['spools'] }); setReceived(result.spools.map(s => s.id)); setReceiving(false) } })
  // A named reorder group can include different shades. Only show an unambiguous code.
  const colors = new Map<string, string | null>()
  for (const spool of inventory) {
    const hex = colorCode(spool.color_hex) || colorCode(spool.filament_color_hex)
    if (!hex || !spool.color_name) continue
    const key = stockColorKey(spool.filament_material, spool.color_name)
    colors.set(key, colors.has(key) && colors.get(key) !== hex ? null : hex)
  }
  return <StockSection section="reorder" title={rollup.isError ? t('stock.failed') : t('stock.to_order')}
    count={rollup.data?.filter(row => row.reorder).length}>
    <section data-reorder-stock className="mb-6 space-y-3" aria-label={t('stock.reorder')}>
    <div className="flex flex-wrap gap-3 items-center"><h2 className="text-lg">{t('stock.overview')}</h2>
      {editable && <Button onClick={() => { setReceived([]); setBulk(true) }}>{t('stock.bulk')}</Button>}
      {editable && <Button onClick={() => { receive.reset(); setReceived([]); setReceiving(true) }}>{t('stock.receive')}</Button>}
    </div>
    <p className="text-sm text-[var(--brand-text-muted)]">{t('stock.explanation')}</p>
    {rollup.isPending && <p>{t('stock.loading')}</p>}
    {rollup.isError && <p role="alert">{t('stock.failed')} <button onClick={() => rollup.refetch()}>{t('common.retry')}</button></p>}
    {rollup.data?.length === 0 && <p>{t('stock.empty')}</p>}
    {rollup.data && <div tabIndex={0} role="region" aria-label={t('stock.reorder')} className="overflow-x-auto"><Table className="w-full text-sm text-left">
      <thead><tr>{[t('spools.material'), t('spools.color'), t('stock.sealed'), t('stock.open'), t('stock.total'), t('stock.threshold'), t('stock.order')].map(label => <th scope="col" key={label} className="p-2">{label}</th>)}</tr></thead>
      <tbody>{rollup.data.map(row => <tr key={`${row.material}:${row.color}`}>
        <td className="p-2">{materialLabel(row.material)}</td><td className="p-2"><SpoolColor label={row.color_name || row.color}
          hex={colors.get(stockColorKey(row.material, row.color)) || colorCode(row.color)} /></td>
        <td className="p-2">{t('stock.rolls', { count: row.sealed_rolls, weight: row.sealed_g.toFixed(0) })}</td><td className="p-2">{row.open_g.toFixed(0)} g</td><td className="p-2">{row.total_g.toFixed(0)} g</td>
        <td className="p-2">{editable ? <button className="underline" aria-label={t('stock.set', { material: materialLabel(row.material), color: row.color })} onClick={() => { policy.reset(); setEditing(row); setThreshold(String(row.threshold_g)) }}>{row.threshold_g} g</button> : `${row.threshold_g} g`}</td>
        <td className="p-2">{row.reorder ? t('stock.buy', { weight: row.shortfall_g.toFixed(0) }) : t('stock.sufficient')}</td>
      </tr>)}</tbody>
    </Table></div>}
    {editing && <Modal closeLabel={t('common.close')} isOpen title={t('stock.reorder_threshold')} onClose={() => setEditing(null)}><form className="space-y-3" onSubmit={event => { event.preventDefault(); policy.mutate({ material: editing.material, color: editing.color, threshold_g: Number(threshold) }) }}>
      <label>{t('stock.grams')}<input aria-label={t('stock.grams')} type="number" min="0" max="10000000" step="1" required value={threshold} onChange={e => setThreshold(e.target.value)} /></label>
      {policy.isError && <p role="alert">{requestMessage(policy.error, t)}</p>}<Button type="submit" disabled={policy.isPending}>{t('stock.save')}</Button>
    </form></Modal>}
    {receiving && <Modal closeLabel={t('common.close')} isOpen title={t('stock.store')} onClose={() => setReceiving(false)}><form className="space-y-3" onSubmit={event => { event.preventDefault(); receive.mutate({ ...form, color_name: form.color_name || undefined, color_hex: form.color_hex || undefined, filament_id: Number(form.filament_id), quantity: Number(form.quantity), initial_weight_g: Number(form.initial_weight_g) }) }}>
      <label className="block">{t('slot.filament')}<select aria-label={t('stock.incoming')} required value={form.filament_id} onChange={e => setForm({ ...form, filament_id: e.target.value })}><option value="">{t('slot.pick_filament')}</option>{library.data?.map(f => <option key={f.id} value={String(f.id).replace('lib_', '')}>{f.brand} {f.name} ({materialLabel(f.material)})</option>)}</select></label>
      {library.isError && <p role="alert">{t('stock.no_filaments')}</p>}
      <label className="block">{t('stock.name')}<input aria-label={t('stock.name')} required={form.sealed} maxLength={100} value={form.color_name} onChange={e => setForm({ ...form, color_name: e.target.value })} /></label>
      <label className="block">{t('stock.hex_optional')}<input aria-label={t('stock.hex')} pattern="#?[0-9A-Fa-f]{6}" value={form.color_hex} onChange={e => setForm({ ...form, color_hex: e.target.value })} /></label>
      <label className="block">{t('stock.number')}<input aria-label={t('stock.number')} type="number" min="1" max="100" step="1" required value={form.quantity} onChange={e => setForm({ ...form, quantity: e.target.value })} /></label>
      <label className="block">{t('stock.net')}<input aria-label={t('stock.net')} type="number" min="1" max="100000" required value={form.initial_weight_g} onChange={e => setForm({ ...form, initial_weight_g: e.target.value })} /></label>
      <label className="block">{t('stock.location')}<input aria-label={t('stock.location')} maxLength={100} required value={form.storage_location} onChange={e => setForm({ ...form, storage_location: e.target.value })} /></label>
      <label className="block"><input type="checkbox" checked={form.sealed} onChange={e => setForm({ ...form, sealed: e.target.checked })} /> {t('stock.factory')}</label>
      {receive.isError && <p role="alert">{requestMessage(receive.error, t)}</p>}
      <Button type="submit" disabled={receive.isPending || !library.data}>{t('stock.into_storage')}</Button>
    </form></Modal>}
    {bulk && <BulkReceive onClose={() => setBulk(false)} onReceived={ids => { setReceived(ids); setBulk(false) }} />}
    {received.length > 0 && <div role="status"><p>{t('stock.received', { count: received.length })}</p>
      {Array.from({ length: Math.ceil(received.length / 40) }, (_, i) => <a key={i} className="underline block" target="_blank" rel="noopener noreferrer" href={`/api/spools/labels/batch?spool_ids=${received.slice(i * 40, (i + 1) * 40).join(',')}`}>{t('stock.printable', { number: i + 1 })}</a>)}
    </div>}
    </section>
  </StockSection>
}
