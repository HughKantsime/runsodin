import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import ProgressBar from '../../components/ui/ProgressBar'
import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import { formatSize } from '../../utils/shared'

export const batchLimit = 25
export const printFileExtensions = ['.3mf', '.gcode', '.bgcode']
export const isPrintFile = (file: File) => printFileExtensions.some(ext => file.name.toLowerCase().endsWith(ext))

class UploadError extends Error {
  constructor(message: string, readonly retryDelay?: number) { super(message) }
}

function retryDelay(header: string | null) {
  if (!header) return 5000
  if (/^\d+$/.test(header)) return Number(header) * 1000
  const date = Date.parse(header)
  return Number.isFinite(date) ? Math.max(0, date - Date.now()) : 5000
}

// Both paths use the same multipart request. Only a batch retries busy responses.
export function sendPrintFile(file: File, targetPrinter: string, t: Translate, progress: (percent: number) => void, signal?: AbortSignal) {
  return new Promise<Record<string, unknown>>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.upload.addEventListener('progress', e => {
      if (!e.lengthComputable || !e.total) return
      const percent = (e.loaded / e.total) * 100
      // A batch enters Checking only when all bytes have been sent.
      progress(signal ? Math.floor(percent) : Math.round(percent))
    })
    if (signal) {
      xhr.upload.addEventListener('load', () => progress(100))
      const abort = () => xhr.abort()
      signal.addEventListener('abort', abort)
      xhr.addEventListener('loadend', () => signal.removeEventListener('abort', abort))
    }
    xhr.addEventListener('load', () => {
      let body
      try { body = JSON.parse(xhr.responseText) } catch { /* A proxy may return plain text. */ }
      if (xhr.status >= 200 && xhr.status < 300) {
        if (body && typeof body === 'object') resolve(body)
        else reject(new Error(t('upload.failed')))
        return
      }
      const fallback = body ? t('upload.failed') : t('upload.status', { status: xhr.status })
      if (!signal) {
        reject(new Error(body?.detail || body?.message || fallback))
        return
      }
      // Rate limits use "error", while upload and validation failures use "detail".
      const reason = [body?.detail, body?.message, body?.error?.detail, body?.error, body]
        .find(value => typeof value === 'string' && value.trim())
      const plainText = !body && !xhr.responseText.trim().startsWith('<') && xhr.responseText.trim()
      const message = reason || plainText || fallback
      const busy = xhr.status === 429 || (xhr.status === 409 && /^another upload is in progress\b/i.test(message))
      reject(new UploadError(message, busy ? retryDelay(xhr.getResponseHeader('Retry-After')) : undefined))
    })
    const failed = () => reject(new Error(t('common.network')))
    xhr.addEventListener('error', failed)
    xhr.addEventListener('abort', failed)
    xhr.addEventListener('timeout', failed)
    xhr.open('POST', '/api/print-files/upload')
    xhr.withCredentials = true
    const formData = new FormData()
    formData.append('file', file)
    if (targetPrinter) formData.append('target_printer_id', targetPrinter)
    xhr.send(formData)
  })
}

type Row = {
  id: number
  file: File
  state: 'waiting' | 'uploading' | 'checking' | 'retrying' | 'done' | 'failed' | 'skipped' | 'invalid'
  progress?: number
  reason?: string
  data?: Record<string, unknown>
  queued?: boolean
}

function waitForRetry(ms: number, signal: AbortSignal) {
  return new Promise<void>(resolve => {
    function finish() {
      clearTimeout(timer)
      signal.removeEventListener('abort', finish)
      resolve()
    }
    const timer = setTimeout(finish, ms)
    signal.addEventListener('abort', finish)
  })
}

export function useUploadBatch() {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [rows, setRows] = useState<Row[]>([])
  const pending = useRef<Row[]>([])
  const active = useRef<AbortController | null>(null)
  useEffect(() => () => active.current?.abort(), [])

  function update(id: number, patch: Partial<Row>) {
    setRows(prev => prev.map(row => row.id === id ? { ...row, ...patch } : row))
  }

  async function start(files: File[], targetPrinter: string) {
    if (active.current) return
    const initial = files.map((file, id): Row => ({ file, id, state: isPrintFile(file) ? 'waiting' : 'invalid' }))
    setRows(initial)
    pending.current = initial.filter(row => row.state === 'waiting')
    active.current = new AbortController()
    const { signal } = active.current
    // Take one row at a time so Stop and Remove only affect files still waiting.
    while (pending.current.length && !signal.aborted) {
      const { id, file } = pending.current.shift()!
      for (let attempt = 1; attempt <= 5 && !signal.aborted; attempt++) {
        update(id, { state: 'uploading', progress: 0 })
        try {
          const data = await sendPrintFile(file, targetPrinter, t, progress => {
            update(id, { state: progress === 100 ? 'checking' : 'uploading', progress })
          }, signal)
          update(id, { state: 'done', data })
          client.invalidateQueries({ queryKey: ['print-files'] })
          client.invalidateQueries({ queryKey: ['models'] })
          break
        } catch (error) {
          if (signal.aborted) return
          if (error instanceof UploadError && error.retryDelay != null && attempt < 5) {
            update(id, { state: 'retrying' })
            await waitForRetry(error.retryDelay, signal)
          } else {
            update(id, { state: 'failed', reason: error.message || t('upload.failed') })
            break
          }
        }
      }
    }
    active.current = null
  }

  function remove(id: number) {
    if (!pending.current.some(row => row.id === id)) return
    pending.current = pending.current.filter(row => row.id !== id)
    setRows(prev => prev.filter(row => row.id !== id))
  }

  function stop() {
    pending.current = []
    setRows(prev => prev.map(row => row.state === 'waiting' ? { ...row, state: 'skipped' } : row))
  }

  return { rows, start, remove, stop, update, clear: () => setRows([]) }
}

function stateLabel(row: Row, t: Translate) {
  switch (row.state) {
    case 'waiting': return t('upload.pending')
    case 'uploading': return t('upload.sending')
    case 'checking': return t('upload.checking')
    case 'retrying': return t('upload.retrying')
    case 'done': return t('common.done')
    case 'failed': return t('upload.failure')
    case 'skipped': return t('upload.skipped')
    case 'invalid': return t('upload.invalid')
  }
}

const action = 'rounded-md border border-[var(--brand-card-border)] px-3 py-2 hover:bg-[var(--brand-input-bg)] disabled:opacity-50'

export function UploadBatch({ batch, onReview, onMore, onViewLibrary }: {
  batch: ReturnType<typeof useUploadBatch>
  onReview: (id: number) => void
  onMore: () => void
  onViewLibrary: () => void
}) {
  const { t } = useTranslation()
  const { rows } = batch
  const uploaded = rows.filter(row => row.state === 'done').length
  const failed = rows.filter(row => row.state === 'failed').length
  const skipped = rows.filter(row => row.state === 'skipped' || row.state === 'invalid').length
  const running = uploaded + failed + skipped < rows.length
  const summary = t('upload.summary', { uploaded, failed, skipped })
  const bytes = new Intl.NumberFormat(t.locale, { style: 'unit', unit: 'byte', unitDisplay: 'long' })
  return <>
    <div className="text-sm" aria-live="polite" aria-atomic="false">
      {rows.map(row => <p className="sr-only" aria-atomic="true" key={row.id}>
        {row.file.name} — {stateLabel(row, t)} {row.reason} {!!row.data?.duplicate && t('upload.duplicate')}
      </p>)}
      {rows.length > 0 && !running && <p className="mb-4">{summary}</p>}
    </div>
    {rows.length > 0 && <section className="space-y-4 text-sm [overflow-wrap:anywhere]">
      {running && <div className="flex flex-wrap items-center justify-between gap-2">
        <p>{t('upload.leaving')}</p>
        <button className={action} onClick={batch.stop} disabled={!rows.some(row => row.state === 'waiting')}>{t('upload.stop')}</button>
      </div>}
      <ul aria-label={t('upload.heading')} className="divide-y divide-[var(--brand-card-border)] rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)]">
        {rows.map(row => <li key={row.id} className="flex flex-wrap items-center gap-3 p-3">
          <div className="min-w-0 flex-1 basis-44 space-y-1">
            <p tabIndex={0} title={row.file.name} className="truncate font-medium focus:whitespace-normal">{row.file.name}</p>
            <div className="flex flex-wrap gap-x-2 text-[var(--brand-text-secondary)]">
              <span>{row.file.size < 1024 ? bytes.format(row.file.size) : formatSize(row.file.size / 1048576)}</span>
              <span>{stateLabel(row, t)}</span>
              {!!row.data?.duplicate && <span>{t('upload.duplicate')}</span>}
            </div>
            {row.reason && <p>{row.reason}</p>}
            {row.state === 'uploading' && <ProgressBar size="md" value={row.progress} label={t('upload.file_progress', { name: row.file.name })} />}
          </div>
          {row.state === 'waiting' && <button className={action} onClick={() => batch.remove(row.id)} aria-label={t('upload.remove', { name: row.file.name })}>{t('common.remove')}</button>}
          {!running && row.state === 'done' && <button className={action} onClick={() => onReview(row.id)} aria-label={t('upload.review_file', { name: row.file.name })}>{t('upload.review')}</button>}
        </li>)}
      </ul>
      {!running && <div className="flex flex-wrap justify-end gap-3">
        <button className={action} onClick={onMore}>{t('upload.more')}</button>
        <button className="rounded-md bg-[var(--brand-primary)] px-4 py-2 text-[var(--brand-on-primary)]" onClick={onViewLibrary}>{t('upload.view')}</button>
      </div>}
    </section>}
  </>
}
