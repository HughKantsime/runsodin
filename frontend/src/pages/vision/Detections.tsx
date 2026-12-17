import { useTranslation } from '../../contexts/I18nContext'
import { detectionLabel, reviewStatus } from '../../components/vision/visionLabels'
import { requestMessage } from '../../i18n/requestError'
import CheckTarget from '../../components/ui/CheckTarget'
import PageState from '../../components/ui/PageState'
import { useState, useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation } from 'react-router-dom'
import { Eye, Check, X, AlertTriangle, Camera, Filter, ChevronDown, CheckCircle2 } from 'lucide-react'
import toast from 'react-hot-toast'
import { auth, vision, printers } from '../../api'
import { printerReport } from '../../api/vision'
import { canDo } from '../../permissions'
import type { User } from '../../types'
import TrainingDataset from '../../components/vision/TrainingDataset'
import BoundedVisionImage from '../../components/vision/BoundedVisionImage'
import PendingReview from '../../components/vision/PendingReview'
import { maintenanceAudience, imageBudget } from '../../components/vision/maintenanceMedia'
import { formatDate } from '../../utils/shared'
import { EmptyState } from '../../components/ui'
import { DialogSurface } from '../../components/ui'

const TYPE_META = {
  spaghetti: { color: 'text-red-400', bg: 'bg-red-500/20' },
  first_layer: { color: 'text-amber-400', bg: 'bg-amber-500/20' },
  detachment: { color: 'text-orange-400', bg: 'bg-orange-500/20' },
  build_plate_empty: { color: 'text-green-400', bg: 'bg-green-500/20' },
  // Reported by a Bambu printer (source "printer").
  nozzle_clump: { color: 'text-red-400', bg: 'bg-red-500/20' },
  air_print: { color: 'text-red-400', bg: 'bg-red-500/20' },
  shift_collapse: { color: 'text-orange-400', bg: 'bg-orange-500/20' },
  chute_pileup: { color: 'text-amber-400', bg: 'bg-amber-500/20' },
}

const STATUS_META = {
  pending: { color: 'text-yellow-400', bg: 'bg-yellow-500/15' },
  confirmed: { color: 'text-red-400', bg: 'bg-red-500/15' },
  dismissed: { color: 'text-[var(--brand-text-muted)]', bg: 'bg-[var(--brand-input-bg)]' },
  auto_paused: { color: 'text-purple-400', bg: 'bg-purple-500/15' },
  // Recorded without a picture (the printer has no camera in ODIN): never queued for review.
  informational: { color: 'text-sky-400', bg: 'bg-sky-500/15' },
}

const sourceOf = (det) => det.source ?? 'vigil'

function SourceMarker({ det }) {
  const { t } = useTranslation()
  const source = sourceOf(det)
  const printerTitle = printerReport(det)?.fromExtruder ? t('vis.reported_by_the_printer') : t('vis.reported_by_the_printer_s_own_camera')
  return <span data-source={source} title={source === 'printer' ? printerTitle : source === 'vigil' ? t('vis.detected_by_vigil_ai') : source}
    className="shrink-0 px-1.5 py-0.5 rounded-md text-xs font-medium border border-[var(--brand-card-border)] text-[var(--brand-text-secondary)]">
    {source === 'printer' ? t('common.printer') : source === 'vigil' ? 'Vigil' : source}
  </span>
}

function PrinterReport({ det }) {
  const report = printerReport(det)
  if (!report) return null
  return <p data-printer-report className="mt-1 text-xs text-[var(--brand-text-muted)] break-words">
    {report.text} {report.code && <span className="font-mono whitespace-nowrap">{report.code}</span>}
  </p>
}

function StatBar({ stats }: { stats: Awaited<ReturnType<typeof vision.getStats>> }) {
  const { t, formatLocale } = useTranslation()
  if (!stats) return null
  const total = Object.values(stats.by_type || {}).reduce((a, b) => a + b, 0)
  return (
    <div className={`flex items-center gap-4 mb-4 p-3 bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] text-sm${t.locale === 'en' ? '' : ' flex-wrap'}`}>
      <div>
        <span className="text-[var(--brand-text-muted)]">{t('vis.last', { count: stats.days })}</span>{' '}
        <span className="font-medium">{t('vis.count', { count: total })}</span>
      </div>
      {Object.entries(stats.by_type || {}).map(([type, count]) => (
        <div key={type} className="flex items-center gap-1.5">
          <span className={TYPE_META[type]?.color || 'text-[var(--brand-text-muted)]'}>{detectionLabel(type, t)}</span>
          <span className="text-[var(--brand-text-muted)]">{count}</span>
        </div>
      ))}
      {stats.accuracy_pct != null && !isNaN(stats.accuracy_pct) && (
        <div className="ml-auto">
          <span className="text-[var(--brand-text-muted)]">{t('vis.confirmed_review_rate')}</span>{' '}
          <span className="font-medium">{formatLocale ? stats.accuracy_pct.toLocaleString(formatLocale) : stats.accuracy_pct}%</span>
          <span className="text-[var(--brand-text-muted)] text-xs ml-1">{t('vis.reviewed', { count: stats.total_reviewed })}</span>
        </div>
      )}
    </div>
  )
}

function FrameModal({ detection, audience, onClose, onReview, onLabel }) {
  const { t, formatLocale } = useTranslation()
  const canReview = canDo('printers.edit')
  const [preview, setPreview] = useState(null)

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70" onClick={onClose}>
      <DialogSurface role="dialog" aria-modal="true" aria-label={t('vis.details', { type: detectionLabel(detection.detection_type, t) })} className="bg-[var(--brand-content-bg)] rounded-xl border border-[var(--brand-card-border)] max-w-3xl w-full mx-4 overflow-hidden" onClick={e => e.stopPropagation()}>
        {/* Frame */}
        <div className="relative bg-black aspect-video">
          {detection.frame_path ? (
            <BoundedVisionImage path={detection.frame_path} audience={audience} selected alt={t('vis.detection_frame')} className="w-full h-full object-contain" onImage={setPreview} />
          ) : (
            <div className="flex items-center justify-center h-full text-[var(--brand-text-muted)]">
              <Camera size={48} />
            </div>
          )}
          {/* Bounding box overlay */}
          {detection.bbox_json && detection.frame_path && (
            <BboxOverlay bbox={(() => { try { return JSON.parse(detection.bbox_json) } catch { return null } })()} dimensions={preview} />
          )}
        </div>

        {/* Details */}
        <div className="p-4">
          <div className="flex items-center justify-between mb-3">
            <div className="flex flex-wrap items-center gap-3">
              <SourceMarker det={detection} />
              <span className={`px-2 py-0.5 rounded-md text-xs font-medium ${TYPE_META[detection.detection_type]?.bg} ${TYPE_META[detection.detection_type]?.color}`}>
                {detectionLabel(detection.detection_type, t)}
              </span>
              <span className={`px-2 py-0.5 rounded-md text-xs font-medium ${STATUS_META[detection.status]?.bg} ${STATUS_META[detection.status]?.color}`}>
                {reviewStatus(detection.status, t)}
              </span>
              {sourceOf(detection) === 'vigil' && <span className="text-sm font-mono text-[var(--brand-text-secondary)]">
                {detection.confidence != null ? (detection.confidence * 100).toFixed(0) + '%' : '-'}
              </span>}
            </div>
            <button onClick={onClose} aria-label={t('vis.close_detection_details')} className="text-[var(--brand-text-muted)] hover:text-white">
              <X size={20} aria-hidden="true" />
            </button>
          </div>

          <div className="text-sm text-[var(--brand-text-muted)] mb-3">
            <span className="font-medium text-[var(--brand-text-primary)]">{detection.printer_nickname || detection.printer_name}</span>
            <span className="mx-2">&middot;</span>
            {formatDate(detection.created_at, formatLocale)}
            <PrinterReport det={detection} />
          </div>

          {/* Review actions */}
          {canReview && (detection.status === 'pending' || detection.status === 'informational') && (
            <div className="flex items-center gap-2 flex-wrap">
              <button
                onClick={() => onReview(detection.id, 'confirmed')}
                className="flex items-center gap-1.5 px-3 py-1.5 bg-red-600 hover:bg-red-500 rounded-md text-sm font-medium transition-colors"
              >
                <AlertTriangle size={14} />
                {t('vis.confirm_issue')}
              </button>
              <button
                onClick={() => onReview(detection.id, 'dismissed')}
                className="flex items-center gap-1.5 px-3 py-1.5 bg-[var(--brand-card-border)] hover:opacity-80 rounded-md text-sm font-medium transition-colors"
              >
                <X size={14} />
                {t('vis.dismiss')}
              </button>

            </div>
          )}
          {canReview && detection.frame_path && <button onClick={() => onLabel(detection.id)} className="rounded border px-3 py-1.5">{t('vis.label_for_training')}</button>}
        </div>
      </DialogSurface>
    </div>
  )
}

function BboxOverlay({ bbox, dimensions }) {
  const [dims, setDims] = useState(null)

  useEffect(() => { setDims(dimensions ? { w: dimensions.width, h: dimensions.height } : null) }, [dimensions])

  if (!Array.isArray(bbox) || bbox.length !== 4 || bbox.some(value => typeof value !== 'number' || !Number.isFinite(value)) || !dims) return null
  const [x1, y1, x2, y2] = bbox
  const sw = Math.max(2, Math.round(dims.w / 200))

  return (
    <svg
      className="absolute inset-0 w-full h-full"
      viewBox={`0 0 ${dims.w} ${dims.h}`}
      preserveAspectRatio="xMidYMid meet"
      style={{ pointerEvents: 'none' }}
    >
      <rect
        x={x1} y={y1}
        width={x2 - x1} height={y2 - y1}
        fill="rgba(239, 68, 68, 0.08)"
        stroke="#ef4444"
        strokeWidth={sw}
        rx={3}
      />
    </svg>
  )
}


export default function Detections() {
  const { t, formatLocale } = useTranslation()
  const queryClient = useQueryClient()
  const { data: principal } = useQuery<User | null>({ queryKey: ['auth', 'me'], queryFn: auth.me, enabled: false })
  const audience = maintenanceAudience(principal)
  const current = () => !!audience && maintenanceAudience(queryClient.getQueryData<User | null>(['auth', 'me'])) === audience
  const [layout, setLayout] = useState('grid')
  const [dataset, setDataset] = useState<{ audience: string; initialId?: number } | null>(null)
  const [typeFilter, setTypeFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  // The printer page links here with ?source=printer&printer=<id>.
  const linked = new URLSearchParams(useLocation().search)
  const [printerFilter, setPrinterFilter] = useState(() => /^\d+$/.test(linked.get('printer') || '') ? linked.get('printer') : '')
  const [sourceFilter, setSourceFilter] = useState(() => ['printer', 'vigil'].includes(linked.get('source') || '') ? linked.get('source') : '')
  const [selectedDetection, setSelectedDetection] = useState(null)
  const [page, setPage] = useState(0)
  const LIMIT = 30

  const { data: statsData } = useQuery({
    queryKey: ['vision-stats', audience],
    enabled: !!audience,
    queryFn: () => vision.getStats(7),
    refetchInterval: 30000,
  })

  const params: Parameters<typeof vision.getDetections>[0] = { limit: LIMIT, offset: page * LIMIT }
  if (typeFilter) params.detection_type = typeFilter
  if (statusFilter) params.status = statusFilter
  if (printerFilter) params.printer_id = printerFilter
  if (sourceFilter) params.source = sourceFilter

  const { data, isLoading } = useQuery({
    enabled: !!audience,
    queryKey: ['vision-detections', audience, typeFilter, statusFilter, printerFilter, sourceFilter, page],
    queryFn: () => vision.getDetections(params),
    refetchInterval: 15000,
  })

  const { data: printersData } = useQuery({
    queryKey: ['printers', 'vision-maintenance', audience],
    enabled: !!audience,
    queryFn: () => printers.list(),
  })

  const items = data?.items || []
  const total = data?.total || 0

  const [selectedIds, setSelectedIds] = useState(new Set<number>())

  const selectionGeneration = useRef(0)
  const openDetection = (row) => { selectionGeneration.current++; setSelectedDetection(row) }
  const closeDetection = () => { selectionGeneration.current++; setSelectedDetection(null) }
  const handleReview = async (id, status) => {
    const epoch = selectionGeneration.current
    if (!current() || !canDo('printers.edit')) return
    try {
      await vision.reviewDetection(id, status)
      if (!current() || epoch !== selectionGeneration.current) return
      queryClient.invalidateQueries({ queryKey: ['vision-detections'] })
      queryClient.invalidateQueries({ queryKey: ['vision-stats'] })
      setSelectedDetection(null)
    } catch (e) {
      if (!current() || epoch !== selectionGeneration.current) return
      toast.error(t('vis.review_failed', { message: requestMessage(e, t) || t('common.unknown_error') }))
    }
  }

  // v1.8.8: one-click "false alarm → resume print" flow. Calls the
  // server's dismiss-and-resume endpoint, which marks the detection
  // dismissed AND calls the printer's resume dispatch in a single
  // request. Idempotent on both sides.
  const handleDismissAndResume = async (id) => {
    try {
      const res = await vision.dismissAndResume(id)
      queryClient.invalidateQueries({ queryKey: ['vision-detections'] })
      queryClient.invalidateQueries({ queryKey: ['vision-stats'] })
      queryClient.invalidateQueries({ queryKey: ['printers'] })
      setSelectedDetection(null)
      // Surface what actually happened — the printer may have already
      // been running (nothing to resume) or the resume call may have
      // failed while the dismiss succeeded.
      const acts = (res && res.actions) || []
      const printerAction = acts.find((a) => a.startsWith('printer:')) || ''
      if (printerAction === 'printer:resumed') {
        toast.success(t('vis.dismissed_and_print_resumed'))
      } else if (printerAction === 'printer:already_running') {
        toast.success(t('vis.dismissed_printer_was_already_running'))
      } else if (printerAction === 'printer:resume_failed') {
        toast.error(t('vis.dismissed_but_resume_failed_check_the_printer'))
      } else {
        toast.success(t('vis.dismissed'))
      }
    } catch (e) {
      toast.error(t('vis.action_failed', { message: requestMessage(e, t) || t('common.unknown_error') }))
    }
  }

  const handleBulkReview = async (status) => {
    if (!current() || !canDo('printers.edit')) return
    if (selectedIds.size === 0) return
    try {
      await Promise.all([...selectedIds].map(id => vision.reviewDetection(id, status)))
      if (!current()) return
      queryClient.invalidateQueries({ queryKey: ['vision-detections'] })
      queryClient.invalidateQueries({ queryKey: ['vision-stats'] })
      setSelectedIds(new Set())
      toast.success(status === 'confirmed' ? t('vis.bulk_confirmed', { count: selectedIds.size }) : t('vis.bulk_dismissed', { count: selectedIds.size }))
    } catch (e) {
      if (!current()) return
      toast.error(t('vis.bulk_failed', { message: requestMessage(e, t) || t('common.unknown_error') }))
    }
  }

  const toggleSelect = (id, e) => {
    e.stopPropagation()
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  useEffect(() => { closeDetection(); setSelectedIds(new Set()); setPage(0); setDataset(null); return () => imageBudget.clear(audience) }, [audience])
  if (!audience) return <div className="p-4">{t('vis.historical_vision_records_require_platform_maintenance_access')}</div>
  if (dataset?.audience === audience) return <div className="p-4 space-y-3"><button onClick={() => setDataset(null)}>{t('vis.back_to_detections')}</button><TrainingDataset key={audience} initialId={dataset.initialId} /></div>
  return (
    <div className="p-4 md:p-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4">
        <div>
          <div className="flex items-center gap-3">
            <Eye className="text-[var(--brand-primary)]" size={24} />
            <div>
              <h1 className="text-xl md:text-2xl font-display font-bold">{t('vis.vigil_ai_detections')}</h1>
              <p className="text-xs md:text-sm text-[var(--brand-text-muted)] mt-1">
                {t('vis.ai_detected_print_failures_from_camera_feeds')}
              </p>
            </div>
          </div>
        </div>
      </div>

      {total > 0 && <p className="text-xs text-[var(--brand-text-muted)]">{t('vis.detections_recorded_before_odin_tracked_who_owns')}</p>}
      <div className={t.locale === 'en' ? 'flex gap-2 my-3' : 'flex flex-wrap gap-2 my-3'}><button aria-pressed={layout === 'grid'} onClick={() => setLayout('grid')}>{t('vis.grid_view')}</button><button aria-pressed={layout === 'list'} onClick={() => setLayout('list')}>{t('vis.list_view')}</button><button onClick={() => { if (current()) setDataset({ audience }) }}>{t('vis.training_dataset')}</button><PendingReview audience={audience} current={current} /></div>
      <StatBar stats={statsData} />

      {/* Filters */}
      <div className="flex flex-wrap items-center gap-2 mb-4">
        <select aria-label={t('vis.filter_by_detection_type')}
          value={typeFilter}
          onChange={e => { setTypeFilter(e.target.value); setPage(0) }}
          className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm focus:outline-hidden focus:border-[var(--brand-text-muted)]"
        >
          <option value="">{t('printers.all_types')}</option>
          <option value="spaghetti">{t('vis.spaghetti')}</option>
          <option value="first_layer">{t('vis.first_layer')}</option>
          <option value="detachment">{t('vis.detachment')}</option>
          <option value="build_plate_empty">{t('vis.plate_ready_label')}</option>
          <option value="nozzle_clump">{t('vis.nozzle_clumping_label')}</option>
          <option value="air_print">{t('vis.air_printing_label')}</option>
          <option value="shift_collapse">{t('vis.shift_or_collapse_label')}</option>
          <option value="chute_pileup">{t('vis.waste_chute_full_label')}</option>
        </select>

        <select aria-label={t('order.filter_by_status')}
          value={statusFilter}
          onChange={e => { setStatusFilter(e.target.value); setPage(0) }}
          className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm focus:outline-hidden focus:border-[var(--brand-text-muted)]"
        >
          <option value="">{t('order.all_statuses')}</option>
          <option value="pending">{t('vis.pending')}</option>
          <option value="confirmed">{t('vis.confirmed')}</option>
          <option value="dismissed">{t('vis.dismissed')}</option>
          <option value="auto_paused">{t('vis.auto_paused')}</option>
          <option value="informational">{t('vis.informational')}</option>
        </select>

        <select aria-label={t('archive.filter_by_printer')}
          value={printerFilter}
          onChange={e => { setPrinterFilter(e.target.value); setPage(0) }}
          className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm focus:outline-hidden focus:border-[var(--brand-text-muted)]"
        >
          <option value="">{t('archive.all_printers')}</option>
          {(printersData || []).map(p => (
            <option key={p.id} value={p.id}>{p.nickname || p.name}</option>
          ))}
        </select>

        <select aria-label={t('vis.filter_by_source')}
          value={sourceFilter}
          onChange={e => { setSourceFilter(e.target.value); setPage(0) }}
          className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm focus:outline-hidden focus:border-[var(--brand-text-muted)]"
        >
          <option value="">{t('vis.all_sources')}</option>
          <option value="printer">{t('common.printer')}</option>
          <option value="vigil">Vigil</option>
        </select>

        <span className="text-xs text-[var(--brand-text-muted)] ml-auto">
          {t('vis.count', { count: total })}
        </span>
      </div>

      {/* Detection grid */}
      {isLoading && (
        <PageState kind="loading" className="text-center text-[var(--brand-text-muted)] py-12 text-sm">{t('vis.loading_detections')}</PageState>
      )}

      {!isLoading && items.length === 0 && (
        <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)]">
          <EmptyState
            icon={Eye}
            title={t('vis.no_detections_found')}
            description={t('vis.detections_will_appear_here_when_the_vision')}
          />
        </div>
      )}

      {/* Bulk action bar */}
      {selectedIds.size > 0 && canDo('printers.edit') && (
        <div className={`flex items-center gap-3 mb-4 p-3 bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)]${t.locale === 'en' ? '' : ' flex-wrap'}`}>
          <span className="text-sm text-[var(--brand-text-secondary)]">{t('vis.selected', { count: selectedIds.size })}</span>
          <button
            onClick={() => handleBulkReview('confirmed')}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-red-600 hover:bg-red-500 rounded-md text-xs font-medium transition-colors"
          >
            <AlertTriangle size={12} /> {t('vis.confirm_all')}
          </button>
          <button
            onClick={() => handleBulkReview('dismissed')}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-[var(--brand-card-border)] hover:opacity-80 rounded-md text-xs font-medium transition-colors"
          >
            <X size={12} /> {t('vis.dismiss_all')}
          </button>
          <button
            onClick={() => setSelectedIds(new Set())}
            className="text-xs text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)] ml-auto"
          >
            {t('vis.clear_selection')}
          </button>
        </div>
      )}

      {items.length > 0 && (
        <>
          <div className={layout === 'grid' ? "grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3" : "flex flex-col gap-3"}>
            {items.map(det => (
              <div
                key={det.id}
                className={`bg-[var(--brand-content-bg)] rounded-md border overflow-hidden cursor-pointer hover:border-[var(--brand-text-muted)] transition-colors ${selectedIds.has(det.id) ? 'border-[var(--brand-primary)] ring-1 ring-[var(--brand-primary)]/30' : 'border-[var(--brand-card-border)]'}`}
                onClick={() => openDetection(det)}
              >
                {/* Thumbnail */}
                <div className="relative aspect-video bg-black">
                  {det.frame_path ? (
                    <BoundedVisionImage path={det.frame_path} audience={audience} alt={t('vis.detection_thumbnail')} className="w-full h-full object-cover" />
                  ) : (
                    <div className="flex items-center justify-center h-full text-[var(--brand-text-muted)]">
                      <Camera size={24} />
                    </div>
                  )}
                  {/* Confidence badge */}
                  {sourceOf(det) === 'vigil' && <div className="absolute top-2 right-2 px-1.5 py-0.5 bg-black/70 rounded-md text-xs font-mono">
                    {det.confidence != null ? (det.confidence * 100).toFixed(0) + '%' : '-'}
                  </div>}
                  {/* Checkbox for bulk select */}
                  {canDo('printers.edit') && (
                    <div className="absolute top-2 left-2">
                      <CheckTarget><input
                        type="checkbox"
                        aria-label={t('vis.select', { type: t.locale === 'en' ? det.detection_type : detectionLabel(det.detection_type, t), id: det.id })}
                        checked={selectedIds.has(det.id)}
                        onChange={(e) => toggleSelect(det.id, e)}
                        onClick={(e) => e.stopPropagation()}
                        className="w-4 h-4 rounded border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] text-[var(--brand-primary)] focus:ring-[var(--brand-primary)]"
                      /></CheckTarget>
                    </div>
                  )}
                </div>

                {/* Info */}
                <div className="p-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-1 mb-1">
                    <span className="flex min-w-0 items-center gap-1.5">
                      <SourceMarker det={det} />
                      <span className={`text-xs font-medium ${TYPE_META[det.detection_type]?.color}`}>
                        {detectionLabel(det.detection_type, t)}
                      </span>
                    </span>
                    <span className={`px-1.5 py-0.5 rounded-md text-xs font-medium ${STATUS_META[det.status]?.bg} ${STATUS_META[det.status]?.color}`}>
                      {reviewStatus(det.status, t)}
                    </span>
                  </div>
                  <div className="flex items-center justify-between text-xs text-[var(--brand-text-muted)]">
                    <Link
                      to={`/cameras/${det.printer_id}`}
                      onClick={(e) => e.stopPropagation()}
                      className="hover:text-[var(--brand-primary)] transition-colors"
                    >
                      {det.printer_nickname || det.printer_name}
                    </Link>
                    <span>{formatDate(det.created_at, formatLocale)}</span>
                  </div>
                  <PrinterReport det={det} />
                  {/* Inline quick actions for pending items */}
                  {det.status === 'pending' && canDo('printers.edit') && (
                    <div className="flex items-center gap-1.5 mt-2 pt-2 border-t border-[var(--brand-card-border)]">
                      <button
                        onClick={(e) => { e.stopPropagation(); handleReview(det.id, 'confirmed') }}
                        className="flex items-center gap-1 px-2 py-1 bg-red-900/40 hover:bg-red-900/60 rounded text-xs text-red-400 font-medium transition-colors"
                      >
                        <AlertTriangle size={10} /> {t('common.confirm')}
                      </button>
                      <button
                        onClick={(e) => { e.stopPropagation(); handleReview(det.id, 'dismissed') }}
                        className="flex items-center gap-1 px-2 py-1 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded text-xs text-[var(--brand-text-muted)] font-medium transition-colors"
                      >
                        <X size={10} /> {t('vis.dismiss')}
                      </button>
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>

          {/* Pagination */}
          {total > LIMIT && (
            <div className="flex items-center justify-center gap-2 mt-4">
              <button
                onClick={() => setPage(p => Math.max(0, p - 1))}
                disabled={page === 0}
                className="px-3 py-1.5 bg-[var(--brand-input-bg)] rounded-md text-sm disabled:opacity-40 hover:bg-[var(--brand-card-border)] transition-colors"
              >
                {t('common.previous')}
              </button>
              <span className="text-sm text-[var(--brand-text-muted)]">
                {t('vis.page', { page: page + 1, total: Math.ceil(total / LIMIT) })}
              </span>
              <button
                onClick={() => setPage(p => p + 1)}
                disabled={(page + 1) * LIMIT >= total}
                className="px-3 py-1.5 bg-[var(--brand-input-bg)] rounded-md text-sm disabled:opacity-40 hover:bg-[var(--brand-card-border)] transition-colors"
              >
                {t('common.next')}
              </button>
            </div>
          )}
        </>
      )}

      {/* Detail modal */}
      {selectedDetection && (
        <FrameModal
          key={audience}
          audience={audience}
          detection={selectedDetection}
          onClose={closeDetection}
          onReview={handleReview}
          onLabel={(id) => { if (current()) { setSelectedDetection(null); setDataset({ audience, initialId: id }) } }}
        />
      )}
    </div>
  )
}
