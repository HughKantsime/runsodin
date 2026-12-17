import { useTranslation } from '../../contexts/I18nContext'
import { english } from '../../i18n/translate'
import { useCallback, useEffect, useRef, useState } from 'react'
import { replenishment, PrintNextList, PrintNextRow, QueueItem, QueueResult } from '../../api/replenishment'
import { canDo } from '../../permissions'

/** "3 minutes ago", "2 days ago": how old a stock count is. */
export function age(seconds: number, t = english): string {
  if (seconds < 90) return t('age.now')
  const minutes = Math.round(seconds / 60)
  if (minutes < 90) return t('age.minutes', { count: minutes })
  const hours = Math.round(minutes / 60)
  if (hours < 36) return t('age.hours', { count: hours })
  return t('age.days', { count: Math.round(hours / 24) })
}

// Match QueueItem and QueueRequest limits; remaining demand is shown after reload.
const MAX_PLATES = 50, MAX_PRODUCTS = 100
const queueItem = (row: PrintNextRow): QueueItem => ({ product_id: row.product_id, recipe_id: row.recipe!.id, plates: Math.min((row.plates_needed ?? 0), MAX_PLATES) })
function label(row: PrintNextRow) {
  switch (row.status) {
    case 'ok': return 'In stock'
    case 'blocked': return 'Blocked'
    case 'below': return (row.plates_needed ?? 0) > 0 ? 'Print' : 'Covered'
    default: return null
  }
}

function stockLabel(stock: PrintNextRow['on_hand'], t = english) {
  if (!stock) return t('common.unknown')
  const values = { quantity: stock.quantity, age: age(stock.age_seconds, t) }
  if (stock.source === 'snapshot') return t('nextPrint.recorded', values)
  if (stock.source === 'square') return t('nextPrint.read', values)
  return `${stock.quantity} · ${stock.source}`
}

const tone: Record<string, string> = {
  Print: 'border-amber-500/60 text-amber-500', Covered: 'border-sky-500/60 text-sky-500',
  Blocked: 'border-red-500/60 text-red-400', 'In stock': 'border-emerald-500/60 text-emerald-500',
}
const button = 'min-h-[44px] w-full rounded-md border border-[var(--brand-card-border)] px-3 py-2 text-sm disabled:opacity-50 sm:w-auto'

export default function PrintNext() {
  const { t, formatLocale } = useTranslation()
  const plates = (count: number) => t('nextPrint.plates', { count })
  const states = { Print: t('nextPrint.print'), Covered: t('nextPrint.covered'), Blocked: t('nextPrint.blocked'), 'In stock': t('nextPrint.stock') }
  const allowed = canDo('products.assortment_preview')
  const [list, setList] = useState<PrintNextList | null>(null)
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [ready, setReady] = useState(false)
  const [result, setResult] = useState<QueueResult | null>(null), [canRefresh, setCanRefresh] = useState(false)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const load = useCallback(async (keepError = false) => {
    setBusy(true); if (!keepError) setError('')
    try {
      const next = await replenishment.list()
      setList(next)
      // Square is read at most once per interval: the button wakes when a new read is possible.
      if (timer.current) clearTimeout(timer.current)
      setCanRefresh(next.stock.refresh_in_seconds <= 0)
      if (next.stock.refresh_in_seconds > 0) timer.current = setTimeout(() => setCanRefresh(true), next.stock.refresh_in_seconds * 1000)
    } catch (e) { setError(e instanceof Error ? e.message : t('nextPrint.could_not_load_the_print')) } finally { setBusy(false) }
  }, [])
  useEffect(() => { if (allowed) void load(); return () => { if (timer.current) clearTimeout(timer.current) } }, [allowed, load])

  const send = async (items: QueueItem[]) => {
    if (!items.length || busy) return
    setBusy(true); setError(''); setResult(null)
    let failed = false
    try { setResult(await replenishment.queue(items, ready)) } catch (e) { failed = true; setError(e instanceof Error ? e.message : t('nextPrint.could_not_queue_the_plates')) }
    // Read the list again either way: queued plates now show as on the way. A queue error stays on screen.
    await load(failed)
  }

  if (!allowed) return null
  const rows = list?.rows ?? []
  const planning = list?.work_hidden === false && rows.some(r => 'shortfall' in r)
  const suggested = planning ? rows.filter(r => r.status === 'below' && (r.plates_needed ?? 0) > 0 && r.recipe) : []
  const all = suggested.slice(0, MAX_PRODUCTS).map(queueItem)
  const totalPlates = plates(all.reduce((sum, item) => sum + item.plates, 0))
  const names = new Map(rows.map(r => [r.product_id, r.product_name]))
  const stock = list?.stock
  const minutes = Math.round((stock?.cache_seconds ?? 0) / 60)
  return <section aria-labelledby="print-next-title" aria-busy={busy} className="mb-6 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-4">
    <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
      <div className="min-w-0">
        <h2 id="print-next-title" className="font-display text-lg font-bold">{t('nextPrint.print_next')}</h2>
        <p className="text-sm text-[var(--brand-text-secondary)]">{t('nextPrint.help')}</p>
      </div>
      <button type="button" className={button} disabled={busy || !canRefresh} onClick={() => void load()}>{t('common.refresh')}</button>
    </div>
    {list?.work_hidden && <p role="status" className="mt-3 text-sm break-words">{t('nextPrint.work_in_progress_is_hidden')}</p>}
    {stock && <p className="mt-2 text-sm break-words" data-testid="print-next-stock">
      {stock.read_at ? t('nextPrint.stock_read_from_square', { value: age(stock.age_seconds ?? 0, t), other: new Date(stock.read_at).toLocaleString(formatLocale) }) : stock.connected ? t('nextPrint.no_live_stock_read_yet') : t('nextPrint.square_is_not_connected')}
      {' '}{!canRefresh && stock.refresh_in_seconds > 0
        ? t('nextPrint.wait', { minutes: t('nextPrint.interval', { count: minutes }), count: stock.refresh_in_seconds })
        : t('nextPrint.reads', { count: minutes })}
    </p>}
    {stock?.error && <p role="status" className="mt-2 rounded-md border border-amber-500/60 p-2 text-sm break-words">{t('nextPrint.square_could_not_be_read', { error: stock.error })}</p>}
    {error && <p role="alert" className="mt-2 text-sm text-red-400 break-words">{error}</p>}
    {planning && result && <div role="status" className="mt-2 rounded-md border border-[var(--brand-card-border)] p-2 text-sm break-words">
      {result.queued.map(q => <p key={q.product_id}>{q.held ? t('nextPrint.held', { plates: plates(q.plates), product: names.get(q.product_id) ?? t('nextPrint.product', { id: q.product_id }) }) : t('nextPrint.ready', { count: q.plates, plates: plates(q.plates), product: names.get(q.product_id) ?? t('nextPrint.product', { id: q.product_id }) })}</p>)}
      {result.skipped.map(s => <p key={s.product_id}>{t('nextPrint.not_queued_for', { value: names.get(s.product_id) ?? t('nextPrint.product', { id: s.product_id }), reason: s.reason })}</p>)}
    </div>}
    {list && rows.length === 0 && <p className="mt-3 text-sm">{t('nextPrint.no_active_products_yet_set')}</p>}
    {list?.truncated && <p className="mt-2 text-sm">{t('nextPrint.only_the_first_1_000')}</p>}
    {suggested.length > 0 && <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
      <label className="flex min-h-[44px] items-center gap-2 text-sm"><input type="checkbox" checked={ready} disabled={busy} onChange={e => setReady(e.target.checked)} />{t('nextPrint.queue_as_ready_skip_the')}</label>
      <button type="button" className={button} disabled={busy} onClick={() => void send(all)}>{suggested.length > MAX_PRODUCTS ? t('nextPrint.queue_next_products', { MAX_PRODUCTS, plates: totalPlates }) : t('nextPrint.queue_all_suggested', { plates: totalPlates })}</button>
    </div>}
    {suggested.length > MAX_PRODUCTS && <p className="mt-2 text-sm">{t('nextPrint.queue_up_to_products_at', { MAX_PRODUCTS })}</p>}
    {!list && busy && <p role="status" className="mt-3 text-sm">{t('nextPrint.reading_stock')}</p>}
    <ol className="mt-3 space-y-3" aria-label={t('nextPrint.products_most_urgent_first')}>
      {rows.map(row => { const state = label(row); return <li key={row.product_id} className="rounded-md border border-[var(--brand-card-border)] p-3 text-sm break-words">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0">
            <h3 className="font-medium">{row.rank ? `${row.rank}. ` : ''}{row.product_name} <span className={`ml-1 inline-block rounded border px-1.5 py-0.5 text-xs ${state ? tone[state] : ''}`}>{state ? states[state] : row.status}</span></h3>
            <p>{row.rank_reason ? `${row.rank_reason} ` : ''}{row.reason}</p>
          </div>
          {row.status === 'below' && (row.plates_needed ?? 0) > 0 && row.recipe && <button type="button" className={`${button} shrink-0 border-[var(--brand-primary)]`} disabled={busy} aria-label={t('nextPrint.queue_for', { value: plates(queueItem(row).plates), product_name: row.product_name })}
            onClick={() => void send([queueItem(row)])}>{t('nextPrint.queue', { value: plates(queueItem(row).plates) })}</button>}
        </div>
        {row.recipe && (row.plates_needed ?? 0) > MAX_PLATES && <p className="mt-2">{t('nextPrint.suggested_queue_up_to_at', { value: plates((row.plates_needed ?? 0)), MAX_PLATES })}</p>}
        <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 sm:grid-cols-4">
          <div><dt className="text-xs text-[var(--brand-text-secondary)]">{t('nextPrint.on_hand')}</dt><dd>{stockLabel(row.on_hand, t)}</dd></div>
          <div><dt className="text-xs text-[var(--brand-text-secondary)]">{t('nextPrint.print_below_up_to')}</dt><dd>{row.reorder_point} / {row.target}</dd></div>
          {row.on_the_way && <div><dt className="text-xs text-[var(--brand-text-secondary)]">{t('nextPrint.on_the_way')}</dt><dd>{row.on_the_way.pieces}{row.on_the_way.awaiting_stock ? t('nextPrint.inspected_not_yet_in_square', { awaiting_stock: row.on_the_way.awaiting_stock }) : ''}</dd></div>}
          {'shortfall' in row && <div><dt className="text-xs text-[var(--brand-text-secondary)]">{t('jobMapping.short')}</dt><dd>{row.shortfall ?? t('common.unknown')}</dd></div>}
          {row.open_orders && <div><dt className="text-xs text-[var(--brand-text-secondary)]">{t('nextPrint.open_orders')}</dt><dd>{t('nextPrint.pieces', { count: row.open_orders.pieces })}</dd></div>}
          {row.velocity && <div><dt className="text-xs text-[var(--brand-text-secondary)]">{t('nextPrint.sold')}</dt><dd>{t('nextPrint.weekly', { units: row.velocity.units_per_week, source: row.velocity.source === 'ODIN orders' ? t('display.orders') : row.velocity.source, count: row.velocity.weeks })}</dd></div>}
        </dl>
        {row.recipe && <p className="mt-2">{t('nextPrint.plate_per_plate', { name: row.recipe.name, pieces_per_plate: row.recipe.pieces_per_plate, detail: row.recipe.hours_per_plate ? t('nextPrint.about_h_per_plate', { hours_per_plate: row.recipe.hours_per_plate }) : t('nextPrint.print_time_unknown'), materials: row.recipe.materials })}</p>}
      </li> })}
    </ol>
  </section>
}
