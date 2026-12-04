import type { SerialGroup } from './labelDesigns'
import { fetchAPI } from './client'

export interface SequenceDraft {
  name: string
  org_id: number | null
  scope_kind: 'all' | 'product' | 'model'
  scope_id: number | null
  prefix: string
  date_part: '' | 'YYYY' | 'YYYYMM' | 'YYYYMMDD'
  pad: number
  next_value: number
  reset: 'never' | 'yearly' | 'monthly' | 'daily'
  active: boolean
}
export type Sequence = SequenceDraft & { id: number }
type Changes = Partial<Omit<SequenceDraft, 'scope_kind' | 'scope_id' | 'org_id'>>
export const serialSequences = {
  list: (org: number) => fetchAPI<Sequence[]>(`/serial-sequences?org_id=${org}`),
  create: (draft: SequenceDraft) => fetchAPI<Sequence>('/serial-sequences', { method: 'POST', body: JSON.stringify(draft) }),
  edit: (id: number, changes: Changes) => fetchAPI<Sequence>(`/serial-sequences/${id}`, { method: 'PUT', body: JSON.stringify(changes) }),
  preview: (draft: SequenceDraft, id?: number) => fetchAPI<{ serials: string[] }>('/serial-sequences/preview' + (id ? `?sequence_id=${id}` : ''), { method: 'POST', body: JSON.stringify(draft) }),
  lookup: (serial: string, org?: number) => fetchAPI<PieceRecord>(`/serials/${encodeURIComponent(serial)}?details=true${org === undefined ? '' : '&org_id=' + org}`, { quiet: true }),
  orderReference: (value: number | string) => fetchAPI<{ id: number; order_number: string }>(
    `/orders/packing-reference?${typeof value === 'number' ? 'order_id' : 'order_number'}=${encodeURIComponent(value)}`, { quiet: true }),
  pack: (serial: string, order: number, org?: number) => fetchAPI<PackResult>(`/serials/${encodeURIComponent(serial)}/pack?${packParams(org)}`, {
    method: 'POST', body: JSON.stringify({ order_id: order }), quiet: true,
  }),
  unpack: (serial: string, org?: number, order?: number) => fetchAPI<void>(`/serials/${encodeURIComponent(serial)}/pack?${packParams(org, order)}`, { method: 'DELETE', quiet: true }),
  job: (id: number) => fetchAPI<SerialGroup>(`/jobs/${id}/serials`),
}

function packParams(org?: number, order?: number) {
  const params = new URLSearchParams()
  if (org !== undefined) params.set('org_id', String(org))
  if (order !== undefined) params.set('order_id', String(order))
  return params.toString()
}

export interface PackResult extends PieceRecord {
  packed: { order_id: number; order_number: string; order_item_id: number; packed_at: string }
  packed_count: number
  pieces_needed: number
  quantity: number
}

export interface PieceRecord {
  packed?: { order_id?: number; order_number?: string; packed?: boolean }
  serial: string; job_id: number; job_name: string; attempt: number; piece_index: number; piece_count: number
  product_id?: number; product_name?: string; model_id?: number; model_name?: string; order_id?: number; order_number?: string
}
