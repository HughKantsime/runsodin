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
  max_labels_per_request?: number
  id: string; name: string; spec: Layout; builtin: boolean; editable: boolean; org_id: number | null
}
export interface Designs {
  designs: Design[]; fields: string[]; shared_fields: string[]; can_share: boolean; org_id: number | null
}
function designCrud(subject: 'spool' | 'piece') {
  const base = subject === 'piece' ? '/serials/labels/designs' : '/spools/labels/designs'
  return {
    list: (orgId: number | null) => fetchAPI<Designs>(base + (orgId == null ? '' : '?org_id=' + orgId)),
    create: (name: string, spec: Layout, orgId: number | null) => fetchAPI<Design>(base, {
      method: 'POST', body: JSON.stringify({ name, spec, org_id: orgId }),
    }),
    update: (id: string, name: string, spec: Layout) => fetchAPI<Design>(`${base}/${id}`, {
      method: 'PUT', body: JSON.stringify({ name, spec }),
    }),
    remove: (id: string) => fetchAPI<void>(`${base}/${id}`, { method: 'DELETE' }),
  }
}
export const labelDesigns = {
  ...designCrud('spool'),
  preview: (spec: Layout, spool: number, scope: { orgId: number | null; shared: boolean }, signal: AbortSignal) =>
    fetchAPI<Blob>(`/spools/labels/preview?spool_id=${spool}${scope.shared ? '&shared=true' : ''}${scope.orgId == null ? '' : '&org_id=' + scope.orgId}`, {
      method: 'POST', body: JSON.stringify(spec), signal, quiet: true,
    }, 'blob'),
}
function renderPath(design: string, ids: number[], format: 'pdf' | 'png', page?: number, orgId?: number | null) {
  return `/spools/labels/render?design_id=${encodeURIComponent(design)}&spool_ids=${ids.join(',')}&format=${format}${page ? '&page=' + page : ''}${orgId == null ? '' : '&org_id=' + orgId}`
}

export function renderUrl(...args: Parameters<typeof renderPath>) {
  return '/api' + renderPath(...args)
}

export function renderLabelPage(design: string, ids: number[], page: number, orgId: number | null) {
  return fetchAPI<Blob>(renderPath(design, ids, 'png', page, orgId), { quiet: true }, 'blob')
}

export const pieceLabelDesigns = {
  ...designCrud('piece'),
  preview: (spec: Layout, serial: string, orgId: number | null, signal: AbortSignal) => {
    const query = new URLSearchParams()
    if (serial) query.set('serial', serial)
    if (orgId !== null) query.set('org_id', String(orgId))
    return fetchAPI<Blob>('/serials/labels/preview?' + query, {
      method: 'POST', body: JSON.stringify(spec), signal, quiet: true,
    }, 'blob')
  },
}

export interface SerialGroup { job_id: number; attempt: number; serials: string[] }

export function serialRenderPath(id: string, group: SerialGroup, format: 'pdf' | 'png', page?: number) {
  const query = new URLSearchParams({ design_id: id, job_id: String(group.job_id), attempt: String(group.attempt),
    serials: group.serials.join(','), format })
  if (page) query.set('page', String(page))
  return '/serials/labels/render?' + query
}

export function renderSerialPage(id: string, group: SerialGroup, page: number) {
  return fetchAPI<Blob>(serialRenderPath(id, group, 'png', page), { quiet: true }, 'blob')
}
