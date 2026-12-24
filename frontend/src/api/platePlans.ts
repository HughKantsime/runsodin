import type { PrintFile } from '../types'
import { downloadBlob, fetchAPI } from './client'

export interface Footprint {
  object: string
  name: string
  w: number
  d: number
  h: number
}

export interface PlanInput {
  name: string
  printer_id: number
  spacing_mm: number
  margin_mm: number
  items: { print_file_id: number; object: string; count: number }[]
}

export interface Plate {
  plate: number
  sliced_print_file_id: number | null
  placements: { key: string; copy: number; x: number; y: number; w: number; d: number; rotated: boolean }[]
}

export interface PlatePlan extends Omit<PlanInput, 'printer_id'> {
  printer_id: number | null
  printer_available: boolean
  id: string
  revision: number
  updated_at: string
  printer_model: string
  bed_x_mm: number
  bed_y_mm: number
  items: (PlanInput['items'][number] & Footprint & { available: boolean })[]
  layout: Plate[]
}

// The download name doubles as the slicer's automatic return address.
export function projectName(plan: PlatePlan, plate: number) {
  return `odin-plan-${plan.id.slice(0, 8)}-r${plan.revision}-plate-${plate}`
}

export const platePlans = {
  list: () => fetchAPI<PlatePlan[]>('/plate-plans'),
  get: (id: string) => fetchAPI<PlatePlan>(`/plate-plans/${encodeURIComponent(id)}`),
  files: (search: string, orgId: number | null) => fetchAPI<PrintFile[]>(
    '/print-files?limit=100&include_scheduled=true&q=' + encodeURIComponent(search) + (orgId == null ? '' : '&org_id=' + orgId)),
  footprints: (id: number) => fetchAPI<{ footprints: Footprint[]; reason: string | null }>(
    `/print-files/${id}/footprints`, { quiet: true }),
  save: (input: PlanInput, plan?: PlatePlan) => plan
    ? fetchAPI<PlatePlan>(`/plate-plans/${plan.id}`, {
      method: 'PUT', quiet: true, body: JSON.stringify({ ...input, expected_updated_at: plan.updated_at }),
    })
    : fetchAPI<PlatePlan>('/plate-plans', { method: 'POST', quiet: true, body: JSON.stringify(input) }),
  remove: (id: string) => fetchAPI<void>(`/plate-plans/${id}`, { method: 'DELETE', quiet: true }),
  tie: (plan: PlatePlan, n: number, fileId: number | null) =>
    fetchAPI<PlatePlan>(`/plate-plans/${plan.id}/plates/${n}/sliced`, {
      method: fileId === null ? 'DELETE' : 'POST', quiet: true,
      body: JSON.stringify({ expected_updated_at: plan.updated_at, print_file_id: fileId ?? undefined }),
    }),
  download: (plan: PlatePlan, n: number) =>
    downloadBlob(`/plate-plans/${plan.id}/plates/${n}/project.3mf`, projectName(plan, n) + '.3mf'),
}
