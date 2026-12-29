import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import Table from '../../components/ui/Table'
import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { FileText, Download, ChevronLeft, ChevronRight } from 'lucide-react'
import { auditLogs, auth, printers } from '../../api'
import { PageHeader, SearchInput, Button, EmptyState, Select } from '../../components/ui'
import toast from 'react-hot-toast'
import type { User } from '../../types'
import { useLicense } from '../../LicenseContext'
import { RowCard, RowCardList } from '../../components/ui/RowCard'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { parseServerDate } from '../../utils/shared'
import { auditSentence } from '../../utils/auditSentence'

const ACTION_COLORS = {
  create: 'text-green-400',
  update: 'text-blue-400',
  delete: 'text-red-400',
  login: 'text-amber-400',
  schedule: 'text-purple-400',
  sync: 'text-cyan-400',
}

const ENTITY_TYPES = ['job', 'printer', 'spool', 'model', 'order', 'user', 'settings']
const ACTIONS = ['create', 'update', 'delete', 'login', 'schedule', 'sync']
const PAGE_SIZES = [25, 50, 100]

function summarizeDetails(details: any, t: Translate) {
  if (!details || typeof details !== 'object' || Array.isArray(details)) return JSON.stringify(details)
  const parts = []
  if (details.name) parts.push(details.name)
  if (details.status) parts.push(t('auditLogs.status_status', { status: details.status }))
  if (details.role) parts.push(t('auditLogs.role_role', { role: details.role }))
  if (details.changes && typeof details.changes === 'object') {
    const keys = Object.keys(details.changes)
    if (keys.length > 0) parts.push(t('auditLogs.changed_value', { value: keys.join(', ') }))
  }
  if (details.reason) parts.push(details.reason)
  if (details.ip) parts.push(t('auditLogs.from_ip', { ip: details.ip }))
  if (parts.length) return parts.join(' \u2022 ')
  const { _writer, ...visible } = details
  return _writer !== undefined && !Object.keys(visible).length ? t('auditLogs.raw_record') : JSON.stringify(visible)
}

const actorOf = (log: any, t: Translate): string | null => log.auth_kind === 'legacy_global_api_key' ? t('auditLogs.service_api_key') : log.username || null
function writerLabel(log: any, t: Translate) {
  switch (log.details?._writer) {
    case 'system': return t('auditLogs.writer_system')
    case 'server_tool': return t('auditLogs.writer_server_tool')
    case 'anonymous': return t('auditLogs.writer_anonymous')
    default: return null
  }
}
const userLabel = (log: any, t: Translate) => actorOf(log, t) ?? writerLabel(log, t) ?? t('auditLogs.no_user_recorded')

// The raw action and details stay one click away: auditors need the record as written.
function RawRecord({ log, expanded, onToggle }: { log: any; expanded: boolean; onToggle: () => void }) {
  const { t } = useTranslation()
  return (
    <>
      <button type="button" aria-expanded={expanded} onClick={onToggle} className="min-h-11 sm:min-h-0 text-xs underline text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] transition-colors">
        {expanded ? t('auditLogs.hide_raw_record') : t('auditLogs.raw_record')}
      </button>
      {expanded && (
        <pre data-testid="audit-raw" className="mt-1 text-xs whitespace-pre-wrap font-mono text-[var(--brand-text-secondary)]">
          {JSON.stringify({ action: log.action, entity_type: log.entity_type ?? null, entity_id: log.entity_id ?? null, details: log.details ?? null }, null, 2)}
        </pre>
      )}
    </>
  )
}

// Phone layout (< 640 px): same fields as the table row, stacked.
function AuditCard({ log, sentence, expanded, onToggle }: { log: any; sentence: string | null; expanded: boolean; onToggle: () => void }) {
  const { t, formatLocale } = useTranslation()
  const summary = summarizeDetails(log.details, t)
  if (sentence) return (
    <RowCard
      title={sentence}
      fields={[
        [t('auditLogs.time'), log.timestamp ? new Date(log.timestamp).toLocaleString(formatLocale, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : t('common.unknown')],
        [t('quota.user'), userLabel(log, t)],
        [t('auditLogs.record'), <RawRecord log={log} expanded={expanded} onToggle={onToggle} />],
        ['IP', log.ip_address || t('common.unknown')],
      ]}
    />
  )
  return (
    <RowCard
      title={<><span className={ACTION_COLORS[log.action] || 'text-[var(--brand-text-secondary)]'}>{log.action || t('common.unknown')}</span>{' '}{log.entity_type || t('common.unknown')} {log.entity_id ?? t('common.unknown')}</>}
      fields={[
        [t('auditLogs.time'), log.timestamp ? parseServerDate(log.timestamp).toLocaleString(formatLocale, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : t('common.unknown')],
        [t('quota.user'), userLabel(log, t)],
        [t('planner.details'), log.details !== null && log.details !== undefined ? (
          <button type="button" onClick={onToggle} className="min-h-11 text-left hover:text-[var(--brand-text-primary)] transition-colors">
            {expanded
              ? <pre className="text-xs whitespace-pre-wrap font-mono">{JSON.stringify(log.details, null, 2)}</pre>
              : <span className="block break-words">{summary}</span>}
          </button>
        ) : t('common.unknown')],
        ['IP', log.ip_address || t('common.unknown')],
      ]}
    />
  )
}

export default function AuditLogs() {
  const { t, formatLocale } = useTranslation()
  const entityLabels = { job: t('common.job'), printer: t('common.printer'), spool: t('stock.spool'), model: t('auditLogs.model'), order: t('labels.order'), user: t('quota.user'), settings: t('nav.settings') }
  const actionLabels = { create: t('common.create'), update: t('failureReason.update'), delete: t('common.delete'), login: t('auditLogs.login'), schedule: t('jobs.schedule'), sync: t('auditLogs.sync') }
  const queryClient = useQueryClient()
  const compact = useMediaQuery('(max-width: 639px)')
  const [entityType, setEntityType] = useState('')
  const [action, setAction] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [limit, setLimit] = useState(50)
  const [offset, setOffset] = useState(0)
  const [expandedId, setExpandedId] = useState(null)
  const [searchText, setSearchText] = useState('')
  const [debouncedSearch, setDebouncedSearch] = useState('')
  // Audit export is an Enterprise entitlement (backend: GET /api/export/audit-logs -> 403 below Enterprise).
  const canExport = useLicense().hasFeature('audit_export')
  const [exporting, setExporting] = useState(false)
  const [exportTruncated, setExportTruncated] = useState(false)
  const exportPending = useRef(false)
  const mounted = useRef(true)
  const { data: principal } = useQuery<User | null>({ queryKey: ['auth', 'me'], queryFn: auth.me, enabled: false })
  const ready = Number.isInteger(principal?.id) && (principal?.id ?? 0) > 0 && principal?.role === 'admin' && principal?.group_id == null
  const audience = `${principal?.id ?? ''}:${principal?.role ?? ''}:${principal?.group_id ?? ''}`
  const currentAudience = useRef(audience)
  currentAudience.current = audience
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedSearch(searchText), 250)
    return () => window.clearTimeout(timer)
  }, [searchText])

  const { data, isLoading, isError, isFetching, refetch } = useQuery({
    queryKey: ['audit-logs', audience, entityType, action, dateFrom, dateTo, debouncedSearch, limit, offset],
    enabled: ready,
    queryFn: () => auditLogs.list({
      limit, offset,
      entity_type: entityType || undefined,
      action: action || undefined,
      date_from: dateFrom || undefined,
      date_to: dateTo || undefined,
      q: debouncedSearch || undefined,
    }),
  })

  const logs = ready ? data?.logs || [] : []
  // Names for "sent job 1 to Test X1C"; without them the sentence says "printer 3".
  const { data: printerList } = useQuery({ queryKey: ['audit-logs', 'printer-names', audience], enabled: ready, retry: false, staleTime: 300_000, queryFn: () => printers.list() })
  const printerName = (id: number) => (Array.isArray(printerList) ? printerList.find(p => p.id === id)?.name : undefined)
  const sentenceOf = (log: any) => auditSentence(log.action, log.details, actorOf(log, t), { entityId: log.entity_id, printerName, t })
  const total = data?.total || 0

  const page = Math.floor(offset / limit) + 1
  const totalPages = Math.ceil(total / limit)

  const resetPagination = () => setOffset(0)

  const exportCsv = async () => {
    if (!ready || exportPending.current) return
    exportPending.current = true
    setExporting(true)
    setExportTruncated(false)
    const expectedAudience = audience
    try {
      let truncated = false
      const csv = await auditLogs.exportCsv({ entity_type: entityType || undefined, action: action || undefined,
        date_from: dateFrom || undefined, date_to: dateTo || undefined, q: searchText || undefined },
        response => { truncated = response.headers.get('X-ODIN-Export-Truncated') === 'true' })
      const latest = queryClient.getQueryData<User | null>(['auth', 'me'])
      const latestAudience = `${latest?.id ?? ''}:${latest?.role ?? ''}:${latest?.group_id ?? ''}`
      if (!mounted.current || currentAudience.current !== expectedAudience || latestAudience !== expectedAudience) return
      if (typeof csv !== 'string' || !csv) throw new Error('Export did not return CSV')
      setExportTruncated(truncated)
      const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }))
      try {
        const link = document.createElement('a')
        link.href = url
        link.download = `audit-logs-${new Date().toISOString().split('T')[0]}.csv`
        link.click()
      } finally { URL.revokeObjectURL(url) }
    } catch {
      if (mounted.current && currentAudience.current === expectedAudience) toast.error(t('auditLogs.audit_export_failed_please_try_again'))
    } finally {
      exportPending.current = false
      if (mounted.current) setExporting(false)
    }
  }

  return (
    <div className="p-4 md:p-6 max-w-7xl mx-auto">
      {/* Header */}
      <PageHeader icon={FileText} title={t('auditLogs.audit_log')}>
        <span className="text-sm text-[var(--brand-text-muted)]">{t('auditLogs.number_entries', { number: total.toLocaleString(formatLocale), count: total })}</span>
      </PageHeader>

      {/* Filters */}
      <div className="flex flex-wrap gap-3 mb-4">
        <SearchInput
          value={searchText}
          onChange={e => { setSearchText(e.target.value); resetPagination() }}
          maxLength={200}
          placeholder={t('auditLogs.search_logs')}
          className="w-48"
        />
        <Select aria-label={t('auditLogs.entity_type')} value={entityType} onChange={e => { setEntityType(e.target.value); resetPagination() }} className="w-auto">
          <option value="">{t('printers.all_types')}</option>
          {ENTITY_TYPES.map(type => <option key={type} value={type}>{Object.prototype.hasOwnProperty.call(entityLabels, type) ? entityLabels[type] : type}</option>)}
        </Select>
        <Select aria-label={t('permissions.action')} value={action} onChange={e => { setAction(e.target.value); resetPagination() }} className="w-auto">
          <option value="">{t('auditLogs.all_actions')}</option>
          {ACTIONS.map(a => <option key={a} value={a}>{Object.prototype.hasOwnProperty.call(actionLabels, a) ? actionLabels[a] : a}</option>)}
        </Select>
        <input aria-label={t('auditLogs.from_date')} type="date" value={dateFrom} onChange={e => { setDateFrom(e.target.value); resetPagination() }} className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('auditLogs.from')} />
        <input aria-label={t('auditLogs.to_date')} type="date" value={dateTo} onChange={e => { setDateTo(e.target.value); resetPagination() }} className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('auditLogs.to')} />
        <Select aria-label={t('auditLogs.entries_per_page')} value={limit} onChange={e => { setLimit(Number(e.target.value)); resetPagination() }} className="w-auto">
          {PAGE_SIZES.map(s => <option key={s} value={s}>{t('auditLogs.size_page', { size: s })}</option>)}
        </Select>
        {canExport && (
          <Button variant="secondary" size="md" icon={Download} onClick={exportCsv} disabled={!ready || exporting} className="ml-auto">
            {exporting ? t('auditLogs.exporting') : t('auditLogs.export_csv')}
          </Button>
        )}
      </div>

      {canExport && <p className="mb-3 text-xs text-[var(--brand-text-muted)]">{t('auditLogs.csv_export_includes_up_to_5_000')}</p>}

      {exportTruncated && <p role="status" className="mb-3 text-sm">{t('auditLogs.this_export_was_truncated_at_5_000')}</p>}

      {/* Table */}
      {compact ? (
        <div>
          {principal && !ready ? (
            <p role="alert" className="py-6 text-sm">{t('auditLogs.audit_history_requires_platform_administrator_access')}</p>
          ) : isError ? (
            <p role="alert" className="py-6 text-sm">{t('auditLogs.audit_logs_unavailable')} <button type="button" className="min-h-11 underline" onClick={() => { void refetch() }} disabled={isFetching}>{t('common.retry')}</button></p>
          ) : isLoading ? (
            <p className="text-center py-8 text-sm text-[var(--brand-text-muted)]">{t('common.loading')}</p>
          ) : logs.length === 0 ? (
            <EmptyState icon={FileText} title={searchText ? t('auditLogs.no_matching_entries') : t('auditLogs.no_audit_log_entries')} />
          ) : (
            <RowCardList label={t('auditLogs.audit_logs')}>
              {logs.map(log => (
                <AuditCard key={log.id} log={log} sentence={sentenceOf(log)} expanded={expandedId === log.id} onToggle={() => setExpandedId(expandedId === log.id ? null : log.id)} />
              ))}
            </RowCardList>
          )}
        </div>
      ) : (
      <div tabIndex={0} role="region" aria-label={t('auditLogs.audit_logs')} className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md overflow-hidden overflow-x-auto">
        <Table className="w-full text-sm min-w-[700px]">
          <thead>
            <tr className="border-b border-[var(--brand-card-border)] text-[var(--brand-text-muted)] text-xs uppercase">
              <th scope="col" className="text-left px-4 py-3 font-medium">{t('auditLogs.timestamp')}</th>
              <th scope="col" className="text-left px-4 py-3 font-medium">{t('quota.user')}</th>
              <th scope="col" colSpan={4} className="text-left px-4 py-3 font-medium">{t('auditLogs.what_happened')}</th>
              <th scope="col" className="text-left px-4 py-3 font-medium">IP</th>
            </tr>
          </thead>
          <tbody>
            {principal && !ready ? (
              <tr><td colSpan={7} role="alert">{t('auditLogs.audit_history_requires_platform_administrator_access')}</td></tr>
            ) : isError ? (
              <tr><td colSpan={7} role="alert">{t('auditLogs.audit_logs_unavailable')} <button type="button" onClick={() => { void refetch() }} disabled={isFetching}>{t('common.retry')}</button></td></tr>
            ) : isLoading ? (
              <tr><td colSpan={7} className="text-center py-8 text-[var(--brand-text-muted)]">{t('common.loading')}</td></tr>
            ) : logs.length === 0 ? (
              <tr><td colSpan={7}><EmptyState icon={FileText} title={searchText ? t('auditLogs.no_matching_entries') : t('auditLogs.no_audit_log_entries')} /></td></tr>
            ) : logs.map(log => {
              const summary = summarizeDetails(log.details, t)
              const sentence = sentenceOf(log)
              return (
              <tr key={log.id} className="border-b border-[var(--brand-card-border)]/50 hover:bg-[var(--brand-input-bg)]/30 transition-colors">
                <td className="px-4 py-2.5 text-[var(--brand-text-secondary)] whitespace-nowrap font-mono text-xs">
                  {log.timestamp ? parseServerDate(log.timestamp).toLocaleString(formatLocale, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : t('common.unknown')}
                </td>
                <td className="px-4 py-2.5 text-[var(--brand-text-secondary)] whitespace-nowrap">
                  {userLabel(log, t)}
                </td>
                {sentence ? (
                <td colSpan={4} className="px-4 py-2.5 text-[var(--brand-text-primary)]">
                  <span className="mr-2">{sentence}</span>
                  <RawRecord log={log} expanded={expandedId === log.id} onToggle={() => setExpandedId(expandedId === log.id ? null : log.id)} />
                </td>
                ) : (<>
                <td className={`px-4 py-2.5 font-medium ${ACTION_COLORS[log.action] || 'text-[var(--brand-text-secondary)]'}`}>
                  {log.action || t('common.unknown')}
                </td>
                <td className="px-4 py-2.5 text-[var(--brand-text-secondary)]">{log.entity_type || t('common.unknown')}</td>
                <td className="px-4 py-2.5 text-[var(--brand-text-muted)] font-mono text-xs">{log.entity_id ?? t('common.unknown')}</td>
                <td className="px-4 py-2.5 text-[var(--brand-text-secondary)] max-w-xs">
                  {log.details !== null && log.details !== undefined ? (
                    <button
                      onClick={() => setExpandedId(expandedId === log.id ? null : log.id)}
                      className="text-left hover:text-[var(--brand-text-primary)] transition-colors"
                    >
                      {expandedId === log.id ? (
                        <pre className="text-xs whitespace-pre-wrap font-mono">{JSON.stringify(log.details, null, 2)}</pre>
                      ) : (
                        <span className="truncate block max-w-xs">{summary}</span>
                      )}
                    </button>
                  ) : t('common.unknown')}
                </td>
                </>)}
                <td className="px-4 py-2.5 text-[var(--brand-text-muted)] whitespace-nowrap font-mono text-xs">{log.ip_address || t('common.unknown')}</td>
              </tr>
              )
            })}
          </tbody>
        </Table>
      </div>
      )}

      {!isLoading && !isError && logs.some(log => !actorOf(log, t) && !writerLabel(log, t)) && (
        <p className="mt-3 text-xs text-[var(--brand-text-muted)]">{t('auditLogs.no_user_recorded_note')}</p>
      )}

      {/* Pagination */}
      {totalPages > 1 && (
        <div className="flex items-center justify-between mt-4">
          <Button
            variant="secondary"
            size="md"
            icon={ChevronLeft}
            onClick={() => setOffset(Math.max(0, offset - limit))}
            disabled={offset === 0}
          >
            {t('common.previous')}
          </Button>
          <span className="text-sm text-[var(--brand-text-muted)]">
            {t('library.page_page_of_totalpages', { page, totalPages })}
          </span>
          <Button
            variant="secondary"
            size="md"
            icon={ChevronRight}
            iconPosition="right"
            onClick={() => setOffset(offset + limit)}
            disabled={offset + limit >= total}
          >
            {t('common.next')}
          </Button>
        </div>
      )}
    </div>
  )
}
