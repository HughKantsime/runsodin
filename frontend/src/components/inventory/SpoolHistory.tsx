import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import { useState } from 'react'
import { useInfiniteQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { Link } from 'react-router-dom'
import { spools, type SpoolHistoryRow } from '../../api/inventory'
import { canAccessPage, getCurrentUser } from '../../permissions'
import { formatDate } from '../../utils/shared'
import PageState from '../ui/PageState'

function description(row: SpoolHistoryRow, t: Translate) {
  const amount = row.grams == null ? '' : ` ${row.grams.toFixed(0)} g`
  switch (row.kind) {
    case 'print': return t('spools.printed', { amount })
    case 'manual': return t('spools.manual', { amount })
    case 'weigh': return t('spools.weighed', { amount })
    case 'edit': return row.balance_g == null ? t('spools.decreased', { amount }) : t('spools.set_balance', { weight: row.balance_g.toFixed(0) })
    case 'ams': return t('spools.ams', { amount })
    case 'ams_override':
      return row.before_g == null || row.after_g == null
        ? t('spools.override')
        : t('spools.replaced', { before: row.before_g.toFixed(0), after: row.after_g.toFixed(0) })
    case 'rfid_merge': return t('spools.merged')
    case 'rfid_undo': return t('spools.undone')
    case 'runout': return t('spools.runout')
    default: return t('spools.usage', { amount })
  }
}

function Changes({ spoolId }: { spoolId: number }) {
  const { t, formatLocale } = useTranslation()
  const user = getCurrentUser()
  const history = useInfiniteQuery({
    queryKey: ['spools', 'history', spoolId, user?.id, user?.group_id, user?.role],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => spools.history(spoolId, pageParam),
    getNextPageParam: page => page.next_cursor,
    retry: false,
    gcTime: 0,
  })
  const rows = history.data?.pages.flatMap(page => page.rows)
  const more = history.hasNextPage || history.isFetchNextPageError
  return <div className="max-h-96 overflow-y-auto [overflow-wrap:anywhere]">
    {rows && rows.length > 0 && <ol>
      {rows.map(row => <li key={row.id} className="border-t border-[var(--brand-card-border)] py-2">
        <div className="font-medium">{description(row, t)}</div>
        {row.reason && <div className="text-xs text-[var(--brand-text-muted)]">{row.reason}</div>}
        <time className="block text-xs text-[var(--brand-text-muted)]" dateTime={row.at ?? undefined}>
          {row.at ? formatDate(row.at, formatLocale) : t('spools.no_time')}
        </time>
        {row.job_name && <div>{row.job_id != null && canAccessPage('jobs')
          ? <Link className="underline" to={`/jobs?job=${row.job_id}`}>{row.job_name}</Link> : row.job_name}</div>}
        {row.printer_name && <div>{row.printer_id != null && canAccessPage('printers')
          ? <Link className="underline" to={`/printers/${row.printer_id}`}>{row.printer_name}</Link> : row.printer_name}</div>}
        {row.actor && <div>{t('spools.by', { actor: row.actor })}</div>}
      </li>)}
    </ol>}
    {rows?.length === 0 && <PageState kind="empty">{t('spools.no_changes')}</PageState>}
    {history.isFetching && <PageState kind="loading" role="status">{t('spools.loading_history')}</PageState>}
    {history.isError && <PageState kind="error" role="alert">{t('spools.history_failed')}</PageState>}
    {(history.isError || more) && <button type="button" className="min-h-11 underline" disabled={history.isFetching}
      onClick={() => history.isError && !history.isFetchNextPageError ? history.refetch() : history.fetchNextPage()}>
      {history.isError ? t('common.try_again') : t('spools.older')}
    </button>}
  </div>
}

export default function SpoolHistory({ spoolId }: { spoolId: number }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const Icon = open ? ChevronDown : ChevronRight
  return <section className="mb-2 min-w-0 text-sm text-[var(--brand-text-secondary)]">
    <button type="button" aria-expanded={open} className="flex min-h-11 items-center gap-1 font-medium"
      onClick={() => setOpen(!open)}><Icon size={16} aria-hidden />{t('maintenance.history')}</button>
    {open && <Changes spoolId={spoolId} />}
  </section>
}
