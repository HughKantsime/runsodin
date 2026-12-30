import { RequestFallback } from '../i18n/requestError'
import { fetchAPI } from './client'
import type { Timelapse, TimelapseListParams, TimelapseList } from '../types'

export type TimelapseEditReceipt = {
  operation_id: string; phase: 'complete'; kind: 'trim' | 'speed'; result_tid: number;
  source_nonce: string; source_lifetime: string; result_nonce: string; result_lifetime: string;
  frame_count: number; duration_seconds: number; file_size_mb: number; completed_at: string;
  playback_available: boolean; playback_unavailable_reason: string | null;
}
export type RecordingFolder = { timelapse_id: number; folder: string; version: string }
export type TimelapseRecheckPage = {
  folders?: RecordingFolder[];
  results: ({ timelapse_id: number; status: 're-admitted'; changed: boolean } | { timelapse_id: number; status: 'refused'; reason: string })[];
  next_after_id: number | null;
}
export type TimelapseCaptureStatus = {
  enabled: boolean; capturing: boolean; print_job_id: number | null; started_at: string | null;
  frames_captured: number; last_frame_at: string | null; last_error: string | null;
  will_capture_external_prints: boolean;
}
function mediaVersion(etag?: string) { return etag ? `?version=${encodeURIComponent(etag)}` : '' }
function waitForMedia(seconds: number, signal?: AbortSignal) {
  return new Promise<void>(resolve => {
    if (signal?.aborted) return resolve()
    function finish() {
      clearTimeout(timer)
      signal?.removeEventListener('abort', finish)
      resolve()
    }
    const timer = setTimeout(finish, Math.min(seconds, 2) * 1000)
    signal?.addEventListener('abort', finish)
  })
}
// ============== Timelapses ==============
export const timelapses = {
  confirmFolder: async ({ timelapse_id, version }: RecordingFolder, signal: AbortSignal): Promise<void> => {
    const response = await fetch('/api/timelapses/confirm-folder', {
      method: 'POST', credentials: 'include', signal, headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ timelapse_id, version }),
    })
    if (response.status === 409) throw await timelapseError(response)
    if (!response.ok || (await response.json()).confirmed !== true) throw new Error()
  },
  recheckFacts: async (selection: { all_ready: true } | { timelapse_ids: number[] }, afterId = 0, signal?: AbortSignal): Promise<TimelapseRecheckPage> => {
    const response = await fetch(`/api/timelapses/recheck-facts?after_id=${afterId}`, { method: 'POST', credentials: 'include', signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(selection) })
    if (!response.ok) throw await timelapseError(response)
    return response.json()
  },
  list: (params: TimelapseListParams = {}): Promise<TimelapseList> => {
    const query = new URLSearchParams()
    if (params.printer_id) query.set('printer_id', String(params.printer_id))
    if (params.status) query.set('status', params.status)
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const qs = query.toString()
    return fetchAPI(`/timelapses${qs ? '?' + qs : ''}`)
  },
  captureStatus: async (printerId: number, signal?: AbortSignal): Promise<TimelapseCaptureStatus> => {
    const response = await fetch(`/api/printers/${printerId}/timelapse-status`, { credentials: 'include', signal })
    if (!response.ok) throw await timelapseError(response)
    return response.json()
  },
  videoUrl: (id: number): string => `/api/timelapses/${id}/video`,
  posterUrl: (id: number, etag?: string): string => `/api/timelapses/${id}/poster` + mediaVersion(etag),
  streamUrl: (id: number, etag?: string): string => `/api/timelapses/${id}/stream` + mediaVersion(etag),
  downloadUrl: (id: number, etag?: string): string => `/api/timelapses/${id}/download` + mediaVersion(etag),
  trim: (id: number, startSeconds: number, endSeconds: number, etag: string, operationId: string, signal?: AbortSignal): Promise<TimelapseEditReceipt> => timelapses.edit(id, 'trim', { start_seconds: startSeconds, end_seconds: endSeconds }, etag, operationId, signal),
  speed: (id: number, multiplier: number, etag: string, operationId: string, signal?: AbortSignal): Promise<TimelapseEditReceipt> => timelapses.edit(id, 'speed', { multiplier }, etag, operationId, signal),
  edit: async (id: number, kind: 'trim' | 'speed', body: Record<string, number>, etag: string, operationId: string, signal?: AbortSignal): Promise<TimelapseEditReceipt> => {
    const response = await fetch(`/api/timelapses/${id}/${kind}`, { method: 'POST', credentials: 'include', signal, headers: { 'Content-Type': 'application/json', 'If-Match': etag }, body: JSON.stringify({ ...body, operation_id: operationId }) })
    if (!response.ok) throw await timelapseError(response)
    const receipt: TimelapseEditReceipt = await response.json()
    if (receipt.operation_id !== operationId || receipt.phase !== 'complete') throw new RequestFallback(t => t('tl.completion_error'))
    return receipt
  },
  editReceipt: async (id: number, operationId: string, signal?: AbortSignal): Promise<TimelapseEditReceipt> => {
    const response = await fetch(`/api/timelapses/${id}/edits/${operationId}`, { credentials: 'include', signal })
    if (!response.ok) throw await timelapseError(response)
    const receipt: TimelapseEditReceipt = await response.json()
    if (receipt.operation_id !== operationId || receipt.phase !== 'complete') throw new RequestFallback(t => t('tl.previous'))
    return receipt
  },
  detail: async (id: number, signal?: AbortSignal): Promise<{ row: Timelapse; etag: string }> => {
    const response = await fetch(`/api/timelapses/${id}`, { credentials: 'include', signal })
    if (!response.ok) throw await timelapseError(response)
    const row: Timelapse = await response.json()
    const etag = response.headers.get('ETag') || ''
    if (row.id !== id || !/^"[A-Za-z0-9_-]{1,64}"$/.test(etag)) throw new RequestFallback(t => t('tl.unverified'))
    return { row, etag }
  },
  retryVideo: (id: number, signal?: AbortSignal): Promise<Timelapse> =>
    fetchAPI(`/timelapses/${id}/retry-video`, { method: 'POST', signal, quiet: true }),
  restore: async (id: number, etag: string, signal?: AbortSignal): Promise<void> => {
    const response = await fetch(`/api/timelapses/${id}/restore`, { method: 'POST', credentials: 'include', signal, headers: { 'If-Match': etag } })
    if (!response.ok) throw await timelapseError(response)
  },
  checkMedia: async (id: number, signal?: AbortSignal, etag?: string, kind: 'download' | 'stream' = 'download'): Promise<void> => {
    for (let attempt = 1; ; attempt++) {
      if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
      const response = await fetch(`/api/timelapses/${id}/${kind}` + mediaVersion(etag), { method: 'HEAD', credentials: 'include', signal })
      const archiveError = response.headers?.get('X-Archive-Error')
      if (archiveError === 'slow') throw new RequestFallback(t => t('tl.slow'), 'slow')
      if (archiveError === 'offline') throw new RequestFallback(t => t('tl.offline'), 'offline')
      if (archiveError === 'changed') throw new RequestFallback(t => t('tl.copy_changed'), 'changed')
      if (response.ok) return
      const retryAfter = response.headers?.get('Retry-After') || ''
      const seconds = Number(retryAfter)
      if (response.status !== 503 || !/^\d+$/.test(retryAfter) || seconds < 1 || seconds > 30) {
        throw new RequestFallback(t => t('tl.media_error', { status: response.status }), 'status')
      }
      if (attempt === 4) throw new RequestFallback(t => t('tl.busy'), 'busy')
      await waitForMedia(seconds, signal)
    }
  },
  leftovers: (offset = 0): Promise<{ leftovers: (NonNullable<Timelapse['leftovers']>[number] & {
    id: string; timelapse_id: number | null; actor_id: number | null; created_at: string; state: string
  })[] }> => fetchAPI(`/timelapses/leftovers?offset=${offset}`),
  release: async (id: number, etag: string, signal?: AbortSignal): Promise<NonNullable<Timelapse['leftovers']>> => {
    if (!/^"[A-Za-z0-9_-]{1,64}"$/.test(etag)) throw new RequestFallback(t => t('tl.refresh_release'))
    const response = await fetch(`/api/timelapses/${id}?release=true`, { method: 'DELETE', credentials: 'include', headers: { 'If-Match': etag }, signal })
    if (!response.ok) throw await timelapseError(response)
    if (response.status === 204) return []
    const body = await response.json()
    if (response.status !== 200 || !Array.isArray(body.leftovers)) throw new RequestFallback(t => t('tl.release_unconfirmed'))
    return body.leftovers
  },
  delete: async (id: number, etag: string, signal?: AbortSignal): Promise<void> => {
    if (!/^"[A-Za-z0-9_-]{1,64}"$/.test(etag)) throw new RequestFallback(t => t('tl.exact_required'))
    const response = await fetch(`/api/timelapses/${id}`, { method: 'DELETE', credentials: 'include', headers: { 'If-Match': etag }, signal })
    if (!response.ok) throw await timelapseError(response)
    if (response.status !== 204) throw new RequestFallback(t => t('tl.retirement_unconfirmed'))
  },
}

async function timelapseError(response: Response) {
  const body = await response.json().catch(() => ({}))
  const message = body?.detail?.message || body?.detail
  const error = message ? new Error(message) : new RequestFallback(t => t('tl.refused', { status: response.status }))
  return Object.assign(error, {
    status: response.status,
    code: body?.error?.code,
    detail: typeof message === 'string' ? message : undefined,
  })
}
