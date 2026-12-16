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

const printFileExtensions = ['.3mf', '.gcode', '.bgcode']
const supportedFiles = printFileExtensions.join(', ')
// The drop zone names every accepted type, from the same list the picker and the refusal use.
const dropHint = `Drop a ${printFileExtensions.slice(0, -1).join(', ')} or ${printFileExtensions[printFileExtensions.length - 1]} file here`

function DropZone({ onFileSelect, isUploading, uploadProgress }) {
  const [isDragging, setIsDragging] = useState(false)

  const handleDrag = useCallback((e) => { e.preventDefault(); e.stopPropagation() }, [])
  const handleDragIn = useCallback((e) => { e.preventDefault(); e.stopPropagation(); setIsDragging(true) }, [])
  const handleDragOut = useCallback((e) => { e.preventDefault(); e.stopPropagation(); setIsDragging(false) }, [])
  const handleDrop = useCallback((e) => {
    e.preventDefault(); e.stopPropagation(); setIsDragging(false)
    const files = e.dataTransfer?.files
    if (files && files.length > 0) {
      const file = files[0]
      if (printFileExtensions.some(ext => file.name.toLowerCase().endsWith(ext))) {
        onFileSelect(file)
      } else {
        toast.error(`Supported files: ${supportedFiles}`)
      }
    }
  }, [onFileSelect])

  const handleFileInput = (e) => { const file = e.target.files?.[0]; if (file) onFileSelect(file) }

  return (
    <div
      className={clsx(
        'border-2 border-dashed rounded-md p-8 md:p-12 text-center transition-all',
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
                <p className="text-base md:text-lg font-medium">Uploading...</p>
                {uploadProgress != null && (
                  <div className="mt-3 w-48 mx-auto">
                    <div className="bg-[var(--brand-input-bg)] rounded-full h-2 overflow-hidden" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-label="Upload progress" aria-valuenow={Math.round(uploadProgress)}>
                      <div className="bg-[var(--brand-primary)] h-full rounded-full transition-all duration-300" style={{ width: `${uploadProgress}%` }} />
                    </div>
                    <p className="text-sm text-[var(--brand-text-secondary)] mt-1">{uploadProgress}%</p>
                  </div>
                )}
              </>
            ) : (
              <>
                <p className="text-base md:text-lg font-medium">{dropHint}</p>
                <p className="text-[var(--brand-text-muted)] text-sm mt-1">or click to browse</p>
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

function UploadSuccess({ data, onUploadAnother, onViewLibrary, onScheduleNow, onUpdateObjects, submitForApproval }) {
  const [quickPrinted, setQuickPrinted] = useState(false)
  const quickPrintMut = useMutation({
    mutationFn: () => modelsApi.schedule(data.model_id, undefined, { quick_print: true }),
    onSuccess: (job) => {
      setQuickPrinted(true)
      let message = 'Job submitted for approval'
      if (job.status === 'scheduled') message = `Assigned to ${job.printer_name}`
      if (job.status === 'pending') message = ['Waiting for a printer.', job.waiting_reason].filter(Boolean).join(' ')
      if (job.also_scheduled) {
        const others = job.also_scheduled === 1 ? '1 other waiting job was' : `${job.also_scheduled} other waiting jobs were`
        message = `${message.replace(/\.$/, '')}. ${others} also assigned.`
      }
      toast.success(message)
    },
    onError: (err) => toast.error('Quick print failed: ' + err.message),
  })
  // The upload says when the scheduler would refuse this file (no plate G-code).
  const quickPrintBlocked = data.quick_print_ready === false
  const quickPrintReason = data.quick_print_blocked_reason || 'This file cannot be queued as uploaded.'

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] overflow-hidden">
      <div className="flex flex-col md:flex-row">
        {/* Thumbnail */}
        <div className="w-full md:w-64 h-48 md:h-64 bg-[var(--brand-content-bg)] shrink-0">
          {data.thumbnail_b64 ? (
            <img src={`data:image/png;base64,${data.thumbnail_b64}`} alt={displayName(data)} className="w-full h-full object-contain" />
          ) : (
            <div className="w-full h-full flex items-center justify-center text-[var(--brand-text-muted)]">No preview</div>
          )}
        </div>

        {/* Details */}
        <div className="flex-1 p-4 md:p-6">
          <div className="flex items-center gap-2 mb-3">
            <div className="w-6 h-6 rounded-full bg-green-600 flex items-center justify-center shrink-0">
              <Check size={14} className="text-white" />
            </div>
            <span className="text-green-400 font-medium text-sm">
                  {data?.is_new_model === false ? 'Added as variant to existing model' : 'Added to Model Library'}
                </span>
                {data?.printer_model && data.printer_model !== 'Unknown' && (
                  <span className="ml-2 px-2 py-0.5 bg-blue-500/20 text-blue-300 rounded-md text-xs">
                    {data.printer_model}
                  </span>
                )}
          </div>

          <h2 className="text-xl md:text-2xl font-display font-bold mb-4 [overflow-wrap:anywhere]">{displayName(data)}</h2>

          <div className="grid grid-cols-2 gap-3 md:gap-4 mb-4">
            <div className="flex items-center gap-2 md:gap-3">
              <Clock size={18} className="text-[var(--brand-text-muted)] shrink-0" />
              <div>
                <p className="text-xs text-[var(--brand-text-muted)]">Print Time</p>
                <p className="font-medium text-sm">{data.print_time_formatted || 'Unknown'}</p>
              </div>
            </div>
            <div className="flex items-center gap-2 md:gap-3">
              <Scale size={18} className="text-[var(--brand-text-muted)] shrink-0" />
              <div>
                <p className="text-xs text-[var(--brand-text-muted)]">Weight</p>
                <p className="font-medium text-sm">{data.total_weight_grams}g</p>
              </div>
            </div>
            <div className="flex items-center gap-2 md:gap-3">
              <Layers size={18} className="text-[var(--brand-text-muted)] shrink-0" />
              <div>
                <p className="text-xs text-[var(--brand-text-muted)]">Layers</p>
                <p className="font-medium text-sm">{data.layer_count}</p>
              </div>
            </div>
            <div className="flex items-center gap-2 md:gap-3">
              <Printer size={18} className="text-[var(--brand-text-muted)] shrink-0" />
              <div>
                <p className="text-xs text-[var(--brand-text-muted)]">Sliced For</p>
                <p className="font-medium text-sm">{data.printer_model || 'Unknown'}</p>
              </div>
            </div>
          </div>

          <PrinterFitLine fit={data.printer_fit} className="mb-3" />
          <FileFactChips facts={data.file_facts} className="mb-4" />

          {data.filaments?.length > 0 && (
            <div className="mb-4">
              <p className="text-sm text-[var(--brand-text-muted)] mb-2">Filaments</p>
              <div className="flex flex-wrap gap-2">
                {data.filaments.map((f, i) => (<FilamentBadge key={i} filament={f} />))}
              </div>
            </div>
          )}

          {data.objects?.length > 0 && (
            <div className="mb-4">
              <div className="flex items-center justify-between mb-2">
                <p className="text-sm text-[var(--brand-text-muted)]">Objects on Plate</p>
                <p className="text-xs text-[var(--brand-text-secondary)]">
                  Sellable pieces: <span className="text-green-400 font-medium">{data.objects.filter(o => o.checked).length}</span>
                </p>
                {data.is_new_model === false && (
                  <p className="text-xs text-[var(--brand-text-muted)]">Variant: the model keeps its saved pieces per plate ({data.quantity_per_bed ?? 1}).</p>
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
                    <span className={`text-sm truncate ${obj.is_wipe_tower ? 'text-[var(--brand-text-muted)] italic' : ''}`}>
                      {obj.name}
                      {obj.is_wipe_tower && <span className="ml-2 text-xs text-amber-500">(wipe tower)</span>}
                    </span>
                  </label>
                ))}
              </div>
            </div>
          )}

          {!data.is_sliced && (
            <div className="bg-amber-900/30 border border-amber-700 rounded-md p-3 mb-4">
              <p className="text-amber-400 text-sm">This file is not sliced. Print time and filament usage are estimates.</p>
            </div>
          )}
          {data.model_id && quickPrintBlocked && (
            <p id="quick-print-blocked-reason" className="text-sm text-[var(--brand-text-secondary)] mb-4">{quickPrintReason}</p>
          )}
        </div>
      </div>

      <div className="flex justify-end gap-3 p-3 md:p-4 bg-[var(--brand-content-bg)] border-t border-[var(--brand-card-border)]">
        <button onClick={onUploadAnother} className="flex items-center gap-2 px-4 py-2 rounded-md border border-[var(--brand-card-border)] hover:bg-[var(--brand-input-bg)] transition-colors text-sm">
          <UploadIcon size={16} /> Upload Another
        </button>
        {data.model_id && (
          <button
            onClick={() => data.target_printer_id ? onScheduleNow() : quickPrintMut.mutate()}
            disabled={quickPrintBlocked || quickPrintMut.isPending || quickPrinted}
            className="flex items-center gap-2 px-4 py-2 rounded-md bg-amber-600 hover:bg-amber-500 disabled:opacity-50 disabled:cursor-not-allowed text-white font-medium transition-colors text-sm"
            title={quickPrintBlocked ? quickPrintReason : data.target_printer_id ? 'Confirm printer and filament mapping before scheduling' : 'Auto-assign to an available printer and queue immediately'}
            aria-describedby={quickPrintBlocked ? 'quick-print-blocked-reason' : undefined}
          >
            <Zap size={16} />
            {quickPrinted ? 'Queued!' : quickPrintMut.isPending ? 'Queuing...' : 'Quick Print'}
          </button>
        )}
        <button onClick={onScheduleNow} className="flex items-center gap-2 px-4 py-2 rounded-md bg-green-600 hover:bg-green-500 text-white font-medium transition-colors text-sm" title="Choose a printer and set priority before scheduling">
          <Calendar size={16} /> {submitForApproval ? 'Submit for Approval' : 'Schedule Now'}
        </button>
        <button onClick={onViewLibrary} className="flex items-center gap-2 px-4 md:px-6 py-2 rounded-md bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/80 text-[var(--brand-on-primary)] font-medium transition-colors text-sm">
          View in Library <ArrowRight size={16} />
        </button>
      </div>
    </div>
  )
}

function RecentUploads() {
  const queryClient = useQueryClient()
  const deleteMutation = useMutation({
    mutationFn: (id: number) => printFiles.delete(id),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ["print-files"] }); toast.success('Upload deleted') },
    onError: (err) => toast.error('Delete failed: ' + err.message),
  })
  const { data: files } = useQuery({ queryKey: ['print-files'], queryFn: () => printFiles.list() })
  const [deleteConfirm, setDeleteConfirm] = useState(null)

  if (!files || files.length === 0) return null

  return (
    <div className="mt-6 md:mt-8">
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-base md:text-lg font-display font-semibold">Recent Uploads</h3>
        <Link to="/models" className="text-sm text-[var(--brand-primary)] hover:text-[var(--brand-primary)]/80 transition-colors">View all models &rarr;</Link>
      </div>
      <div className="space-y-2">
        {files.slice(0, 5).map(f => (
          <div key={f.id} className="bg-[var(--brand-card-bg)] rounded-md p-3 md:p-4 flex items-center justify-between gap-3">
            <div className="flex items-center gap-3 md:gap-4 min-w-0">
              {f.thumbnail_b64 && (
                <img src={`data:image/png;base64,${f.thumbnail_b64}`} alt={displayName(f)} className="w-10 h-10 md:w-12 md:h-12 rounded-md object-contain bg-[var(--brand-content-bg)] shrink-0" />
              )}
              <div className="min-w-0">
                <p className="font-medium text-sm truncate">{displayName(f)}</p>
                <p className="text-xs text-[var(--brand-text-muted)]">{f.print_time_formatted} • {f.total_weight_grams}g</p>
              </div>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              {f.job_id ? (
                <span className="text-xs bg-green-900/50 text-green-400 px-2 py-1 rounded-md">Scheduled</span>
              ) : (
                <span className="text-xs bg-[var(--brand-primary)]/10 text-[var(--brand-primary)] px-2 py-1 rounded-md hidden sm:inline">In Library</span>
              )}
              <button onClick={() => setDeleteConfirm(f.id)} className="p-1 text-[var(--brand-text-muted)] hover:text-red-400 transition-colors" title="Delete"><Trash2 size={16} /></button>
            </div>
          </div>
        ))}
      </div>
      <ConfirmModal
        open={!!deleteConfirm}
        onConfirm={() => { deleteMutation.mutate(deleteConfirm); setDeleteConfirm(null) }}
        onCancel={() => setDeleteConfirm(null)}
        title="Delete Upload"
        message="Delete this uploaded file? The model will remain in the library."
        confirmText="Delete"
        confirmVariant="danger"
      />
    </div>
  )
}

export default function Upload() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [uploadedFile, setUploadedFile] = useState(null)
  const [uploadProgress, setUploadProgress] = useState(null)
  const [targetPrinter, setTargetPrinter] = useState('')
  const { data: uploadPrinters = [] } = useQuery({ queryKey: ['printers'], queryFn: () => printers.list(true) })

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
      .catch(e => toast.error('Failed to save sellable pieces: ' + (e?.message || 'Unknown error')))
  }, [])
  const saveQuantity = useCallback((modelId, objects) => {
    if (!modelId) return
    const count = (objects || []).filter(o => o.checked).length
    clearTimeout(quantityTimer.current)
    if (count < 1) {
      pendingQuantity.current = null
      toast.error('Select at least one sellable object')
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
    toast.success('File uploaded successfully')
  }

  const uploadMutation = useMutation({
    mutationFn: (file: File) => {
      setUploadProgress(0)
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest()
        xhr.upload.addEventListener('progress', (e) => {
          if (e.lengthComputable) {
            setUploadProgress(Math.round((e.loaded / e.total) * 100))
          }
        })
        xhr.addEventListener('load', () => {
          if (xhr.status >= 200 && xhr.status < 300) {
            resolve(JSON.parse(xhr.responseText))
          } else {
            try {
              const err = JSON.parse(xhr.responseText)
              reject(new Error(err.detail || err.message || 'Upload failed'))
            } catch {
              reject(new Error('Upload failed: ' + xhr.status))
            }
          }
        })
        xhr.addEventListener('error', () => reject(new Error('Network error')))
        xhr.open('POST', '/api/print-files/upload')
        xhr.withCredentials = true  // send session cookie
        const formData = new FormData()
        formData.append('file', file)
        if (targetPrinter) formData.append('target_printer_id', targetPrinter)
        xhr.send(formData)
      })
    },
    onSuccess: finishUpload,
    onError: (err) => {
      setUploadProgress(null)
      toast.error(err.message || 'Upload failed')
    },
  })

  const handleFileSelect = (file) => uploadMutation.mutate(file)

  return (
    <div className="p-4 md:p-6">
      <div className="mb-6 md:mb-8">
        <div className="flex items-center gap-3">
          <UploadIcon className="text-[var(--brand-primary)]" size={24} />
          <div>
            <h1 className="text-xl md:text-2xl font-display font-bold">Upload Print File</h1>
            <p className="text-[var(--brand-text-muted)] text-sm mt-1">Add files to your model library ({supportedFiles})</p>
          </div>
        </div>
      </div>

      {uploadedFile && <ControlledPart kind="files" id={uploadedFile.id} />}
      {uploadedFile?.target_printer_id && <p className="mb-3 text-sm">Bound to printer {uploadPrinters.find(p => p.id === uploadedFile.target_printer_id)?.name || uploadedFile.target_printer_id}</p>}
      {uploadedFile ? (
        <UploadSuccess
          data={uploadedFile}
          onUploadAnother={() => setUploadedFile(null)}
          onViewLibrary={() => navigate('/models')}
          onUpdateObjects={(newObjects) => {
            setUploadedFile(prev => ({ ...prev, objects: newObjects }))
            if (uploadedFile?.is_new_model === true) saveQuantity(uploadedFile?.model_id, newObjects)
          }}
          onScheduleNow={() => navigate(`/models?schedule=${uploadedFile.model_id}`)}
          submitForApproval={showSubmitForApproval}
        />
      ) : (
        <>
          <Select label="Target printer (optional)" id="upload-target-printer" value={targetPrinter} onChange={e => setTargetPrinter(e.target.value)} disabled={uploadMutation.isPending} className="w-full mb-4 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] px-3 py-2">
            <option value="">Any compatible printer</option>
            {uploadPrinters.filter(p => p.is_active).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
          </Select>
          <DropZone onFileSelect={handleFileSelect} isUploading={uploadMutation.isPending} uploadProgress={uploadProgress} />
          {uploadMutation.isError && (
            <div className="mt-4 bg-red-900/30 border border-red-700 rounded-md p-4">
              <p className="text-red-400 text-sm">{uploadMutation.error?.message || 'Upload failed'}</p>
            </div>
          )}
          <LibraryFolderPicker disabled={uploadMutation.isPending} targetPrinter={targetPrinter} onAdded={finishUpload} />
          <RecentUploads />
        </>
      )}
    </div>
  )
}
