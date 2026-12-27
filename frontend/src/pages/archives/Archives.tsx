import { requestMessage } from '../../i18n/requestError'
import { badgeText } from '../../i18n/accountingCause'
import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import { jobStatusLabel } from '../../components/jobs/jobUtils'
import { useMoney } from '../../contexts/DisplayCurrency'
import ArchiveMaterial, { ArchiveFilament } from '../../components/archives/ArchiveMaterial'
import FilamentAccounting from './FilamentSettlement'
import CheckTarget from '../../components/ui/CheckTarget'
import PageState from '../../components/ui/PageState'
import Table from '../../components/ui/Table'
import { supportsFilamentMapping } from '../../utils/printerMapping'
import { displayName } from '../../utils/displayName'
import AmsMappingEditor, { useAmsMapping } from '../../components/shared/AmsMappingEditor'
import type { ReactNode } from 'react'
import type { Archive as ArchiveDto } from '../../types'
import { useState, useCallback, useEffect, useRef, lazy, Suspense } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { archives, printers as printersApi } from '../../api'
import OutcomeCorrection from '../../components/jobs/OutcomeCorrection'
import PrintFailureControl from '../../components/jobs/PrintFailureControl'
import { RowCard, RowCardList } from '../../components/ui/RowCard'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { canDo } from '../../permissions'
const ModelViewer = lazy(() => import('../../components/models/ModelViewer'))
import { Archive, X, Trash2, Clock, ChevronLeft, ChevronRight, GitCompare, Tag, RotateCcw, Box } from 'lucide-react'
import toast from 'react-hot-toast'
import { durationLabel, formatDurationSecs, formatDate, parseServerDay } from '../../utils/shared'
import { zoneOffsetMinutes } from '../../utils/farmTime'
import { PageHeader, SearchInput, Input, StatusBadge as SharedStatusBadge, Button, EmptyState, Modal } from '../../components/ui'

function archiveDay(value: string | null) {
  return value?.length === 10 && parseServerDay(value) ? value : ''
}

function formatDuration(seconds: number | null | undefined, t: Translate) {
  return seconds && t.locale !== 'en' ? durationLabel(Math.floor(seconds / 60), t) : formatDurationSecs(seconds)
}

const STATUS_BADGES = {
  completed: 'bg-green-600/20 text-green-400',
  failed: 'bg-red-600/20 text-red-400',
  cancelled: 'bg-yellow-600/20 text-yellow-400',
}

function TagChips({ tags, onTagClick }: { tags: string[]; onTagClick?: (tag: string) => void }) {
  if (!tags || tags.length === 0) return null
  return (
    <div className="flex flex-wrap gap-1">
      {tags.map(tag => (
        <button
          key={tag}
          onClick={e => { e.stopPropagation(); onTagClick?.(tag) }}
          className="px-1.5 py-0.5 bg-[var(--brand-primary)]/20 text-[var(--brand-primary)] rounded text-xs hover:bg-[var(--brand-primary)]/30 transition-colors"
        >
          {tag}
        </button>
      ))}
    </div>
  )
}

function TagEditor({ tags, onChange }) {
  const { t } = useTranslation()
  const [input, setInput] = useState('')

  const addTag = () => {
    const tag = input.trim()
    if (tag && !tags.includes(tag)) {
      onChange([...tags, tag])
    }
    setInput('')
  }

  return (
    <div>
      <label className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('library.tags')}</label>
      <div className="flex flex-wrap gap-1 mb-2">
        {tags.map(tag => (
          <span key={tag} className="flex items-center gap-1 px-2 py-0.5 bg-[var(--brand-primary)]/20 text-[var(--brand-primary)] rounded text-xs">
            {tag}
            <button aria-label={t('archive.remove_tag_tag', { tag })} onClick={() => onChange(tags.filter(x => x !== tag))} className="hover:text-red-400">
              <X size={10} />
            </button>
          </span>
        ))}
      </div>
      <div className="flex gap-1">
        <input
          type="text"
          value={input}
          onChange={e => setInput(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); addTag() } }}
          placeholder={t('archive.add_tag')}
          className="flex-1 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded px-2 py-1 text-xs"
        />
        <button onClick={addTag} className="px-2 py-1 bg-[var(--brand-primary)] hover:opacity-90 rounded text-xs">{t('common.add')}</button>
      </div>
    </div>
  )
}

function FarmTimeLabel({ zone }: { zone?: string }) {
  const { t } = useTranslation()
  return zone ? <p className="py-2 text-xs break-all text-[var(--brand-text-muted)]">{t('planner.farm_time', { zone })}</p> : null
}

function CompareModal({ a, b, onClose, timeZone }) {
  const { t, formatLocale } = useTranslation()
  const money = useMoney()
  const { data, isLoading } = useQuery({
    queryKey: ['archive-compare', a.id, b.id],
    queryFn: () => archives.compare(a.id, b.id),
  })

  const field = <K extends keyof ArchiveDto>(key: K, label: string, format: (value: ArchiveDto[K]) => ReactNode) => ({
    key, label, format: (archive: ArchiveDto) => format(archive[key]),
  })
  const fields = [
    field('printer_display', t('common.printer'), v => v ?? '--'),
    field('status', t('common.status'), v => v == null ? '--' : jobStatusLabel(v, t)),
    field('actual_duration_seconds', t('jobs.duration'), v => formatDuration(v, t)),
    { key: 'filament_used_grams', label: t('archive.filament_g'), format: (archive: ArchiveDto) => <ArchiveFilament archive={archive} /> },
    field('cost_estimate', t('models.cost'), v => v != null ? money(v) : '--'),
    field('started_at', t('archive.started'), v => formatDate(v, formatLocale, timeZone)),
    field('completed_at', t('jobs.completed'), v => formatDate(v, formatLocale, timeZone)),
  ]

  return (
    <Modal isOpen={true} onClose={onClose} title={t('archive.compare_archives')} size="xl" mobileSheet={false}>
      <FarmTimeLabel zone={timeZone} />
      {isLoading ? (
        <PageState kind="loading" className="text-center py-8 text-[var(--brand-text-muted)]">{t('common.loading')}</PageState>
      ) : data ? (
        <div className="overflow-x-auto">
          <Table className="w-full text-sm">
            <thead>
              <tr className="text-[var(--brand-text-muted)] text-xs border-b border-[var(--brand-card-border)]">
                <th scope="col" className="py-2 px-3 text-left">{t('archive.field')}</th>
                <th scope="col" className="py-2 px-3 text-left truncate max-w-[200px]">{displayName(data.a, t('common.unnamed_print'))}</th>
                <th scope="col" className="py-2 px-3 text-left truncate max-w-[200px]">{displayName(data.b, t('common.unnamed_print'))}</th>
              </tr>
            </thead>
            <tbody>
              {fields.map(f => {
                const isDiff = data.diff && f.key in data.diff
                return (
                  <tr key={f.key} className={`border-t border-[var(--brand-card-border)] ${isDiff ? 'bg-amber-900/20' : ''}`}>
                    <td className="py-2 px-3 text-[var(--brand-text-muted)]">{f.label}</td>
                    <td className="py-2 px-3">{f.format(data.a)}</td>
                    <td className="py-2 px-3">{f.format(data.b)}</td>
                  </tr>
                )
              })}
            </tbody>
          </Table>
        </div>
      ) : null}
    </Modal>
  )
}

function ArchiveDetail({ archive, onClose, onDelete, onNotesUpdate, onTagsUpdate, printerList, timeZone }) {
  const { t, formatLocale } = useTranslation()
  const [notes, setNotes] = useState(archive.notes || '')
  const [saving, setSaving] = useState(false)
  const [archiveTags, setArchiveTags] = useState(archive.tags || [])
  const [showReprint, setShowReprint] = useState(false)
  const [reprintPrinterId, setReprintPrinterId] = useState('')
  const [reprintPlate, setReprintPlate] = useState(0)
  const [reprinting, setReprinting] = useState(false)
  const [show3DViewer, setShow3DViewer] = useState(false)

  const reviewingPrint = Boolean(archive.outcome_answer || archive.status === 'completed')
  const plateCount = archive.plate_count || 1
  const targetPrinter = (printerList || []).find(p => String(p.id) === String(reprintPrinterId))
  const { data: amsPreview, isLoading: amsLoading, isError: amsError } = useQuery({
    queryKey: ['archive-ams-preview', archive.id, reprintPrinterId, reprintPlate],
    queryFn: () => archives.amsPreview(archive.id, parseInt(reprintPrinterId), reprintPlate),
    enabled: showReprint && !!reprintPrinterId,
  })
  const mapping = useAmsMapping(amsPreview, `${archive.id}:${reprintPrinterId}:${reprintPlate}`)
  const canApplyMapping = supportsFilamentMapping(targetPrinter)

  const handleReprint = async () => {
    if (!reprintPrinterId) return toast.error(t('archive.select_a_printer'))
    setReprinting(true)
    try {
      const result = await archives.reprint(archive.id, {
        printer_id: parseInt(reprintPrinterId),
        plate_index: reprintPlate,
        ...(canApplyMapping && mapping.value
          ? { ams_mapping: mapping.value }
          : {}),
      })
      toast.success(result.message || t('archive.reprint_job_created'))
      setShowReprint(false)
    } catch (e) {
      toast.error(requestMessage(e, t) || t('archive.reprint_failed'))
    }
    setReprinting(false)
  }

  const saveNotes = async () => {
    setSaving(true)
    try {
      await onNotesUpdate(archive.id, notes)
      toast.success(t('archive.notes_saved'))
    } catch { toast.error(t('archive.failed_to_save')) }
    setSaving(false)
  }

  const saveTags = async (newTags) => {
    setArchiveTags(newTags)
    try {
      await onTagsUpdate(archive.id, newTags)
      toast.success(t('archive.tags_saved'))
    } catch { toast.error(t('archive.failed_to_save_tags')) }
  }

  return (
    <>
      <Modal isOpen={true} onClose={onClose} title={displayName(archive, t('common.unnamed_print'))} size="lg">
        {/* Thumbnail */}
        {archive.thumbnail_b64 && (
          <div className="mb-4 rounded-md overflow-hidden bg-black flex items-center justify-center" style={{ maxHeight: '200px' }}>
            <img src={`data:image/png;base64,${archive.thumbnail_b64}`} alt={t('archive.thumbnail')} className="max-h-[200px] object-contain" />
          </div>
        )}

        {/* 3D Viewer button */}
        {archive.print_file_id && (
          <button
            onClick={() => setShow3DViewer(true)}
            className="w-full mb-4 py-2 rounded-md text-sm text-amber-400 bg-amber-600/10 hover:bg-amber-600/20 transition-colors flex items-center justify-center gap-2"
          >
            <Box size={14} /> {t('models.view_3d')}
          </button>
        )}

        {/* Details grid */}
        <FarmTimeLabel zone={timeZone} />
        <div className="grid grid-cols-2 gap-3 text-sm mb-4">
          <div>
            <span className="text-[var(--brand-text-muted)] text-xs">{t('common.printer')}</span>
            <p>{archive.printer_display}</p>
          </div>
          <div>
            <span className="text-[var(--brand-text-muted)] text-xs">{t('common.status')}</span>
            <p><span className={`px-2 py-0.5 rounded text-xs ${STATUS_BADGES[archive.status] || 'bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)]'}`}>{jobStatusLabel(archive.status, t)}</span></p>
          </div>
          <div>
            <span className="text-[var(--brand-text-muted)] text-xs">{t('archive.started')}</span>
            <p className="text-xs">{formatDate(archive.started_at, formatLocale, timeZone)}</p>
          </div>
          <div>
            <span className="text-[var(--brand-text-muted)] text-xs">{t('jobs.completed')}</span>
            <p className="text-xs">{formatDate(archive.completed_at, formatLocale, timeZone)}</p>
          </div>
          <div>
            <span className="text-[var(--brand-text-muted)] text-xs">{t('jobs.duration')}</span>
            <p>{formatDuration(archive.actual_duration_seconds, t)}</p>
          </div>
          <div>
            <span className="text-[var(--brand-text-muted)] text-xs">{t('slot.filament')}</span>
            <p><ArchiveFilament archive={archive} /></p>
          </div>
        </div>

        {!archive.failure_correction && !reviewingPrint && <OutcomeCorrection key={archive.id} jobId={archive.job_id} printId={archive.print_job_id} status={archive.status} onCorrected={onClose} />}
        <PrintFailureControl outcomeAnswer={archive.outcome_answer} outcomeAllowed={archive.outcome_answer_allowed} canCorrect={archive.failure_correction_allowed} inline key={reviewingPrint ? `outcome-${archive.id}` : `${archive.id}:${archive.status}`} printId={archive.print_job_id} status={archive.status} endedAt={archive.completed_at} correction={archive.failure_correction} onCorrected={onClose} />
        <p>{t('archive.material')} <ArchiveMaterial archive={archive} /></p>
        <FilamentAccounting archive={archive} />

        {/* Tags */}
        {canDo('printers.edit') ? (
          <div className="mb-4">
            <TagEditor tags={archiveTags} onChange={saveTags} />
          </div>
        ) : archiveTags.length > 0 ? (
          <div className="mb-4">
            <label className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('library.tags')}</label>
            <TagChips tags={archiveTags} />
          </div>
        ) : null}

        {/* Notes */}
        {canDo('printers.edit') && (
          <div className="mb-4">
            <label className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('common.notes')}</label>
            <textarea
              value={notes}
              onChange={e => setNotes(e.target.value)}
              rows={3}
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm resize-none"
              placeholder={t('archive.add_notes')}
            />
            <button
              onClick={saveNotes}
              disabled={saving}
              className="mt-1 px-3 py-1 bg-[var(--brand-primary)] hover:opacity-90 rounded text-xs disabled:opacity-50"
            >
              {saving ? t('jobForm.saving') : t('archive.save_notes')}
            </button>
          </div>
        )}

        {/* Reprint */}
        {canDo('printers.edit') && archive.file_path && (
          <div className="mb-4">
            {!showReprint ? (
              <button
                onClick={() => setShowReprint(true)}
                className="w-full py-2 rounded-md text-sm text-[var(--brand-primary)] bg-[var(--brand-primary)]/10 hover:bg-[var(--brand-primary)]/20 transition-colors flex items-center justify-center gap-2"
              >
                <RotateCcw size={14} /> {t('archive.reprint')}
              </button>
            ) : (
              <div className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md p-3 space-y-3">
                <label className="block text-xs text-[var(--brand-text-muted)]">{t('archive.target_printer')}</label>
                <select
                  value={reprintPrinterId}
                  onChange={e => setReprintPrinterId(e.target.value)}
                  className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded px-2 py-1.5 text-sm"
                >
                  <option value="">{t('spoolForm.pick_printer')}</option>
                  {(printerList || []).filter(p => p.is_active).map(p => (
                    <option key={p.id} value={p.id}>{p.nickname || p.name}</option>
                  ))}
                </select>
                {reprintPrinterId && canApplyMapping && (
                  <div data-testid="reprint-ams-preview">
                    <AmsMappingEditor preview={amsPreview} loading={amsLoading} error={amsError} {...mapping} />
                  </div>
                )}
                {plateCount > 1 && (
                  <>
                    <label className="block text-xs text-[var(--brand-text-muted)]">{t('library.plate')}</label>
                    <div className="flex flex-wrap gap-2">
                      {Array.from({ length: plateCount }, (_, i) => (
                        <button
                          key={i}
                          onClick={() => setReprintPlate(i)}
                          className={`px-3 py-1 rounded text-xs border transition-colors ${
                            reprintPlate === i
                              ? 'border-[var(--brand-primary)] bg-[var(--brand-primary)]/10 text-[var(--brand-primary)]'
                              : 'border-[var(--brand-card-border)] text-[var(--brand-text-muted)] hover:border-[var(--brand-text-muted)]'
                          }`}
                        >
                          {t('library.plate_number', { number: i + 1 })}
                        </button>
                      ))}
                    </div>
                  </>
                )}
                <div className="flex gap-2">
                  <button
                    onClick={() => setShowReprint(false)}
                    className="flex-1 py-1.5 rounded text-xs bg-[var(--brand-card-border)] hover:opacity-80 transition-colors"
                  >
                    {t('common.cancel')}
                  </button>
                  <button
                    onClick={handleReprint}
                    disabled={reprinting || !reprintPrinterId}
                    className="flex-1 py-1.5 rounded text-xs bg-[var(--brand-primary)] hover:opacity-90 transition-colors disabled:opacity-50"
                  >
                    {reprinting ? t('archive.creating') : t('archive.reprint')}
                  </button>
                </div>
              </div>
            )}
          </div>
        )}

        {/* Delete */}
        {canDo('printers.delete') && (
          <button
            onClick={() => { onDelete(archive.id); onClose() }}
            className="w-full py-2 rounded-md text-sm text-red-400 bg-red-600/10 hover:bg-red-600/20 transition-colors"
          >
            {t('archive.delete_archive')}
          </button>
        )}
      </Modal>

      {/* 3D Model Viewer overlay */}
      {show3DViewer && archive.print_file_id && (
        <Suspense fallback={<PageState kind="loading" className="flex items-center justify-center p-8 text-[var(--brand-text-muted)]">{t('library.loading_3d_viewer')}</PageState>}>
          <ModelViewer
            fileId={archive.print_file_id}
            modelName={displayName(archive, t('common.unnamed_print'))}
            onClose={() => setShow3DViewer(false)}
          />
        </Suspense>
      )}
    </>
  )
}

export default function ArchivesPage() {
  const { t, formatLocale } = useTranslation()
  const queryClient = useQueryClient()
  const compact = useMediaQuery('(max-width: 639px)')
  const [searchParams, setSearchParams] = useSearchParams()

  const [page, _setPage] = useState(() => {
    const p = parseInt(searchParams.get('page'))
    return p > 0 ? p : 1
  })
  const [search, _setSearch] = useState(() => searchParams.get('q') || '')
  const [searchInput, setSearchInput] = useState(() => searchParams.get('q') || '')
  const [filterPrinter, _setFilterPrinter] = useState(() => searchParams.get('printer') || '')
  const [filterStatus, _setFilterStatus] = useState(() => searchParams.get('status') || '')
  const [filterAccounting, setFilterAccounting] = useState(() => ['unresolved', 'reconciliation_required'].includes(searchParams.get('accounting') || '') ? searchParams.get('accounting')! : '')
  const [filterTag, _setFilterTag] = useState(() => searchParams.get('tag') || '')
  const startDate = archiveDay(searchParams.get('start_date'))
  const endDate = archiveDay(searchParams.get('end_date'))
  const invalidRange = !!endDate && endDate < startDate
  const filtered = search || filterPrinter || filterStatus || filterAccounting || filterTag || startDate || endDate
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [compareIds, setCompareIds] = useState(new Set<number>())
  const [showCompare, setShowCompare] = useState(false)

  // Several filter setters run in one handler (e.g. tag click = tag + page 1).
  // react-router's functional setSearchParams hands each call the params of
  // the last render, so the second write would drop the first: accumulate in
  // a ref and write the composed result.
  const paramsRef = useRef(searchParams)
  useEffect(() => { paramsRef.current = searchParams }, [searchParams])
  const updateSearchParams = useCallback((updates: Record<string, string>) => {
    const next = new URLSearchParams(paramsRef.current)
    Object.entries(updates).forEach(([key, value]) => {
      if (value && value !== '' && !(key === 'page' && String(value) === '1')) {
        next.set(key, String(value))
      } else {
        next.delete(key)
      }
    })
    paramsRef.current = next
    setSearchParams(next, { replace: true })
  }, [setSearchParams])

  const pageRef = useRef(page)
  useEffect(() => { pageRef.current = page }, [page])
  const setPage = useCallback((valueOrFn) => {
    const newVal = typeof valueOrFn === 'function' ? valueOrFn(pageRef.current) : valueOrFn
    pageRef.current = newVal
    _setPage(newVal)
    updateSearchParams({ page: newVal })
  }, [updateSearchParams])

  const setSearch = useCallback((value) => {
    _setSearch(value)
    updateSearchParams({ q: value })
  }, [updateSearchParams])

  const setFilterPrinter = useCallback((value) => {
    _setFilterPrinter(value)
    updateSearchParams({ printer: value })
  }, [updateSearchParams])

  const setFilterStatus = useCallback((value) => {
    _setFilterStatus(value)
    updateSearchParams({ status: value })
  }, [updateSearchParams])

  const setFilterTag = useCallback((value) => {
    _setFilterTag(value)
    updateSearchParams({ tag: value })
  }, [updateSearchParams])

  const { data: printerList } = useQuery({
    queryKey: ['printers-list'],
    queryFn: () => printersApi.list(),
  })

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['archives', page, search, filterPrinter, filterStatus, filterTag, filterAccounting,
      ...(startDate || endDate ? [startDate, endDate] : [])],
    ...(invalidRange && { enabled: false }),
    queryFn: () => archives.list({
      page,
      per_page: 50,
      search: search || undefined,
      printer_id: filterPrinter || undefined,
      status: filterStatus || undefined,
      tag: filterTag || undefined,
      accounting: filterAccounting || undefined,
      start_date: startDate || undefined,
      end_date: endDate || undefined,
    }),
  })

  const deleteMutation = useMutation({
    mutationFn: (id: Parameters<typeof archives.delete>[0]) => archives.delete(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['archives'] })
      toast.success(t('archive.archive_deleted'))
    },
    onError: (err: any) => toast.error(t('archive.delete_archive_failed_error', { error: requestMessage(err, t) || t('common.unknown_error') })),
  })

  const toggleCompare = (id) => {
    setCompareIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else if (next.size < 2) next.add(id)
      return next
    })
  }

  // Keep the label while a new filter loads or an invalid range pauses requests.
  const [lastZone, setLastZone] = useState<string>()
  const zone = data ? data.farm_timezone : lastZone
  useEffect(() => { if (data) setLastZone(data.farm_timezone) }, [data])
  const timeZone = zone && zoneOffsetMinutes(zone) !== null ? zone : undefined
  const items = data?.items || []
  const selected = items.find(item => item.id === selectedId)
  const total = data?.total || 0
  const totalPages = Math.ceil(total / 50) || 1
  const compareArr = [...compareIds]

  return (
    <div className="p-4 md:p-6">
      {/* Header */}
      <PageHeader icon={Archive} title={t('archive.print_archive')} subtitle={t('archive.count_archived_prints', { count: total })} />
      <p className="text-sm text-[var(--brand-text-muted)] mb-4" data-testid="page-purpose">{t('archive.one_record_for_each_finished_print')}</p>

      {filterAccounting === 'unresolved' && <p className="mb-4 rounded-md border border-amber-500/40 p-3 text-sm">
        <Link className="font-medium underline" to="/archives/settle">{t('archive.settle_filament')}</Link> · {t('settle_queue.guide')}
      </p>}

      {/* Filters */}
      <div className="flex flex-wrap items-end gap-2 mb-4">
        <SearchInput
          value={searchInput}
          onChange={e => setSearchInput(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') { setSearch(searchInput); setPage(1) } }}
          placeholder={t('archive.search_prints')}
          className="flex-1 min-w-[200px] max-w-xs"
        />
        <select aria-label={t('archive.filter_by_printer')}
          value={filterPrinter}
          onChange={e => { setFilterPrinter(e.target.value); setPage(1) }}
          className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-2 text-sm"
        >
          <option value="">{t('archive.all_printers')}</option>
          {(printerList || []).map(p => (
            <option key={p.id} value={p.id}>{p.nickname || p.name}</option>
          ))}
        </select>
        <select aria-label={t('order.filter_by_status')}
          value={filterStatus}
          onChange={e => { setFilterStatus(e.target.value); setPage(1) }}
          className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-2 text-sm"
        >
          <option value="">{t('order.all_statuses')}</option>
          <option value="completed">{t('jobs.completed')}</option>
          <option value="failed">{t('jobs.failed')}</option>
          <option value="cancelled">{t('jobs.cancelled')}</option>
        </select>
        <select aria-label={t('archive.filter_by_filament_accounting')} value={filterAccounting}
          onChange={e => { setFilterAccounting(e.target.value); updateSearchParams({ accounting: e.target.value }); setPage(1) }}
          className="max-w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-2 text-sm">
          <option value="">{t('archive.all_filament_records')}</option><option value="unresolved">{t('archive.needs_filament_settled_last_30_days')}</option>
          <option value="reconciliation_required">{t('archive.spool_balance_needs_review')}</option>
        </select>
        <Input type="date" label={t('auditLogs.from')} value={startDate} wrapperClassName="min-w-0 max-w-full"
          onChange={e => { updateSearchParams({ start_date: e.target.value }); setPage(1) }} />
        <Input type="date" label={t('auditLogs.to')} value={endDate} wrapperClassName="min-w-0 max-w-full"
          error={invalidRange ? t('archive.invalid_date_range') : undefined}
          onChange={e => { updateSearchParams({ end_date: e.target.value }); setPage(1) }} />
        <FarmTimeLabel zone={timeZone} />
        {filterTag && (
          <button
            onClick={() => { setFilterTag(''); setPage(1) }}
            className="flex items-center gap-1 px-2 py-2 bg-[var(--brand-primary)]/20 text-[var(--brand-primary)] rounded-md text-sm"
          >
            <Tag size={12} /> {filterTag} <X size={12} />
          </button>
        )}
        {compareArr.length === 2 && (
          <Button icon={GitCompare} onClick={() => setShowCompare(true)}>
            {t('archive.compare')}
          </Button>
        )}
      </div>

      {/* Table */}
      {invalidRange ? null : isLoading ? (
        <PageState kind="loading" className="text-center py-12 text-[var(--brand-text-muted)]">{t('common.loading')}</PageState>
      ) : isError ? (
        <PageState kind="error" role="alert" className="py-8 text-center">
          <p>{t('archive.archive_history_unavailable')}</p>
          <Button onClick={() => refetch()} className="mt-3">{t('common.retry')}</Button>
        </PageState>
      ) : items.length === 0 ? (
        <EmptyState
          icon={Archive}
          title={filtered ? t('archive.no_prints_match_these_filters') : t('archive.no_archived_prints_yet')}
          description={filtered ? t('archive.change_or_clear_the_filters_to') : t('archive.prints_are_automatically_archived_when_they')}
        />
      ) : (
        <>
          {compact ? (
            <RowCardList label={t('nav.archives')}>
              {items.map(item => (
                <RowCard
                  key={item.id}
                  title={displayName(item, t('common.unnamed_print'))}
                  onOpen={() => setSelectedId(item.id)}
                  leading={
                    <CheckTarget><input
                      type="checkbox"
                      aria-label={t('archive.select_value_for_comparison', { value: displayName(item, t('common.unnamed_print')) })}
                      checked={compareIds.has(item.id)}
                      onChange={() => toggleCompare(item.id)}
                      disabled={!compareIds.has(item.id) && compareIds.size >= 2}
                      className="h-6 w-6 mt-2 shrink-0 accent-[var(--brand-primary)]"
                    /></CheckTarget>
                  }
                  status={<SharedStatusBadge status={item.status} label={t.locale === 'en' ? undefined : jobStatusLabel(item.status, t)} size="sm" kind="job" />}
                  fields={[
                    [t('common.printer'), item.printer_display],
                    [t('spools.material'), <ArchiveMaterial archive={item} />],
                    [t('jobs.duration'), formatDuration(item.actual_duration_seconds, t)],
                    [t('slot.filament'), <ArchiveFilament archive={item} />],
                    [t('order.date'), formatDate(item.completed_at, formatLocale, timeZone)],
                  ]}
                >
                  <AccountingBadge item={item} />
                  {item.tags && item.tags.length > 0 && (
                    <TagChips tags={item.tags} onTagClick={t => { setFilterTag(t); setPage(1) }} />
                  )}
                </RowCard>
              ))}
            </RowCardList>
          ) : (
          <div tabIndex={0} role="region" aria-label={t('nav.archives')} className="overflow-x-auto rounded-md border border-[var(--brand-card-border)]">
            <Table className="w-full text-sm">
              <thead>
                <tr className="bg-[var(--brand-card-bg)] text-[var(--brand-text-muted)] text-xs">
                  <th scope="col" className="py-2 px-2 w-8">
                    <span className="sr-only">{t('archive.compare')}</span>
                  </th>
                  <th scope="col" className="py-2 px-3 text-left w-10"></th>
                  <th scope="col" className="py-2 px-3 text-left">{t('common.name')}</th>
                  <th scope="col" className="py-2 px-3 text-left hidden md:table-cell">{t('common.printer')}</th>
                  <th scope="col" className="py-2 px-3 text-left">{t('common.status')}</th>
                  <th scope="col" className="py-2 px-3 text-left hidden lg:table-cell">{t('jobs.duration')}</th>
                  <th scope="col" className="py-2 px-3 text-left">{t('spools.material')}</th>
                  <th scope="col" className="py-2 px-3 text-left hidden lg:table-cell">{t('slot.filament')}</th>
                  <th scope="col" className="py-2 px-3 text-left">{t('order.date')}</th>
                </tr>
              </thead>
              <tbody>
                {items.map(item => (
                  <tr
                    key={item.id}
                    onClick={() => setSelectedId(item.id)}
                    className="border-t border-[var(--brand-card-border)] hover:bg-[var(--brand-input-bg)]/50 cursor-pointer transition-colors"
                  >
                    <td className="py-2 px-2" onClick={e => e.stopPropagation()}>
                      <CheckTarget><input
                        type="checkbox"
                        aria-label={t('archive.select_value_for_comparison', { value: displayName(item, t('common.unnamed_print')) })}
                        checked={compareIds.has(item.id)}
                        onChange={() => toggleCompare(item.id)}
                        disabled={!compareIds.has(item.id) && compareIds.size >= 2}
                        className="accent-[var(--brand-primary)]"
                      /></CheckTarget>
                    </td>
                    <td className="py-2 px-3">
                      {item.thumbnail_b64 ? (
                        <img src={`data:image/png;base64,${item.thumbnail_b64}`} alt="" className="w-8 h-8 rounded object-cover" />
                      ) : (
                        <div className="w-8 h-8 rounded bg-[var(--brand-input-bg)] flex items-center justify-center">
                          <Archive size={12} className="text-[var(--brand-text-muted)]" />
                        </div>
                      )}
                    </td>
                    <td className="py-2 px-3">
                      <div className="font-medium truncate max-w-[200px]">{displayName(item, t('common.unnamed_print'))}</div>
                      <AccountingBadge item={item} />
                      {item.tags && item.tags.length > 0 && (
                        <TagChips tags={item.tags} onTagClick={t => { setFilterTag(t); setPage(1) }} />
                      )}
                    </td>
                    <td className="py-2 px-3 text-[var(--brand-text-muted)] hidden md:table-cell">{item.printer_display}</td>
                    <td className="py-2 px-3">
                      <SharedStatusBadge status={item.status} label={t.locale === 'en' ? undefined : jobStatusLabel(item.status, t)} size="sm" kind="job" />
                    </td>
                    <td className="py-2 px-3 text-[var(--brand-text-muted)] hidden lg:table-cell">
                      <span className="flex items-center gap-1"><Clock size={12} /> {formatDuration(item.actual_duration_seconds, t)}</span>
                    </td>
                    <td className="py-2 px-3"><ArchiveMaterial archive={item} /></td>
                    <td className="py-2 px-3 text-[var(--brand-text-muted)] hidden lg:table-cell">
                      <ArchiveFilament archive={item} />
                    </td>
                    <td className="py-2 px-3 text-[var(--brand-text-muted)] text-xs">{formatDate(item.completed_at, formatLocale, timeZone)}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </div>
          )}

          {/* Pagination */}
          {totalPages > 1 && (
            <div className="flex items-center justify-between mt-4">
              <span className="text-xs text-[var(--brand-text-muted)]">{t('archive.count_results', { count: total })}</span>
              <div className="flex items-center gap-2">
                <Button aria-label={t('archive.previous_page')}
                  variant="secondary"
                  size="icon"
                  icon={ChevronLeft}
                  onClick={() => setPage(p => Math.max(1, p - 1))}
                  disabled={page === 1}
                />
                <span className="text-sm text-[var(--brand-text-muted)]">{page} / {totalPages}</span>
                <Button aria-label={t('archive.next_page')}
                  variant="secondary"
                  size="icon"
                  icon={ChevronRight}
                  onClick={() => setPage(p => Math.min(totalPages, p + 1))}
                  disabled={page === totalPages}
                />
              </div>
            </div>
          )}
        </>
      )}

      {/* Detail modal */}
      {selected && (
        <ArchiveDetail
          archive={selected}
          timeZone={timeZone}
          onClose={() => setSelectedId(null)}
          onDelete={(id) => deleteMutation.mutate(id)}
          onNotesUpdate={(id, notes) => archives.update(id, { notes })}
          onTagsUpdate={(id, tags) => {
            archives.updateTags(id, tags)
            queryClient.invalidateQueries({ queryKey: ['archives'] })
          }}
          printerList={printerList}
        />
      )}

      {/* Compare modal */}
      {showCompare && compareArr.length === 2 && (
        <CompareModal
          timeZone={timeZone}
          a={items.find(i => i.id === compareArr[0]) || { id: compareArr[0] }}
          b={items.find(i => i.id === compareArr[1]) || { id: compareArr[1] }}
          onClose={() => setShowCompare(false)}
        />
      )}
    </div>
  )
}

function AccountingBadge({ item }: { item: ArchiveDto }) {
  const { t } = useTranslation()
  if (!item.accounting_badge) return null
  return <span className="text-xs text-amber-500">{badgeText(t, item.accounting_badge_text, item.accounting_badge)}</span>
}
