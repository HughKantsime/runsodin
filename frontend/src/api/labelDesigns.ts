import { fetchAPI } from './client'

export interface Sheet {
  paper: 'a4' | 'letter'
  rows: number
  columns: number
  margin_x: number
  margin_y: number
  gap_x: number
  gap_y: number
}

export interface Box { x: number; y: number; width: number; height: number }
export type Element = Box & (
  | { type: 'text'; template: string; font_size: number; bold: boolean; align: 'left' | 'center' | 'right' }
  | { type: 'qr'; payload: 'code' | 'page' }
  | { type: 'swatch' | 'line' }
)
export interface Layout {
  page: { width: number; height: number; sheet?: Sheet | null }
  elements: Element[]
}
export interface Design {
  id: string; name: string; spec: Layout; builtin: boolean; editable: boolean; org_id: number | null
}
export interface Designs {
  designs: Design[]; fields: string[]; shared_fields: string[]; can_share: boolean; org_id: number | null
}
export const labelDesigns = {
  list: () => fetchAPI<Designs>('/spools/labels/designs'),
  create: (name: string, spec: Layout, shared: boolean) => fetchAPI<Design>('/spools/labels/designs', {
    method: 'POST', body: JSON.stringify({ name, spec, shared }),
  }),
  update: (id: string, name: string, spec: Layout) => fetchAPI<Design>(`/spools/labels/designs/${id}`, {
    method: 'PUT', body: JSON.stringify({ name, spec }),
  }),
  remove: (id: string) => fetchAPI<void>(`/spools/labels/designs/${id}`, { method: 'DELETE' }),
  preview: (spec: Layout, spool: number, shared: boolean, signal: AbortSignal) =>
    fetchAPI<Blob>(`/spools/labels/preview?spool_id=${spool}&shared=${shared}`, {
      method: 'POST', body: JSON.stringify(spec), signal, quiet: true,
    }, 'blob'),
}
export function renderUrl(design: string, ids: number[], format: 'pdf' | 'png', page?: number) {
  return `/api/spools/labels/render?design_id=${encodeURIComponent(design)}&spool_ids=${ids.join(',')}&format=${format}${page ? '&page=' + page : ''}`
}
