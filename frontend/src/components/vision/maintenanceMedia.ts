import { RequestFallback } from '../../i18n/requestError'
import type { User } from '../../types'
export function maintenanceAudience(user: User | null | undefined) {
  return user && Number.isInteger(user.id) && user.id > 0 && user.role === 'admin' && user.group_id === null ? JSON.stringify([user.id, user.username, user.role, user.group_id]) : ''
}
export const MiB = 1024 * 1024
export class ImageBudget {
  encoded = 0; decoded = 0; working = 0
  private entries = new Set<ReturnType<ImageBudget['reserve']>>()
  reserve(owner: string, selected: boolean, evict: () => void) {
    const fits = () => this.encoded + 8 * MiB <= 32 * MiB && this.decoded + 64 * MiB <= 128 * MiB && this.working + 24 * MiB <= 48 * MiB
    if (!fits()) for (const old of [...this.entries]) { if (!old.selected && old.ready) { old.release(); old.evict(); if (fits()) break } }
    if (!fits()) throw new RequestFallback(t => t('vis.image_budget_exhausted_close_a_preview_or'))
    const controller = new AbortController()
    const entry = { owner, selected, evict, ready: false, encoded: 8 * MiB, decoded: 64 * MiB, working: 24 * MiB, url: '', controller,
      touch: () => { if (this.entries.has(entry)) { this.entries.delete(entry); this.entries.add(entry) } },
      release: () => { if (!this.entries.delete(entry)) return; controller.abort(); this.encoded -= entry.encoded; this.decoded -= entry.decoded; this.working -= entry.working; if (entry.url) URL.revokeObjectURL(entry.url) },
      dimensions: (bytes: number, pixels: number) => { if (!this.entries.has(entry)) throw new RequestFallback(t => t('vis.preview_retired')); this.encoded += bytes - entry.encoded; entry.encoded = bytes; this.decoded += pixels * 4 - entry.decoded; entry.decoded = pixels * 4 },
      publish: (url: string) => { if (!this.entries.has(entry)) { URL.revokeObjectURL(url); throw new RequestFallback(t => t('vis.preview_retired')) }; entry.url = url; entry.ready = true; this.working -= entry.working; entry.working = 0 },
    }
    this.encoded += entry.encoded; this.decoded += entry.decoded; this.working += entry.working; this.entries.add(entry)
    return entry
  }
  clear(owner: string) { for (const entry of [...this.entries]) if (entry.owner === owner) { entry.release(); entry.evict() } }
}
export const imageBudget = new ImageBudget()
export async function boundedBytes(response: Response, max: number, controller: AbortController) {
  if (!response.ok) throw new RequestFallback(t => t('vis.refused', { status: response.status }))
  const declared = response.headers.get('content-length')
  if (declared && (!/^\d+$/.test(declared) || Number(declared) > max)) { controller.abort(); throw new RequestFallback(t => t('vis.response_exceeds_the_size_limit')) }
  if (!response.body) throw new RequestFallback(t => t('vis.bounded_streaming_is_unavailable'))
  const reader = response.body.getReader(); const chunks: Uint8Array[] = []; let size = 0
  const abort = () => { void reader.cancel().catch(() => {}) }; controller.signal.addEventListener('abort', abort)
  try {
    while (true) { if (controller.signal.aborted) throw new RequestFallback(t => t('vis.request_cancelled')); const { value, done } = await reader.read(); if (done) break; size += value.byteLength; if (size > max) { controller.abort(); throw new RequestFallback(t => t('vis.response_exceeds_the_size_limit')) }; chunks.push(value) }
    if (controller.signal.aborted) throw new RequestFallback(t => t('vis.request_cancelled'))
    const bytes = new Uint8Array(size); let offset = 0; for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length }; return bytes
  } finally { controller.signal.removeEventListener('abort', abort); await reader.cancel().catch(() => {}); reader.releaseLock() }
}
export function jpegDimensions(bytes: Uint8Array) {
  if (bytes.length < 4 || bytes[0] !== 255 || bytes[1] !== 216 || bytes[bytes.length - 2] !== 255 || bytes[bytes.length - 1] !== 217) throw new RequestFallback(t => t('vis.invalid_jpeg'))
  let cursor = 2; let result: { width: number; height: number } | undefined
  while (cursor < bytes.length - 2) {
    if (bytes[cursor++] !== 255) throw new RequestFallback(t => t('vis.invalid_jpeg_header'))
    while (bytes[cursor] === 255) cursor++
    const marker = bytes[cursor++]; if (marker === 218) { if (!result) throw new RequestFallback(t => t('vis.missing_jpeg_dimensions')); return result }
    if (cursor + 2 > bytes.length) throw new RequestFallback(t => t('vis.truncated_jpeg'))
    const size = bytes[cursor] * 256 + bytes[cursor + 1]
    if (size < 2 || cursor + size > bytes.length) throw new RequestFallback(t => t('vis.truncated_jpeg'))
    if (marker === 225 && String.fromCharCode(...bytes.slice(cursor + 2, cursor + 6)) === 'Exif') throw new RequestFallback(t => t('vis.unsupported_jpeg_orientation'))
    if ([192, 193, 194, 195, 197, 198, 199, 201, 202, 203, 205, 206, 207].includes(marker)) {
      if (result || size < 8) throw new RequestFallback(t => t('vis.invalid_jpeg_dimensions'))
      const height = bytes[cursor + 3] * 256 + bytes[cursor + 4], width = bytes[cursor + 5] * 256 + bytes[cursor + 6]
      if (!width || !height || width > 4096 || height > 4096 || width * height > 4096 ** 2) throw new RequestFallback(t => t('vis.jpeg_dimensions_exceed_the_limit'))
      result = { width, height }
    }
    cursor += size
  }
  throw new RequestFallback(t => t('vis.invalid_jpeg_header'))
}
export type Preview = { url: string; digest: string; width: number; height: number }
export async function preview(path: string, lease: ReturnType<ImageBudget['reserve']>, current = () => true): Promise<Preview> {
  // <printer>/<frame> for detections, <printer>/training/<frame> for collected samples.
  if (!/^[1-9][0-9]*\/(?:training\/)?[A-Za-z0-9_-][A-Za-z0-9_.-]{0,199}$/.test(path)) throw new RequestFallback(t => t('vis.invalid_frame_path'))
  const timer = setTimeout(() => lease.controller.abort(), 10_000)
  try {
    if (!globalThis.crypto?.subtle) {
      lease.release()
      throw new RequestFallback(t => t('vis.secure_image_verification_is_unavailable_open_odin'))
    }
    if (!current()) throw new RequestFallback(t => t('vis.preview_audience_changed'))
    const response = await fetch('/api/vision/frames/' + path, { credentials: 'include', signal: lease.controller.signal })
    if (response.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'image/jpeg') throw new RequestFallback(t => t('vis.expected_a_jpeg_preview'))
    const bytes = await boundedBytes(response, 8 * MiB, lease.controller)
    const dimensions = jpegDimensions(bytes); lease.dimensions(bytes.length, dimensions.width * dimensions.height)
    const digest = [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(value => value.toString(16).padStart(2, '0')).join('')
    if (lease.controller.signal.aborted || !current()) throw new RequestFallback(t => t('vis.preview_cancelled'))
    const url = URL.createObjectURL(new Blob([bytes], { type: 'image/jpeg' })); lease.publish(url)
    return { url, digest, ...dimensions }
  } finally { clearTimeout(timer) }
}
