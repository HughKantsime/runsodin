import { useEffect, useRef, useState } from 'react'
import { useInfiniteQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { ChevronDown, ListChecks } from 'lucide-react'
import { archives } from '../../api'
import { Button, PageHeader } from '../../components/ui'
import { useTranslation } from '../../contexts/I18nContext'
import { canDo } from '../../permissions'
import type { SettlementLine, SettlementQueueRow } from '../../types'
import { formatDate } from '../../utils/shared'
import SettlementForm from './SettlementForm'

function Slot({ line }: { line: SettlementLine }) {
  const { t, formatLocale } = useTranslation()
  const grams = (value: number) => `${value.toLocaleString(formatLocale, { maximumFractionDigits: 2 })} g`
  const amounts = {
    measured: t('settle_queue.measured'), ams_reading: t('settle_queue.ams_reading'),
    sliced_estimate: t('settle_queue.sliced_estimate'), unknown: t('settle_queue.unknown'),
  }
  const { balance_before: before, balance_after: after } = line
  return <li className="grid gap-2 border-b border-[var(--brand-card-border)] p-3 last:border-0 sm:grid-cols-2">
    <div>
      <p className="font-medium">{line.slot_number != null && <>{t('settle_queue.slot', { number: line.slot_number })} · </>}{line.spool_label || t('settle_queue.not_known')}</p>
      {line.spool_link !== 'not_known' && <p className="text-[var(--brand-text-secondary)]">{line.spool_link === 'start_snapshot' ? t('settle_queue.start_snapshot') : t('settle_queue.confirmed_later')}</p>}
    </div>
    <div>
      <p className="font-medium tabular-nums">{line.grams != null && <>{grams(line.grams)} · </>}{amounts[line.amount_source]}</p>
      <p className="tabular-nums text-[var(--brand-text-secondary)]">
        {before == null || after == null ? t('settle_queue.balance_unknown') : <>
          {t('settle_queue.balance', { before: grams(before), after: grams(after) })}
          {after < 0 && <strong className="block text-amber-600">{t('settle_queue.shortfall', { amount: grams(-after) })}</strong>}
        </>}
      </p>
    </div>
  </li>
}

export default function SettleQueue() {
  const { t, formatLocale } = useTranslation()
  const writable = canDo('archives.settle_filament')
  const [selected, setSelected] = useState<number>()
  const [skipped, setSkipped] = useState<number[]>([])
  const [expanded, setExpanded] = useState(false)
  const [busy, setBusy] = useState(false)
  const heading = useRef<HTMLHeadingElement>(null)
  const focusNext = useRef(false)
  const query = useInfiniteQuery({
    queryKey: ['settlement-queue'],
    initialPageParam: undefined as number | undefined,
    queryFn: ({ pageParam }) => archives.settlementQueue(pageParam),
    getNextPageParam: page => page.next_after ?? undefined,
    retry: false, refetchOnWindowFocus: false,
  })
  const rows = query.data?.pages.flatMap(page => page.rows).filter(row => !skipped.includes(row.archive_id)) ?? []
  const count = Math.max(0, (query.data?.pages[0].total ?? 0) - skipped.length)
  const current = rows.find(row => row.archive_id === selected) ?? rows[0]
  const name = (row: SettlementQueueRow) => row.print_name || t('settle_queue.print', { id: row.archive_id })
  const context = (row: SettlementQueueRow) => [row.printer_name, formatDate(row.completed_at, formatLocale)].filter(Boolean).join(' · ')
  function choose(id?: number) {
    focusNext.current = true
    setSelected(id)
    setExpanded(false)
  }
  function advance(skip: boolean) {
    if (skip) setSkipped(ids => [...ids, current.archive_id])
    choose(rows[rows.indexOf(current) + 1]?.archive_id)
  }
  useEffect(() => {
    if (focusNext.current && !busy && !query.isFetching && heading.current) {
      heading.current.focus()
      focusNext.current = false
    }
  })
  const more = query.hasNextPage && <Button variant="secondary" className="min-h-11" disabled={busy || query.isFetching}
    onClick={() => { focusNext.current = !current; query.fetchNextPage() }}>{t('settle_queue.more')}</Button>
  return <div className="p-4 text-sm [overflow-wrap:anywhere] md:p-6">
    <PageHeader icon={ListChecks} title={t('archive.settle_filament')} subtitle={t('settle_queue.guide')}>
      <Link className="inline-flex min-h-11 items-center underline" to="/archives?accounting=unresolved">{t('archive.print_archive')}</Link>
    </PageHeader>
    {!writable && <p className="mb-4">{t('settle_queue.read_only')}</p>}
    {query.isLoading ? <p role="status">{t('common.loading')}</p> : query.isError ? <p role="alert">
      {t('settle_queue.failed')} <Button onClick={() => query.refetch()}>{t('common.retry')}</Button>
    </p> : !current ? <>
      <h2 ref={heading} tabIndex={-1} className="mb-3 text-lg font-semibold">{skipped.length ? t('settle_queue.skipped') : t('settle_queue.empty')}</h2>
      {more}
    </> : <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
      <aside className="min-w-0">
        <Button variant="secondary" className="min-h-11 lg:hidden" aria-expanded={expanded} aria-controls="print-queue" onClick={() => setExpanded(!expanded)}>
          {t('settle_queue.queue', { count })} <ChevronDown size={16} />
        </Button>
        <div id="print-queue" className={`${expanded ? 'block' : 'hidden'} max-h-[50vh] space-y-2 overflow-y-auto lg:block lg:max-h-[75vh]`}>
          <h2 className="hidden font-semibold lg:block">{t('settle_queue.queue', { count })}</h2>
          <ul className="space-y-2">
            {rows.map(row => <li key={row.archive_id}>
              <button disabled={busy} aria-pressed={current.archive_id === row.archive_id} onClick={() => choose(row.archive_id)}
                className="block w-full rounded-lg border border-[var(--brand-card-border)] p-3 text-left hover:bg-[var(--brand-surface)] aria-pressed:border-[var(--brand-primary)] aria-pressed:bg-[var(--brand-surface)]">
                <strong className="block">{name(row)}</strong>
                <span className="block text-[var(--brand-text-secondary)]">{context(row)}</span>
                <span className="mt-1 block">{row.cause.title}</span>
                {row.later_balance && <strong className="block text-amber-600">{t('settle_queue.later')}</strong>}
              </button>
            </li>)}
          </ul>
          {more}
        </div>
      </aside>
      <article className="min-w-0 space-y-3">
        <div>
          <h2 ref={heading} tabIndex={-1} className="text-lg font-semibold"><span className="[overflow-wrap:anywhere]">{name(current)}</span></h2>
          <p className="text-[var(--brand-text-secondary)]">{context(current)}</p>
        </div>
        <div><p className="font-medium">{current.cause.title}</p><p>{current.cause.next_step}</p></div>
        {current.later_balance && <p className="font-semibold text-amber-600">{t('settle_queue.later')}</p>}
        {current.hidden_usage ? <p role="alert">{t('settle_queue.hidden')}</p> :
          <ul className="rounded-lg border border-[var(--brand-card-border)]">
            {current.lines.map((line, i) => <Slot key={i} line={line} />)}
          </ul>}
        {writable && !current.hidden_usage ?
          <SettlementForm key={current.archive_id} id={current.archive_id} queue={current} onBusy={setBusy}
            onCancel={() => advance(true)} onSettled={() => advance(false)} /> :
          <Button variant="secondary" className="min-h-11" onClick={() => advance(true)}>{t('settle_queue.skip')}</Button>}
      </article>
    </div>}
  </div>
}
