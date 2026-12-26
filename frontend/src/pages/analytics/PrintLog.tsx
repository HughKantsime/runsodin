import { jobStatusLabel } from '../../components/jobs/jobUtils'
import { metricFormat } from './metricFormat'
import { useTranslation } from '../../contexts/I18nContext'
import { ArchiveFilament } from '../../components/archives/ArchiveMaterial'
import PrintFailureControl from '../../components/jobs/PrintFailureControl'
import PageState from '../../components/ui/PageState'
import ExpandableNote from '../../components/ui/ExpandableNote'
import Table from '../../components/ui/Table'
import { displayName } from '../../utils/displayName'
import { useState, useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import toast from 'react-hot-toast'
import { useQuery } from '@tanstack/react-query'
import { archives, printers as printersApi } from '../../api'
import { ClipboardList, Search, Download, Clock, ChevronLeft, ChevronRight } from 'lucide-react'
import { durationLabel, formatDate } from '../../utils/shared'
import { RowCard, RowCardList } from '../../components/ui/RowCard'
import { useMediaQuery } from '../../hooks/useMediaQuery'

const STATUS_BADGES = {
  completed: 'bg-green-600/20 text-green-400',
  failed: 'bg-red-600/20 text-red-400',
  cancelled: 'bg-yellow-600/20 text-yellow-400',
}

export default function PrintLog() {
  const { t, formatLocale } = useTranslation()
  const { number, countOf } = metricFormat(t)
  const grams = (value: number) => number(value, 1, text => `${text}g`)
  const formatDuration = (seconds: number | null) => seconds ? durationLabel(Math.floor(seconds / 60), t) : '--'
  const [searchParams, setSearchParams] = useSearchParams()
  const [exporting, setExporting] = useState(false)
  const compact = useMediaQuery('(max-width: 639px)')

  const [page, setPage] = useState(() => {
    const p = parseInt(searchParams.get('page'), 10)
    return p > 0 ? p : 1
  })
  const [search, _setSearch] = useState(() => searchParams.get('q') || '')
  const [searchInput, setSearchInput] = useState(() => searchParams.get('q') || '')
  const [filterPrinter, _setFilterPrinter] = useState(() => searchParams.get('printer') || '')
  const [filterStatus, _setFilterStatus] = useState(() => searchParams.get('status') || '')

  const updateSearchParams = useCallback((updates: Record<string, string>) => {
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      Object.entries(updates).forEach(([key, value]) => {
        if (value && value !== '') {
          next.set(key, value)
        } else {
          next.delete(key)
        }
      })
      return next
    }, { replace: true })
  }, [setSearchParams])

  const setSearch = useCallback((value) => {
    _setSearch(value)
    updateSearchParams({ q: value })
  }, [updateSearchParams])

  const setFilterPrinter = useCallback((value) => {
    _setFilterPrinter(value)
    setPage(1)
    updateSearchParams({ printer: value, page: '' })
  }, [updateSearchParams])

  const setFilterStatus = useCallback((value) => {
    _setFilterStatus(value)
    setPage(1)
    updateSearchParams({ status: value, page: '' })
  }, [updateSearchParams])

  const { data: printerList } = useQuery({
    queryKey: ['printers-list'],
    queryFn: () => printersApi.list(),
  })

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['print-log', page, search, filterPrinter, filterStatus],
    queryFn: () => archives.log({
      page,
      per_page: 50,
      search: search || undefined,
      printer_id: filterPrinter || undefined,
      status: filterStatus || undefined,
    }),
  })

  const handleExport = async () => {
    if (exporting) return
    setExporting(true)
    let url: string | undefined
    try {
      const csv = await archives.logExport({
        search: search || undefined,
        printer_id: filterPrinter || undefined,
        status: filterStatus || undefined,
      })
      if (typeof csv !== 'string') throw new Error(t('printHistory.unexpected'))
      const blob = new Blob([csv], { type: 'text/csv' })
      url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = 'print_log.csv'
      a.click()
    } catch (err: any) {
      toast.error(t('printHistory.error', { error: err?.message || t('common.unknown_error') }))
    } finally {
      if (url) URL.revokeObjectURL(url)
      setExporting(false)
    }
  }

  const items = data?.items || []
  const total = data?.total || 0
  const totalPages = Math.ceil(total / 50) || 1

  return (
    <div className="p-4 md:p-6">
      {/* Header */}
      <div className="flex items-center gap-3 mb-4 md:mb-6">
        <ClipboardList className="text-[var(--brand-primary)]" size={24} />
        <div>
          <h1 className="text-xl md:text-2xl font-display font-bold">{t('nav.log')}</h1>
          <p className="text-[var(--brand-text-muted)] text-sm mt-1">{t('printHistory.entries', countOf(total))}</p>
          <p className="text-[var(--brand-text-muted)] text-xs mt-1" data-testid="page-purpose">{t('printHistory.description')}</p>
        </div>
      </div>

      {/* Filters */}
      <div className="flex flex-wrap items-center gap-2 mb-4">
        <div className="relative flex-1 min-w-[200px] max-w-xs">
          <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--brand-text-muted)]" />
          <input aria-label={t('printHistory.search')}
            type="text"
            value={searchInput}
            onChange={e => setSearchInput(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter') { setSearch(searchInput); setPage(1) } }}
            placeholder={t('archive.search_prints')}
            className="w-full pl-9 pr-3 py-2 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md text-sm"
          />
        </div>
        <select aria-label={t('archive.filter_by_printer')}
          value={filterPrinter}
          onChange={e => setFilterPrinter(e.target.value)}
          className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-2 text-sm"
        >
          <option value="">{t('archive.all_printers')}</option>
          {(printerList || []).map(p => (
            <option key={p.id} value={p.id}>{p.nickname || p.name}</option>
          ))}
        </select>
        <select aria-label={t('order.filter_by_status')}
          value={filterStatus}
          onChange={e => setFilterStatus(e.target.value)}
          className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-2 text-sm"
        >
          <option value="">{t('order.all_statuses')}</option>
          <option value="completed">{t('jobs.completed')}</option>
          <option value="failed">{t('jobs.failed')}</option>
          <option value="cancelled">{t('jobs.cancelled')}</option>
        </select>
        <button
          onClick={handleExport}
          disabled={exporting}
          className="flex items-center gap-1.5 px-3 py-2 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md text-sm hover:bg-[var(--brand-card-border)] transition-colors"
        >
          <Download size={14} />
          {t('auditLogs.export_csv')}
        </button>
      </div>

      {/* Table */}
      {isLoading ? (
        <PageState kind="loading" className="text-center py-12 text-[var(--brand-text-muted)]">{t('common.loading')}</PageState>
      ) : isError ? (
        <PageState kind="error" role="alert" className="py-8 text-center">
          <p>{t('printHistory.unavailable')}</p>
          <button onClick={() => refetch()} className="mt-3 px-3 py-2 rounded bg-[var(--brand-input-bg)]">{t('common.retry')}</button>
        </PageState>
      ) : items.length === 0 ? (
        <div className="text-center py-12 text-[var(--brand-text-muted)]">
          <ClipboardList size={40} className="mx-auto mb-3 opacity-30" />
          <p>{t('printHistory.empty')}</p>
        </div>
      ) : (
        <>
          {compact ? (
            <RowCardList label={t('printHistory.log')}>
              {items.map(item => (
                <RowCard
                  key={item.id}
                  title={displayName(item, t('common.unnamed_print'))}
                  status={
                    <span className={`px-2 py-0.5 rounded text-xs ${STATUS_BADGES[item.status] || 'bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)]'}`}>
                      {jobStatusLabel(item.status, t)}
                    </span>
                  }
                  actions={<PrintFailureControl outcomeAnswer={item.outcome_answer} outcomeAllowed={item.outcome_answer_allowed} canCorrect={item.failure_correction_allowed} printId={item.print_job_id} status={item.status} endedAt={item.completed_at} correction={item.failure_correction} />}
                  fields={[
                    [t('order.date'), formatDate(item.completed_at, formatLocale)],
                    [t('common.printer'), item.printer_display],
                    [t('quota.user'), item.user_name || '--'],
                    [t('jobs.duration'), formatDuration(item.actual_duration_seconds)],
                    [t('slot.filament'), <ArchiveFilament archive={item} format={grams} />],
                    ...(item.recording_note ? [[t('printHistory.recording'), item.recording_note] satisfies [string, string]] : []),
                  ]}
                />
              ))}
            </RowCardList>
          ) : (
          <div tabIndex={0} role="region" aria-label={t('printHistory.log')} className="overflow-x-auto rounded-md border border-[var(--brand-card-border)]">
            <Table className="w-full text-sm">
              <thead>
                <tr className="bg-[var(--brand-card-bg)] text-[var(--brand-text-muted)] text-xs">
                  <th scope="col" className="py-2 px-3 text-left">{t('order.date')}</th>
                  <th scope="col" className="py-2 px-3 text-left">{t('common.name')}</th>
                  <th scope="col" className="py-2 px-3 text-left hidden md:table-cell">{t('common.printer')}</th>
                  <th scope="col" className="py-2 px-3 text-left hidden lg:table-cell">{t('quota.user')}</th>
                  <th scope="col" className="py-2 px-3 text-left">{t('common.status')}</th>
                  <th scope="col" className="py-2 px-3 text-left hidden lg:table-cell">{t('jobs.duration')}</th>
                  <th scope="col" className="py-2 px-3 text-left hidden lg:table-cell">{t('slot.filament')}</th>
                </tr>
              </thead>
              <tbody>
                {items.map(item => (
                  <tr key={item.id} className="border-t border-[var(--brand-card-border)] hover:bg-[var(--brand-input-bg)]/50 transition-colors">
                    <td className="py-2 px-3 text-[var(--brand-text-muted)] text-xs whitespace-nowrap font-mono">{formatDate(item.completed_at, formatLocale)}</td>
                    <td className="py-2 px-3 font-medium max-w-[200px]">{displayName(item, t('common.unnamed_print'))}<PrintFailureControl compactNote outcomeAnswer={item.outcome_answer} outcomeAllowed={item.outcome_answer_allowed} canCorrect={item.failure_correction_allowed} printId={item.print_job_id} status={item.status} endedAt={item.completed_at} correction={item.failure_correction} />{item.recording_note && <ExpandableNote text={item.recording_note} />}</td>
                    <td className="py-2 px-3 text-[var(--brand-text-muted)] hidden md:table-cell">{item.printer_display}</td>
                    <td className="py-2 px-3 text-[var(--brand-text-muted)] hidden lg:table-cell">{item.user_name || '--'}</td>
                    <td className="py-2 px-3">
                      <span className={`px-2 py-0.5 rounded text-xs ${STATUS_BADGES[item.status] || 'bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)]'}`}>
                        {jobStatusLabel(item.status, t)}
                      </span>
                    </td>
                    <td className="py-2 px-3 text-[var(--brand-text-muted)] hidden lg:table-cell">
                      <span className="flex items-center gap-1"><Clock size={12} /> {formatDuration(item.actual_duration_seconds)}</span>
                    </td>
                    <td className="py-2 px-3 text-[var(--brand-text-muted)] hidden lg:table-cell">
                      <ArchiveFilament archive={item} format={grams} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </div>
          )}

          {/* Pagination */}
          {totalPages > 1 && (
            <div className="flex items-center justify-between mt-4">
              <span className="text-xs text-[var(--brand-text-muted)]">{t('printHistory.results', countOf(total))}</span>
              <div className="flex items-center gap-2">
                <button aria-label={t('archive.previous_page')}
                  onClick={() => { const p = Math.max(1, page - 1); setPage(p); updateSearchParams({ page: p > 1 ? String(p) : '' }) }}
                  disabled={page === 1}
                  className="p-1.5 rounded-md bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)] hover:bg-[var(--brand-card-border)] disabled:opacity-30"
                >
                  <ChevronLeft size={16} />
                </button>
                <span className="text-sm text-[var(--brand-text-muted)]">{number(page)} / {number(totalPages)}</span>
                <button aria-label={t('archive.next_page')}
                  onClick={() => { const p = Math.min(totalPages, page + 1); setPage(p); updateSearchParams({ page: p > 1 ? String(p) : '' }) }}
                  disabled={page === totalPages}
                  className="p-1.5 rounded-md bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)] hover:bg-[var(--brand-card-border)] disabled:opacity-30"
                >
                  <ChevronRight size={16} />
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  )
}
