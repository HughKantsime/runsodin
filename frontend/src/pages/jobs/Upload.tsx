import { useTranslation } from '../../contexts/I18nContext'
import LibraryFolderPicker from '../../components/jobs/LibraryFolderPicker'
import ControlledPart from '../../components/shared/ControlledPart'
import { materialLabel } from '../../utils/shared'
import { displayName } from '../../utils/displayName'
import { useState, useCallback, useEffect, useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Upload as UploadIcon, FileUp, Clock, Scale, Layers, Check, Printer, Trash2, ArrowRight, Calendar, CheckSquare, Square, Zap } from 'lucide-react'
import { useNavigate, Link } from 'react-router-dom'
import clsx from 'clsx'
import toast from 'react-hot-toast'
import ConfirmModal from '../../components/shared/ConfirmModal'
import Select from '../../components/ui/Select'
import { FileFactChips, PrinterFitLine } from '../../components/models/FileFacts'

import { printFiles, getApprovalSetting, printers } from '../../api'
import { models as modelsApi } from '../../api'
import { getCurrentUser } from '../../permissions'

import { batchLimit, isPrintFile, printFileExtensions, sendPrintFile, UploadBatch, useUploadBatch } from './UploadBatch'

const supportedFiles = printFileExtensions.join(', ')

function DropZone({ onFileSelect, isUploading, uploadProgress }) {
  const { t } = useTranslation()
  const [isDragging, setIsDragging] = useState(false)

  const handleDrag = useCallback((e) => { e.preventDefault(); e.stopPropagation() }, [])
  const handleDragIn = useCallback((e) => { e.preventDefault(); e.stopPropagation(); setIsDragging(true) }, [])
  const handleDragOut = useCallback((e) => { e.preventDefault(); e.stopPropagation(); setIsDragging(false) }, [])
  const handleDrop = useCallback((e) => {
    e.preventDefault(); e.stopPropagation(); setIsDragging(false)
    const files = e.dataTransfer?.files
    if (!files?.length || isUploading) return
    if (files.length === 1 && !isPrintFile(files[0])) {
      toast.error(t('upload.supported', { types: supportedFiles }))
      return
    }
    onFileSelect(Array.from(files))
  }, [onFileSelect, isUploading, t])

  const handleFileInput = (e) => {
    if (e.target.files?.length) onFileSelect(Array.from(e.target.files))
    if (e.target.files?.length > batchLimit) e.target.value = ''
  }

  return (
    <div
      className={clsx(
        'border-2 border-dashed rounded-md p-5 md:p-12 text-center transition-all',
        isDragging ? 'border-[var(--brand-primary)] bg-[var(--brand-primary)]/10' : 'border-[var(--brand-card-border)] hover:border-[var(--brand-text-muted)]',
        isUploading && 'opacity-50 pointer-events-none'
      )}
      onDragEnter={handleDragIn}
      onDragLeave={handleDragOut}
      onDragOver={handleDrag}
      onDrop={handleDrop}
    >
      <input
        type="file"
        multiple
        accept={printFileExtensions.join(',')}
        onChange={handleFileInput}
        className="sr-only focus:not-sr-only focus:absolute focus:z-10 focus:p-2 focus:bg-[var(--brand-card-bg)]"
        id="file-upload"
        disabled={isUploading}
      />
      <label htmlFor="file-upload" className="cursor-pointer">
        <div className="flex flex-col items-center gap-3 md:gap-4">
          <div className={clsx('p-3 md:p-4 rounded-full', isDragging ? 'bg-[var(--brand-primary)]' : 'bg-[var(--brand-input-bg)]')}>
            <FileUp size={36} className={isDragging ? 'text-white' : 'text-[var(--brand-text-secondary)]'} />
          </div>
          <div>
            {isUploading ? (
              <>
                <p className="text-base md:text-lg font-medium">{t('upload.uploading')}</p>
                {uploadProgress != null && (
                  <div className="mt-3 w-48 max-w-full mx-auto">
                    <div className="bg-[var(--brand-input-bg)] rounded-full h-2 overflow-hidden" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-label={t('upload.progress')} aria-valuenow={Math.round(uploadProgress)}>
                      <div className="bg-[var(--brand-primary)] h-full rounded-full transition-all duration-300" style={{ width: `${uploadProgress}%` }} />
                    </div>
                    <p className="text-sm text-[var(--brand-text-secondary)] mt-1">{uploadProgress}%</p>
                  </div>
                )}
              </>
            ) : (
              <>
                <p className="text-base md:text-lg font-medium">{t('upload.drop', { types: printFileExtensions.slice(0, -1).join(', '), last: printFileExtensions[printFileExtensions.length - 1] })}</p>
                <p className="text-[var(--brand-text-muted)] text-sm mt-1">{t('upload.or_click')}</p>
              </>
            )}
          </div>
        </div>
      </label>
    </div>
  )
}

function FilamentBadge({ filament }) {
  return (
    <div className="flex items-center gap-2 bg-[var(--brand-input-bg)] rounded-md px-3 py-2">
      <div className="w-4 h-4 rounded-full border border-[var(--brand-text-muted)]" style={{ backgroundColor: filament.color }} />
      <span className="text-sm">{materialLabel(filament.type)}</span>
      <span className="text-xs text-[var(--brand-text-muted)]">{filament.used_grams}g</span>
    </div>
  )
}

function UploadSuccess({ data, onUploadAnother, onViewLibrary, onScheduleNow, onUpdateObjects, submitForApproval, onBack = null, queued = false }) {
  const { t } = useTranslation()
  const [piecesBefore, piecesAfter] = t('upload.pieces').split('{pieces}')
  const [quickPrinted, setQuickPrinted] = useState(queued)
  const quickPrintMut = useMutation({
    mutationFn: () => modelsApi.schedule(data.model_id, undefined, { quick_print: true }),
    onSuccess: (job) => {
      setQuickPrinted(true)
      let message = t('upload.approval')
      if (job.status === 'scheduled') message = t('upload.assigned', { printer: job.printer_name })
      if (job.status === 'pending') {
        const reason = job.waiting_details?.reason === 'printer_offline_long'
          ? t('waiting.printer_offline_long', { count: job.waiting_details.hours }) : job.waiting_reason
        message = [t('upload.waiting'), reason].filter(Boolean).join(' ')
      }
      if (job.also_scheduled) {
        const base = t.locale === 'en' ? message.replace(/\.$/, '') : message
        message = t('upload.also', { message: base, count: job.also_scheduled })
      }
      toast.success(message)
    },
    onError: (err) => toast.error(t('upload.quick_failed', { error: err.message })),
  })
  // The upload says when the scheduler would refuse this file (no plate G-code).
  const quickPrintBlocked = data.quick_print_ready === false
  const quickPrintReason = data.quick_print_blocked_reason || t('upload.blocked')

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] overflow-hidden">
      <div className="flex flex-col md:flex-row">
        {/* Thumbnail */}
        <div className="w-full md:w-64 h-48 md:h-64 bg-[var(--brand-content-bg)] shrink-0">
          {data.thumbnail_b64 ? (
            <img src={`data:image/png;base64,${data.thumbnail_b64}`} alt={displayName(data, t('common.unnamed_print'))} className="w-full h-full object-contain" />
          ) : (
            <div className="w-full h-full flex items-center justify-center text-[var(--brand-text-muted)]">{t('upload.no_preview')}</div>
          )}
        </div>

        {/* Details */}
        <div className="min-w-0 flex-1 p-4 [overflow-wrap:anywhere] md:p-6">
          <div className="flex flex-wrap items-center gap-2 mb-3">
            <div className="w-6 h-6 rounded-full bg-green-600 flex items-center justify-center shrink-0">
              <Check size={14} className="text-white" />
            </div>
            <span className="text-green-400 font-medium text-sm">
                  {data?.is_new_model === false ? t('upload.variant') : t('upload.added')}
                </span>
                {data?.printer_model && data.printer_model !== 'Unknown' && (
                  <span className="ml-2 px-2 py-0.5 bg-blue-500/20 text-blue-300 rounded-md text-xs">
                    {data.printer_model}
                  </span>
                )}
          </div>

          <h2 className="text-xl md:text-2xl font-display font-bold mb-4 [overflow-wrap:anywhere]">{displayName(data, t('common.unnamed_print'))}</h2>

          <div className="grid grid-cols-2 gap-3 md:gap-4 mb-4">
            <div className="flex items-center gap-2 md:gap-3">
              <Clock size={18} className="text-[var(--brand-text-muted)] shrink-0" />
              <div>
                <p className="text-xs text-[var(--brand-text-muted)]">{t('upload.time')}</p>
                <p className="font-medium text-sm">{data.print_time_formatted || t('common.unknown')}</p>
              </div>
            </div>
            <div className="flex items-center gap-2 md:gap-3">
              <Scale size={18} className="text-[var(--brand-text-muted)] shrink-0" />
              <div>
                <p className="text-xs text-[var(--brand-text-muted)]">{t('upload.weight')}</p>
                <p className="font-medium text-sm">{data.total_weight_grams}g</p>
              </div>
            </div>
            <div className="flex items-center gap-2 md:gap-3">
              <Layers size={18} className="text-[var(--brand-text-muted)] shrink-0" />
              <div>
                <p className="text-xs text-[var(--brand-text-muted)]">{t('upload.layers')}</p>
                <p className="font-medium text-sm">{data.layer_count}</p>
              </div>
            </div>
            <div className="flex items-center gap-2 md:gap-3">
              <Printer size={18} className="text-[var(--brand-text-muted)] shrink-0" />
              <div>
                <p className="text-xs text-[var(--brand-text-muted)]">{t('upload.sliced_for')}</p>
                <p className="font-medium text-sm">{data.printer_model || t('common.unknown')}</p>
              </div>
            </div>
          </div>

          <PrinterFitLine fit={data.printer_fit} className="mb-3" />
          <FileFactChips facts={data.file_facts} className="mb-4" />

          {data.filaments?.length > 0 && (
            <div className="mb-4">
              <p className="text-sm text-[var(--brand-text-muted)] mb-2">{t('floor.filaments')}</p>
              <div className="flex flex-wrap gap-2">
                {data.filaments.map((f, i) => (<FilamentBadge key={i} filament={f} />))}
              </div>
            </div>
          )}

          {data.objects?.length > 0 && (
            <div className="mb-4">
              <div className="flex flex-wrap gap-2 items-center justify-between mb-2">
                <p className="text-sm text-[var(--brand-text-muted)]">{t('upload.objects')}</p>
                <p className="text-xs text-[var(--brand-text-secondary)]">
                  {piecesBefore}<span className="text-green-400 font-medium">{data.objects.filter(o => o.checked).length}</span>{piecesAfter}
                </p>
                {data.is_new_model === false && (
                  <p className="text-xs text-[var(--brand-text-muted)]">{t('upload.keeps', { pieces: data.quantity_per_bed ?? 1 })}</p>
                )}
              </div>
              <div className="bg-[var(--brand-input-bg)]/50 rounded-md p-2 max-h-32 overflow-y-auto space-y-1">
                {data.objects.map((obj, i) => (
                  <label key={i} className="flex items-center gap-2 p-1.5 hover:bg-[var(--brand-card-border)]/50 rounded-md cursor-pointer">
                    <input
                      type="checkbox"
                      checked={obj.checked}
                      onChange={() => {
                        const newObjects = [...data.objects]
                        newObjects[i] = { ...newObjects[i], checked: !newObjects[i].checked }
                        onUpdateObjects?.(newObjects)
                      }}
                      className="w-4 h-4 rounded-md border-[var(--brand-text-muted)] bg-[var(--brand-card-border)] text-green-500 focus:ring-green-500"
                    />
                    <span className={`text-sm [overflow-wrap:anywhere] ${obj.is_wipe_tower ? 'text-[var(--brand-text-muted)] italic' : ''}`}>
                      {obj.name}
                      {obj.is_wipe_tower && <span className="ml-2 text-xs text-amber-500">{t('upload.tower')}</span>}
                    </span>
                  </label>
                ))}
              </div>
            </div>
          )}

          {!data.is_sliced && (
            <div className="bg-amber-900/30 border border-amber-700 rounded-md p-3 mb-4">
              <p className="text-amber-400 text-sm">{t('upload.unsliced')}</p>
            </div>
          )}
          {data.model_id && quickPrintBlocked && (
            <p id="quick-print-blocked-reason" className="text-sm text-[var(--brand-text-secondary)] mb-4">{quickPrintReason}</p>
          )}
        </div>
      </div>

      <div className="flex flex-wrap justify-end gap-3 p-3 md:p-4 bg-[var(--brand-content-bg)] border-t border-[var(--brand-card-border)]">
        {onBack && <button onClick={() => onBack(quickPrinted)} disabled={quickPrintMut.isPending} className="rounded-md border border-[var(--brand-card-border)] px-4 py-2 text-sm hover:bg-[var(--brand-input-bg)]">
          {t('upload.back')}
        </button>}
        <button onClick={onUploadAnother} className="flex items-center gap-2 px-4 py-2 rounded-md border border-[var(--brand-card-border)] hover:bg-[var(--brand-input-bg)] transition-colors text-sm">
          <UploadIcon size={16} /> {t('upload.another')}
        </button>
        {data.model_id && (
          <button
            onClick={() => data.target_printer_id ? onScheduleNow() : quickPrintMut.mutate()}
            disabled={quickPrintBlocked || quickPrintMut.isPending || quickPrinted}
            className="flex items-center gap-2 px-4 py-2 rounded-md bg-amber-600 hover:bg-amber-500 disabled:opacity-50 disabled:cursor-not-allowed text-white font-medium transition-colors text-sm"
            title={quickPrintBlocked ? quickPrintReason : data.target_printer_id ? t('upload.confirm') : t('upload.auto')}
            aria-describedby={quickPrintBlocked ? 'quick-print-blocked-reason' : undefined}
          >
            <Zap size={16} />
            {quickPrinted ? t('upload.queued') : quickPrintMut.isPending ? t('upload.queuing') : t('upload.quick')}
          </button>
        )}
        <button onClick={onScheduleNow} className="flex items-center gap-2 px-4 py-2 rounded-md bg-green-600 hover:bg-green-500 text-white font-medium transition-colors text-sm" title={t('upload.choose')}>
          <Calendar size={16} /> {submitForApproval ? t('upload.submit_approval') : t('upload.schedule_now')}
        </button>
        <button onClick={onViewLibrary} className="flex items-center gap-2 px-4 md:px-6 py-2 rounded-md bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/80 text-[var(--brand-on-primary)] font-medium transition-colors text-sm">
          {t('upload.view')} <ArrowRight size={16} />
        </button>
      </div>
    </div>
  )
}

function RecentUploads() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const deleteMutation = useMutation({
    mutationFn: (id: number) => printFiles.delete(id),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ["print-files"] }); toast.success(t('upload.deleted')) },
    onError: (err) => toast.error(t('common.delete_failed', { error: err.message })),
  })
  const { data: files } = useQuery({ queryKey: ['print-files'], queryFn: () => printFiles.list() })
  const [deleteConfirm, setDeleteConfirm] = useState(null)

  if (!files || files.length === 0) return null

  return (
    <div className="mt-6 md:mt-8">
      <div className="flex flex-wrap gap-2 items-center justify-between mb-4">
        <h3 className="text-base md:text-lg font-display font-semibold">{t('upload.recent')}</h3>
        <Link to="/models" className="text-sm text-[var(--brand-primary)] hover:text-[var(--brand-primary)]/80 transition-colors">{t('upload.all')}</Link>
      </div>
      <div className="space-y-2">
        {files.slice(0, 5).map(f => (
          <div key={f.id} className="bg-[var(--brand-card-bg)] rounded-md p-3 md:p-4 flex items-center justify-between gap-3">
            <div className="flex items-center gap-3 md:gap-4 min-w-0">
              {f.thumbnail_b64 && (
                <img src={`data:image/png;base64,${f.thumbnail_b64}`} alt={displayName(f, t('common.unnamed_print'))} className="w-10 h-10 md:w-12 md:h-12 rounded-md object-contain bg-[var(--brand-content-bg)] shrink-0" />
              )}
              <div className="min-w-0">
                <p className="font-medium text-sm truncate">{displayName(f, t('common.unnamed_print'))}</p>
                <p className="text-xs text-[var(--brand-text-muted)]">{f.print_time_formatted} • {f.total_weight_grams}g</p>
              </div>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              {f.job_id ? (
                <span className="text-xs bg-green-900/50 text-green-400 px-2 py-1 rounded-md">{t('jobs.scheduled')}</span>
              ) : (
                <span className="text-xs bg-[var(--brand-primary)]/10 text-[var(--brand-primary)] px-2 py-1 rounded-md hidden sm:inline">{t('upload.in_library')}</span>
              )}
              <button onClick={() => setDeleteConfirm(f.id)} className="p-1 text-[var(--brand-text-muted)] hover:text-red-400 transition-colors" title={t('common.delete')}><Trash2 size={16} /></button>
            </div>
          </div>
        ))}
      </div>
      <ConfirmModal
        open={!!deleteConfirm}
        onConfirm={() => { deleteMutation.mutate(deleteConfirm); setDeleteConfirm(null) }}
        onCancel={() => setDeleteConfirm(null)}
        title={t('upload.delete')}
        message={t('upload.delete_confirm')}
        confirmText={t('common.delete')}
        cancelText={t('common.cancel')}
        confirmVariant="danger"
      />
    </div>
  )
}

export default function Upload() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [uploadedFile, setUploadedFile] = useState(null)
  const [overLimit, setOverLimit] = useState(false)
  const [reviewId, setReviewId] = useState<number | null>(null)
  const batch = useUploadBatch()
  const review = batch.rows.find(row => row.id === reviewId)
  const [uploadProgress, setUploadProgress] = useState(null)
  const [targetPrinter, setTargetPrinter] = useState('')
  const { data: uploadPrinters = [] } = useQuery({ queryKey: ['printers', 'active'], queryFn: () => printers.list(true) })

  // Sellable pieces (checked objects) persist as models.quantity_per_bed for a NEW model only.
  // The server stores the default checked count; toggles re-save, coalesced into one PATCH,
  // and a pending save is flushed on unmount. Variant uploads never overwrite the model.
  const pendingQuantity = useRef(null)
  const quantityTimer = useRef(null)
  const flushQuantity = useCallback(() => {
    clearTimeout(quantityTimer.current)
    const pending = pendingQuantity.current
    pendingQuantity.current = null
    if (!pending) return
    modelsApi.update(pending.modelId, { quantity_per_bed: pending.count })
      .catch(e => toast.error(t('upload.save_failed', { error: e?.message || t('common.unknown_error') })))
  }, [t])
  const saveQuantity = useCallback((modelId, objects) => {
    if (!modelId) return
    const count = (objects || []).filter(o => o.checked).length
    clearTimeout(quantityTimer.current)
    if (count < 1) {
      pendingQuantity.current = null
      toast.error(t('upload.select'))
      return
    }
    pendingQuantity.current = { modelId, count }
    quantityTimer.current = setTimeout(flushQuantity, 250)
  }, [flushQuantity])
  useEffect(() => flushQuantity, [flushQuantity])

  const { data: approvalSetting } = useQuery({
    queryKey: ['approval-setting'],
    queryFn: getApprovalSetting,
  })
  const approvalEnabled = approvalSetting?.require_job_approval || false
  const userRole = getCurrentUser()?.role ?? null
  const showSubmitForApproval = approvalEnabled && userRole === 'viewer'

  const finishUpload = (data: unknown) => {
    setUploadedFile(data)
    // Only a new model takes its sellable pieces from this upload; the server already stored the
    // default checked count, so save only if the stored value differs. Variants never overwrite.
    const upload = data as { model_id?: number; is_new_model?: boolean; quantity_per_bed?: number | null; objects?: { checked?: boolean }[] }
    const checked = (upload?.objects || []).filter(o => o.checked).length
    if (upload?.is_new_model === true && checked > 0 && upload.quantity_per_bed !== checked) saveQuantity(upload.model_id, upload.objects)
    setUploadProgress(null)
    queryClient.invalidateQueries({ queryKey: ['print-files'] })
    queryClient.invalidateQueries({ queryKey: ['models'] })
    toast.success(t('upload.success'))
  }

  const uploadMutation = useMutation({
    mutationFn: (file: File) => {
      setUploadProgress(0)
      return sendPrintFile(file, targetPrinter, t, setUploadProgress)
    },
    onSuccess: finishUpload,
    onError: (err) => {
      setUploadProgress(null)
      toast.error(err.message || t('upload.failed'))
    },
  })

  function handleFileSelect(files: File[]) {
    setOverLimit(files.length > batchLimit)
    if (files.length > batchLimit) return
    if (files.length === 1) uploadMutation.mutate(files[0])
    else batch.start(files, targetPrinter)
  }

  function uploadMore() {
    if (batch.rows.length) {
      flushQuantity()
      setReviewId(null)
      batch.clear()
      uploadMutation.reset()
    }
    setUploadedFile(null)
  }

  const viewLibrary = () => navigate('/models')
  const clearLimit = () => setOverLimit(false)

  return (
    <div className="p-4 md:p-6"
      onChangeCapture={clearLimit}
      onDropCapture={clearLimit}
      onClickCapture={event => {
        if (event.target instanceof Element && event.target.closest('button, a, input')) clearLimit()
      }}>
      <div className="mb-6 md:mb-8">
        <div className="flex items-center gap-3">
          <UploadIcon className="text-[var(--brand-primary)]" size={24} />
          <div>
            <h1 className="text-xl md:text-2xl font-display font-bold">{t('upload.heading')}</h1>
            <p className="text-[var(--brand-text-muted)] text-sm mt-1">{t('upload.library', { types: supportedFiles })}</p>
          </div>
        </div>
      </div>

      {uploadedFile && <ControlledPart kind="files" id={uploadedFile.id} />}
      {uploadedFile?.target_printer_id && <p className="mb-3 text-sm">{t('upload.bound', { name: uploadPrinters.find(p => p.id === uploadedFile.target_printer_id)?.name || uploadedFile.target_printer_id })}</p>}
      {uploadedFile ? (
        <UploadSuccess
          data={uploadedFile}
          onUploadAnother={uploadMore}
          onViewLibrary={viewLibrary}
          queued={review?.queued}
          onBack={review && ((queued: boolean) => {
            flushQuantity()
            batch.update(review.id, { data: uploadedFile, queued })
            setReviewId(null)
            setUploadedFile(null)
          })}
          onUpdateObjects={(newObjects) => {
            setUploadedFile(prev => ({ ...prev, objects: newObjects }))
            if (uploadedFile?.is_new_model === true) saveQuantity(uploadedFile?.model_id, newObjects)
          }}
          onScheduleNow={() => navigate(`/models?schedule=${uploadedFile.model_id}`)}
          submitForApproval={showSubmitForApproval}
        />
      ) : (
        <>
          <UploadBatch batch={batch} onMore={uploadMore} onViewLibrary={viewLibrary} onReview={id => {
            setReviewId(id)
            setUploadedFile(batch.rows.find(row => row.id === id).data)
          }} />
          {!batch.rows.length && <>
            <Select label={t('upload.target')} id="upload-target-printer" value={targetPrinter} onChange={e => setTargetPrinter(e.target.value)} disabled={uploadMutation.isPending} className="w-full mb-4 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] px-3 py-2">
              <option value="">{t('upload.any')}</option>
              {uploadPrinters.filter(p => p.is_active).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
            </Select>
            <DropZone onFileSelect={handleFileSelect} isUploading={uploadMutation.isPending} uploadProgress={uploadProgress} />
            {overLimit && <p role="alert" className="mt-4 text-sm">{t('upload.limit', { limit: batchLimit })}</p>}
            {uploadMutation.isError && !overLimit && (
              <div className="mt-4 bg-red-900/30 border border-red-700 rounded-md p-4">
                <p className="text-red-400 text-sm">{uploadMutation.error?.message || t('upload.failed')}</p>
              </div>
            )}
            <LibraryFolderPicker disabled={uploadMutation.isPending} targetPrinter={targetPrinter} onAdded={finishUpload} />
            <RecentUploads />
          </>}
        </>
      )}
    </div>
  )
}
