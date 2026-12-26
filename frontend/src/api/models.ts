import { RequestFallback } from '../i18n/requestError'
import { fetchAPI } from './client'
import type { FilamentType } from '../types'

const API_BASE = '/api'

// ---- Model types (defined here to avoid circular deps with job types) ----

export interface ModelScheduleOptions {
  quick_print?: boolean;
  ams_mapping?: import("../types/archive").AmsMapping;
  hold?: boolean;
  quantity?: number;
  priority?: number;
  due_date?: string | null;
  notes?: string | null;
  plate_index?: number | null;
  print_file_id?: number | null;
  payload_sha256?: string | null;
}

export interface ColorRequirement {
  color: string;
  grams: number;
  filament_type?: FilamentType;
}

export interface Model {
  id: number;
  name: string;
  build_time_hours: number | null;
  default_filament_type: FilamentType | null;
  color_requirements: Record<string, ColorRequirement> | null;
  category: string | null;
  thumbnail_url: string | null;
  thumbnail_b64: string | null;
  notes: string | null;
  cost_per_item: number | null;
  units_per_bed: number | null;
  quantity_per_bed: number | null;
  markup_percent: number | null;
  is_favorite: boolean;
  created_at: string;
  updated_at: string;
  required_colors: string[];
  total_filament_grams: number;
  time_per_item: number | null;
  filament_per_item: number | null;
  value_per_bed: number | null;
  value_per_hour: number | null;
}

export interface ModelCreate {
  name: string;
  build_time_hours?: number;
  default_filament_type?: FilamentType;
  color_requirements?: Record<string, ColorRequirement>;
  category?: string;
  thumbnail_url?: string;
  thumbnail_b64?: string;
  notes?: string;
  cost_per_item?: number;
  units_per_bed?: number;
  quantity_per_bed?: number;
  markup_percent?: number;
  is_favorite?: boolean;
}

export interface ModelUpdate {
  name?: string;
  build_time_hours?: number;
  default_filament_type?: FilamentType;
  color_requirements?: Record<string, ColorRequirement>;
  category?: string;
  thumbnail_url?: string;
  notes?: string;
  cost_per_item?: number;
  units_per_bed?: number;
  quantity_per_bed?: number;
  markup_percent?: number;
  is_favorite?: boolean;
}

// The caller's printers a print file runs on, counted by the server with the scheduler's checks.
export interface PrinterFit {
  count: number;
  printers: { id: number; name: string }[];
  sliced_for: string | null;
  nozzle_mismatches?: { id: number; name: string; reason: 'nozzle_mismatch'; required: string; installed: string }[];
}

// What a print file says about how it was sliced; a fact the file does not state is null.
export interface FileFacts {
  nozzle_diameter: number | null;
  layer_height: number | null;
  plate_type: string | null;
  supports: boolean | null;
  filament_colors: string[];
}

export interface ModelVariant {
  file_facts?: FileFacts | null;
  bed_x_mm: number | null;
  bed_y_mm: number | null;
  plate_count: number;
  filename: string;
  printer_model: string;
  id: number;
  model_id: number;
  name: string;
  [key: string]: unknown;
}

export interface ModelRevision {
  id: number;
  model_id: number;
  revision_number: number;
  changelog: string;
  created_at: string;
  [key: string]: unknown;
}

export interface ModelCostResult {
  filament_cost: number;
  energy_cost: number;
  labor_cost: number;
  total_cost: number;
  suggested_price: number;
  [key: string]: unknown;
}

// Server-side library search (GET /models-with-pricing query parameters).
export interface ModelLibraryFilters {
  q?: string;
  material?: string;
  printer_model?: string;
  plates_min?: number;
  plates_max?: number;
  printed_on_printer?: number;
}

export interface ModelWithPricing extends Model {
  job_statistics: { completed_job_count: number; actual_print_hours: number; unknown_timing_job_count: number } | null;
  suggested_price?: number;
  estimated_cost?: number;
  printer_fit?: PrinterFit | null;
  file_facts?: FileFacts | null;
}

// ---- Slicer Profile types ----

export interface SlicerProfile {
  description: string | null;
  tags: string | null;
  last_applied_at: string | null;
  id: number;
  name: string;
  slicer: string;
  category: string | null;
  printer_id: number | null;
  filament_type: string | null;
  settings: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  [key: string]: unknown;
}

export interface SlicerProfileCreate {
  name: string;
  slicer: string;
  category?: string;
  printer_id?: number;
  filament_type?: string;
  settings?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface ProfileListParams {
  printer_model?: string;
  slicer?: string;
  category?: string;
  printer_id?: number | string;
  filament_type?: string;
  search?: string;
  page?: number;
}

export const models = {
  getVariants: (id: number): Promise<{ model_id: number; model_name: string; printer_fit?: PrinterFit | null; variants: ModelVariant[] }> => fetchAPI(`/models/${id}/variants`),
  deleteVariant: (modelId: number, variantId: number): Promise<void> => fetchAPI(`/models/${modelId}/variants/${variantId}`, { method: 'DELETE' }),
  list: (orgId: number | null = null, limit?: number): Promise<Model[]> => {
    const query = new URLSearchParams()
    if (orgId != null && typeof orgId !== 'object') query.set('org_id', String(orgId))
    if (limit != null) query.set('limit', String(limit))
    const qs = query.toString()
    return fetchAPI('/models' + (qs ? '?' + qs : ''))
  },
  listWithPricing: (category?: string | null, orgId: number | null = null, filters: ModelLibraryFilters = {}): Promise<ModelWithPricing[]> => {
    const query = new URLSearchParams()
    if (category) query.set('category', category)
    if (orgId != null) query.set('org_id', String(orgId))
    for (const [key, value] of Object.entries(filters)) if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
    const qs = query.toString()
    return fetchAPI('/models-with-pricing' + (qs ? '?' + qs : ''))
  },
  get: (id: number): Promise<Model> => fetchAPI('/models/' + id),
  create: (data: ModelCreate): Promise<Model> => fetchAPI('/models', { method: 'POST', body: JSON.stringify(data) }),
  update: (id: number, data: ModelUpdate): Promise<Model> => fetchAPI('/models/' + id, { method: 'PATCH', body: JSON.stringify(data) }),
  delete: (id: number): Promise<void> => fetchAPI('/models/' + id, { method: 'DELETE' }),
  plates: (id: number): Promise<{ target_printer_id?: number | null; plates: { plate_index: number; is_sliced: boolean; print_time_seconds: number | null; filament_grams: number | null }[] }> => fetchAPI('/models/' + id + '/plates'),
  scheduleOptions: (id: number): Promise<{ print_file_id: number | null; payload_sha256: string | null; plate_indices: number[] }> => fetchAPI('/models/' + id + '/schedule-options'),
  schedule: (id: number, printerId?: number, options?: ModelScheduleOptions): Promise<{ job_id: number; status: 'pending' | 'scheduled' | 'submitted'; printer_id?: number; printer_name?: string; waiting_reason?: string; waiting_details?: { reason: 'printer_offline_long'; hours: number }; also_scheduled?: number }> => fetchAPI('/models/' + id + '/schedule' + (printerId ? '?printer_id=' + printerId : ''), { method: 'POST', ...(options ? { body: JSON.stringify(options) } : {}) }),
}

// Model Versioning
export const modelRevisions = {
  list: (modelId: number): Promise<ModelRevision[]> => fetchAPI(`/models/${modelId}/revisions`),
  create: async (modelId: number, changelog: string, file?: File): Promise<ModelRevision> => {
    const formData = new FormData()
    formData.append('changelog', changelog)
    if (file) formData.append('file', file)
    const res = await fetch(`${API_BASE}/models/${modelId}/revisions`, {
      method: 'POST',
      credentials: 'include',
      body: formData,
    })
    if (!res.ok) throw new RequestFallback(t => t('library.revision_failed'))
    return res.json()
  },
  revert: (modelId: number, revNumber: number): Promise<{ revision_number: number; reverted_from: number }> => fetchAPI(`/models/${modelId}/revisions/${revNumber}/revert`, { method: 'POST' }),
}

// Model Cost Calculator
export const modelCost = {
  calculate: (modelId: number): Promise<ModelCostResult> => fetchAPI(`/models/${modelId}/cost`),
}

// ============== Profiles ==============
export interface ProfileRevision {
  id: number;
  profile_id: number;
  revision_number: number;
  changelog: string | null;
  created_by: number | null;
  created_at: string;
  raw_content?: string;
}

export const profilesApi = {
  revisions: (id: number): Promise<ProfileRevision[]> => fetchAPI(`/profiles/${id}/revisions`),
  createRevision: (id: number, rawContent: string, changelog: string): Promise<ProfileRevision> => fetchAPI(`/profiles/${id}/revisions`, {method:'POST',body:JSON.stringify({raw_content:rawContent,changelog})}),
  revertRevision: (id: number, revision: number): Promise<ProfileRevision> => fetchAPI(`/profiles/${id}/revert/${revision}`, {method:'POST'}),
  diffRevisions: (id: number, from: number, to: number): Promise<{diff:string}> => fetchAPI(`/profiles/${id}/diff?from_revision=${from}&to_revision=${to}`),

  list: (params: ProfileListParams = {}): Promise<{ profiles: SlicerProfile[]; total: number }> => {
    const q = new URLSearchParams()
    if (params.slicer) q.set('slicer', params.slicer)
    if (params.category) q.set('category', params.category)
    if (params.printer_id) q.set('printer_id', String(params.printer_id))
    if (params.printer_model) q.set('printer_model', params.printer_model)
    if (params.filament_type) q.set('filament_type', params.filament_type)
    if (params.search) q.set('search', params.search)
    if (params.page) q.set('page', String(params.page))
    const qs = q.toString()
    return fetchAPI(`/profiles${qs ? '?' + qs : ''}`)
  },
  get: (id: number): Promise<SlicerProfile> => fetchAPI(`/profiles/${id}`),
  create: (data: SlicerProfileCreate): Promise<SlicerProfile> => fetchAPI('/profiles', { method: 'POST', body: JSON.stringify(data) }),
  update: (id: number, data: Partial<SlicerProfileCreate>): Promise<SlicerProfile> => fetchAPI(`/profiles/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  delete: (id: number): Promise<void> => fetchAPI(`/profiles/${id}`, { method: 'DELETE' }),
  exportUrl: (id: number): string => `/api/profiles/${id}/export`,
  apply: (id: number, printerId: number): Promise<{ applied: boolean; outcome: string; commands_sent: number; commands_failed: number }> => fetchAPI(`/profiles/${id}/apply`, {
    method: 'POST', body: JSON.stringify({ printer_id: printerId }),
  }),
  import: async (file: File): Promise<{ imported: number; ids: number[] }> => {
    const formData = new FormData()
    formData.append('file', file)
    const res = await fetch('/api/profiles/import', { method: 'POST', body: formData, credentials: 'include' })
    if (!res.ok) {
      const err = await res.json().catch(() => ({}))
      throw err.detail ? new Error(err.detail) : new RequestFallback(t => t('library.import_failed'))
    }
    return res.json()
  },
}
