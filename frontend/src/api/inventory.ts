import { downloadBlob, fetchAPI } from './client'
import type {
  Spool,
  SpoolTag,
  LastTagScanResponse,
  TagScanResult,
  TagSource,
  CreateFromTagChoices,
  PurchaseEvidence,
  SpoolCreate,
  SpoolLookup,
  SpoolListFilters,
  SpoolUseRequest,
  SpoolDryingRecord,
  Filament,
  FilamentCreate,
  Consumable,
  ConsumableCreate,
  ConsumableUpdate,
  ConsumableAdjust,
  CustomFieldEntity,
  CustomFieldValues,
  CustomFieldDefinition,
  CustomFieldCreate,
  CustomFieldUpdate,
} from '../types'

// QR code spool scanning + full CRUD
export interface SpoolmanLinkConflict { spoolman_spool_id: number; spools: { id: number | null; qr_code: string | null; org_id: number | null; label: string }[] }

export interface SpoolmanImportFilament {
  custom_fields: CustomFieldValues
  key: string
  spoolman_filament_id: number | null
  brand: string
  name: string
  material: string
  color_hex: string | null
  density_g_cm3: number | null
  diameter_mm: number | null
  net_weight_g: number | null
  empty_spool_weight_g: number | null
  nozzle_temp_min_c: number | null
  nozzle_temp_max_c: number | null
  bed_temp_min_c: number | null
  bed_temp_max_c: number | null
  article_number: string | null
  multi_color_hexes: string[] | null
  multi_color_direction: string | null
}

export interface SpoolmanImportNewRow {
  custom_fields: CustomFieldValues
  spoolman_spool_id: number
  brand: string
  name: string
  material: string
  color_hex: string | null
  initial_weight_g: number
  remaining_weight_g: number
  spool_weight_g: number
  archived: boolean
  storage_location: string | null
  lot_number: string | null
  price: number | null
  notes: string | null
  filament_action: 'existing' | 'create'
  existing_filament_id: number | null
  filament_label: string
  filament_create_key: string | null
  ignored_values: number
}

export interface SpoolmanImportLinkedRow {
  spoolman_spool_id: number
  odin_spool_id: number
  odin_qr_code: string | null
  brand: string | null
  name: string | null
  material: string | null
  color_hex: string | null
  remaining_weight_g: number | null
}

export interface SpoolmanImportSkippedRow {
  spoolman_spool_id: number | null
  brand: string | null
  name: string | null
  material: string | null
  reason_code: string
  reason: string
}

interface SpoolmanCustomFieldSummary {
  spoolman_key: string
  odin_key: string | null
  label: string | null
  status: 'mapped' | 'unmapped'
  rows: number
  usable: number
  not_usable: number
}

export interface SpoolmanImportPreview {
  custom_fields: { spool: SpoolmanCustomFieldSummary[]; filament: SpoolmanCustomFieldSummary[]; truncated: boolean }
  snapshot: string
  include_archived: boolean
  totals: {
    custom_values: number
    new: number
    linked: number
    linked_elsewhere: number
    skipped: number
    filaments_to_create: number
    ignored_values: number
  }
  new: SpoolmanImportNewRow[]
  linked: SpoolmanImportLinkedRow[]
  skipped: SpoolmanImportSkippedRow[]
  filaments_to_create: SpoolmanImportFilament[]
  ignored_values: number
}

export interface SpoolmanImportResult {
  custom_values: number
  created_spools: number
  created_filaments: number
  skipped: number
  linked: number
  linked_elsewhere: number
  ignored_values: number
  spool_ids: number[]
  filament_ids: number[]
}

export type DeliveryAction = 'retry' | 'send_again' | 'mark_sent' | 'set_aside'
export type DeliverySpool = number | 'unassigned'

export interface SpoolmanDelivery {
  id: string
  spoolman_spool_id: number
  grams_used: number
  created_at: string | null
  state: 'pending' | 'in_flight' | 'sent' | 'failed' | 'outcome_unknown' | 'set_aside'
  different_server: boolean
  same_server: boolean
  reason: string | null
  attempts: number
  legacy: boolean
  legacy_hold: boolean
  waiting: boolean
  upstream_used_before: number | null
}

export const spoolman = {
  deliverySummary: (): Promise<{ count: number | null; spools: Record<number, number>; can_review_unassigned: boolean }> =>
    fetchAPI('/spoolman/deliveries'),
  deliveries: (spoolId: DeliverySpool): Promise<{
    rows: SpoolmanDelivery[]; current_used: number | null; linked_id: number | null; can_act: boolean; server_configured: boolean
  }> => fetchAPI(`/spoolman/deliveries/${spoolId}`),
  decide: (spoolId: DeliverySpool, row: SpoolmanDelivery, action: DeliveryAction) =>
    fetchAPI(`/spoolman/deliveries/${spoolId}/${row.id}`, {
      method: 'POST', body: JSON.stringify({ action, attempts: row.attempts, state: row.state }),
    }),
  previewImport: (options: { include_archived?: boolean } = {}): Promise<SpoolmanImportPreview> =>
    fetchAPI('/spoolman/import/preview', { method: 'POST', body: JSON.stringify(options) }),
  confirmImport: (data: { snapshot: string; spool_ids?: number[]; include_archived?: boolean; custom_fields?: boolean }): Promise<SpoolmanImportResult> =>
    fetchAPI('/spoolman/import', { method: 'POST', body: JSON.stringify(data) }),
}

export interface DemandRow {
  material: string
  color: string
  color_name: string
  stock_g: number
  queued_g: number
  queued_jobs: number
  owed_g: number
  owed_plates: number
  demand_g: number
  after_g: number
  short: boolean
  shortfall_g: number
  threshold_g: number
  below_threshold_after: boolean
  used_30d_g: number
  daily_use_g: number | null
  rate_basis: 'not_enough_history' | `last_${number}_days`
  rate_days: number
  days_left: number | null
  run_out_on: string | null
  roll_g: number
  buy_rolls: number
  first_short_job: { job_id: number; name: string; scheduled_start: string | null } | null
}
export interface DemandPlan {
  generated_at: string
  farm_timezone: string
  rate_window_days: number
  includes_orders: boolean
  rows: DemandRow[]
  unknown: { kind: 'job' | 'order_component' | 'order'; id: number; name: string; reason: string }[]
  notes: string[]
}

export interface ReorderRow { material: string; color: string; color_name?: string; sealed_rolls: number; sealed_g: number; open_g: number; total_g: number; threshold_g: number; reorder: boolean; shortfall_g: number }
export interface ReceiveRolls { filament_id?: number; brand?: string; product_line?: string; material?: string; color_name?: string; color_hex?: string; quantity: number; initial_weight_g: number; spool_weight_g?: number; storage_location: string; sealed: boolean; vendor?: string; note?: string }
export interface RfidRoll { spool_id: number; tray_uuid: string | null; color_name: string | null; filament_name: string; outcome: 'bound' | 'created' | 'identified' | 'merged'; printer_id: number | null; slot: number | null; found_at: string; possible_duplicate: boolean; possible_duplicate_spool_ids?: number[]; possible_opened_spool_ids?: number[]; bound_event_id?: number | null; org_write_allowed?: boolean; checked: boolean }
export type InventoryExportFormat = 'csv' | 'json'
export interface FilamentListFilters { material?: string; custom?: Record<string, string | string[]> }

function appendCustom(params: URLSearchParams, custom?: Record<string, string | string[]>) {
  for (const [key, value] of Object.entries(custom ?? {})) {
    if (Array.isArray(value)) {
      for (const item of value) {
        if (item !== '') params.append(`custom.${key}`, item)
      }
    } else if (value !== '') {
      params.append(`custom.${key}`, value)
    }
  }
}

function filamentParams(filters: FilamentListFilters) {
  const params = new URLSearchParams()
  // An empty material is a real filter: it selects filaments with no material set.
  if (filters.material != null) params.append('material', filters.material)
  appendCustom(params, filters.custom)
  return params
}

function spoolParams(filters: SpoolListFilters) {
  const params = new URLSearchParams()
  if (filters.status) params.append('status', filters.status)
  if (filters.printer_id) params.append('printer_id', String(filters.printer_id))
  if (filters.org_id != null) params.append('org_id', String(filters.org_id))
  if (filters.tag) params.append('tag', filters.tag)
  appendCustom(params, filters.custom)
  for (const key of ['q', 'sort', 'material', 'brand', 'storage_location', 'lot_number', 'sealed', 'low_stock', 'color', 'color_distance'] as const) {
    const value = filters[key]
    if (value != null) {
      for (const item of Array.isArray(value) ? value : [value]) params.append(key, item)
    }
  }
  return params
}

export interface SpoolHistoryRow {
  id: string
  at: string | null
  kind: string
  grams: number | null
  balance_g: number | null
  before_g?: number | null
  after_g?: number | null
  reason?: string | null
  job_id: number | null
  job_name: string | null
  printer_id: number | null
  printer_name: string | null
  actor: string | null
}

export const spools = {
  history: (id: number, cursor: string | null): Promise<{ rows: SpoolHistoryRow[]; next_cursor: string | null }> =>
    fetchAPI(`/spools/${id}/history` + (cursor ? `?cursor=${encodeURIComponent(cursor)}` : '')),
  groups: (by: string, filters: SpoolListFilters): Promise<{ key: string | null; count: number }[]> =>
    fetchAPI(`/spools/groups?by=${encodeURIComponent(by)}&${spoolParams(filters)}`),
  locations: (org_id?: number): Promise<{ name: string; count: number }[]> =>
    fetchAPI(`/spools/locations?${spoolParams({ org_id })}`),
  setSealed: (id: number, sealed: boolean): Promise<{ sealed: boolean }> =>
    fetchAPI(`/spools/${id}/seal`, { method: sealed ? 'POST' : 'DELETE' }),
  undoRfidBinding: (spoolId: number, boundEventId: number) => fetchAPI(`/spools/rfid-onboarding/${spoolId}/undo-binding`, { method: 'POST', body: JSON.stringify({ bound_event_id: boundEventId }) }),
  mergeRfidRoll: (spoolId: number, sealedSpoolId: number): Promise<{ spool_id: number; archived_spool_id: number }> => fetchAPI(`/spools/rfid-onboarding/${spoolId}/merge`, { method: 'POST', body: JSON.stringify({ sealed_spool_id: sealedSpoolId }) }),
  rfidOnboarding: (orgId?: number | null): Promise<RfidRoll[]> => fetchAPI('/spools/rfid-onboarding' + (orgId != null ? `?org_id=${orgId}` : '')),
  receiveBulk: (data: { import_id: string; rows: ReceiveRolls[] }): Promise<{ import_id: string; spools: { id: number; qr_code: string }[] }> => fetchAPI('/spools/receive/bulk', { method: 'POST', body: JSON.stringify(data) }),
  demand: (orgId?: number | null): Promise<DemandPlan> => fetchAPI('/spools/demand' + (orgId != null ? `?org_id=${orgId}` : '')),
  reorder: (orgId?: number | null): Promise<ReorderRow[]> => fetchAPI('/spools/reorder' + (orgId != null ? `?org_id=${orgId}` : '')),
  setReorderPolicy: (data: { material: string; color: string; threshold_g: number }): Promise<unknown> => fetchAPI('/spools/reorder-policy', { method: 'PUT', body: JSON.stringify(data) }),
  receive: (data: ReceiveRolls): Promise<{ spools: { id: number; qr_code: string }[] }> => fetchAPI('/spools/receive', { method: 'POST', body: JSON.stringify(data) }),
  /** Admin-only: Spoolman spools linked to more than one ODIN spool (403 for other roles). */
  linkConflicts: (): Promise<SpoolmanLinkConflict[]> => fetchAPI('/spools/spoolman-link-conflicts'),
  list: (filters: SpoolListFilters = {}): Promise<Spool[]> => {
    return fetchAPI(`/spools?${spoolParams(filters)}`)
  },
  /** Downloads the spools the same filters list; a refusal rejects with the server's reason. */
  exportList: (filters: SpoolListFilters, format: InventoryExportFormat): Promise<void> => {
    const params = spoolParams(filters)
    params.set('format', format)
    return downloadBlob(`/spools/export?${params}`, `spools_export.${format}`)
  },
  purchaseEvidence: (id: number): Promise<PurchaseEvidence> => fetchAPI(`/spools/${id}/purchase-evidence`),
  get: (id: number): Promise<Spool> => fetchAPI(`/spools/${id}`),
  create: (data: SpoolCreate): Promise<Spool> => fetchAPI('/spools', { method: 'POST', body: JSON.stringify(data) }),
  update: ({ id, if_unloaded, ...data }: { id: number } & Record<string, unknown>): Promise<Spool> => fetchAPI(`/spools/${id}${if_unloaded ? "?if_unloaded=true" : ""}`, { method: 'PATCH', body: JSON.stringify(data) }),
  load: ({ id, printer_id, slot_number }: { id: number; printer_id: number; slot_number: number }): Promise<Spool> => fetchAPI(`/spools/${id}/load`, {
    method: 'POST', body: JSON.stringify({ printer_id, slot_number }),
  }),
  unload: ({ id, storage_location }: { id: number; storage_location?: string }): Promise<Spool> => fetchAPI(`/spools/${id}/unload?storage_location=${storage_location || ''}`, { method: 'POST' }),
  use: ({ id, weight_used_g, length_mm, notes }: SpoolUseRequest): Promise<Spool> => fetchAPI(`/spools/${id}/use`, {
    method: 'POST',
    body: JSON.stringify(length_mm !== undefined ? { length_mm, notes } : { weight_used_g, notes }),
  }),
  archive: (id: number): Promise<void> => fetchAPI(`/spools/${id}`, { method: 'DELETE' }),
  lookup: (qrCode: string): Promise<SpoolLookup> => fetchAPI(`/spools/lookup/${qrCode}`),
  lookupByTag: (uid: string): Promise<SpoolLookup> => fetchAPI(`/spools/lookup-tag/${encodeURIComponent(uid)}`),
  listTags: (id: number): Promise<SpoolTag[]> => fetchAPI(`/spools/${id}/tags`),
  linkTag: (id: number, data: { uid: string; label?: string | null }): Promise<SpoolTag> =>
    fetchAPI(`/spools/${id}/tags`, { method: 'POST', body: JSON.stringify(data) }),
  unlinkTag: (id: number, uid: string): Promise<{ success: boolean; uid: string }> =>
    fetchAPI(`/spools/${id}/tags/${encodeURIComponent(uid)}`, { method: 'DELETE' }),
  scanAssign: (qrCode: string, printerId: number, slot: number): Promise<{
    success: boolean; message: string; spool_id?: number | null; spool_name?: string | null;
    printer_name?: string | null; slot?: number | null;
  }> => fetchAPI('/spools/scan-assign', {
    method: 'POST',
    body: JSON.stringify({ qr_code: qrCode, printer_id: printerId, slot: slot }),
  }),
  logDrying: (spoolId: number, data: { duration_hours: number; method?: string; temp_c?: number; notes?: string }): Promise<unknown> => {
    const params = new URLSearchParams({ duration_hours: String(data.duration_hours), method: data.method || 'dryer' })
    if (data.temp_c) params.set('temp_c', String(data.temp_c))
    if (data.notes) params.set('notes', data.notes)
    return fetchAPI(`/spools/${spoolId}/dry?${params}`, { method: 'POST' })
  },
  dryingHistory: (spoolId: number): Promise<SpoolDryingRecord[]> => fetchAPI(`/spools/${spoolId}/drying-history`),
};

export const spoolTags = {
  createFromScan: (data: TagSource & CreateFromTagChoices & { org_id?: number | null }): Promise<{ spool_id: number; filament_id: number; uid: string }> =>
    fetchAPI('/tags/create-from-scan', { method: 'POST', body: JSON.stringify(data) }),
  scan: (data: { uid: string; reader_id?: string | null; format?: string | null; payload_b64?: string | null }): Promise<TagScanResult> =>
    fetchAPI('/tags/scan', { method: 'POST', body: JSON.stringify(data) }),
  lastScan: (readerId?: string | null, orgId?: number | null): Promise<LastTagScanResponse | null> => {
    const params = new URLSearchParams()
    if (readerId) params.set('reader_id', readerId)
    if (orgId != null) params.set('org_id', String(orgId))
    return fetchAPI(`/tags/last-scan?${params}`)
  },
}

type CombinedFilament = Pick<Filament, 'brand' | 'name' | 'material' | 'color_hex' | 'catalogue_type'> & {
  id: string
  display_name: string
  source: 'library' | 'spoolman'
  remaining_weight?: number
}

export type OpenCatalogueHeader = { loaded: false; corrupt?: boolean } | {
  loaded: true; entry_count: number; dropped_count: number; invalid_value_count: number;
  loaded_at: string; source: 'upload' | 'fetch'; sha256: string
}
export type OpenCatalogueEntry = {
  id: string; manufacturer: string; name: string; material: string;
  net_weight_g: number | null; diameter_mm: number | null
}
export type AddedCatalogueFilament = Pick<Filament, 'id' | 'name' | 'brand' | 'material' | 'net_weight_g' | 'empty_spool_weight_g'> & { existing: boolean }

export const openCatalogue = {
  status: (): Promise<OpenCatalogueHeader & { download_allowed: boolean }> => fetchAPI('/filaments/open-catalogue'),
  search: (q: string): Promise<{ loaded: boolean; entries: OpenCatalogueEntry[] }> =>
    fetchAPI(`/filaments/open-catalogue/search?q=${encodeURIComponent(q)}`),
  add: (id: string): Promise<AddedCatalogueFilament> =>
    fetchAPI('/filaments/open-catalogue/add', { method: 'POST', body: JSON.stringify({ id }) }),
  upload: (file: File): Promise<OpenCatalogueHeader> =>
    fetchAPI('/filaments/open-catalogue/upload', { method: 'POST', body: file }),
  download: (): Promise<OpenCatalogueHeader> => fetchAPI('/filaments/open-catalogue/fetch', { method: 'POST' }),
  remove: (): Promise<OpenCatalogueHeader> => fetchAPI('/filaments/open-catalogue', { method: 'DELETE' }),
}

export const filaments = {
  importBambu: (file: File): Promise<{ created: number; updated: number; preserved: number; skipped: { catalogue_code: string; reason: string }[]; unrecognised_types: string[] }> => fetchAPI('/filaments/import-bambu', { method: 'POST', body: file }),
  chooseSlot: (printerId: number, slot: number, spoolId: number, filamentId: number): Promise<{ success: boolean }> => fetchAPI(`/printers/${printerId}/slots/${slot}/catalogue`, { method: 'POST', body: JSON.stringify({ spool_id: spoolId, filament_id: filamentId }) }),
  list: (): Promise<Filament[]> => fetchAPI('/filaments'),
  filtered: (filters: FilamentListFilters): Promise<Filament[]> => fetchAPI(`/filaments?${filamentParams(filters)}`),
  /** Downloads the filaments the same filters list; a refusal rejects with the server's reason. */
  exportList: (filters: FilamentListFilters, format: InventoryExportFormat): Promise<void> => {
    const params = filamentParams(filters)
    params.set('format', format)
    return downloadBlob(`/filaments/export?${params}`, `filaments_export.${format}`)
  },
  combined: (): Promise<CombinedFilament[]> => fetchAPI('/filaments/combined'),
  add: (data: FilamentCreate): Promise<Filament> => fetchAPI('/filaments', { method: 'POST', body: JSON.stringify(data) }),
  create: (data: FilamentCreate): Promise<Filament> => fetchAPI('/filaments', { method: 'POST', body: JSON.stringify(data) }),
  update: ({ id, ...data }: { id: number } & Record<string, unknown>): Promise<Filament> => fetchAPI(`/filaments/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  remove: (id: number): Promise<void> => fetchAPI(`/filaments/${id}`, { method: 'DELETE' }),
}

export type DefinitionScope = { org_id?: number | null; spool_id?: number; for_new?: boolean }

export const customFields = {
  list: (entity: CustomFieldEntity, scope?: DefinitionScope | number | null): Promise<CustomFieldDefinition[]> => {
    const params = new URLSearchParams({ entity })
    const filters = typeof scope === 'number' ? { org_id: scope } : scope ?? {}
    for (const [key, value] of Object.entries(filters)) {
      if (value != null) params.set(key, String(value))
    }
    return fetchAPI(`/custom-fields?${params}`)
  },
  create: (data: CustomFieldCreate): Promise<CustomFieldDefinition> =>
    fetchAPI('/custom-fields', { method: 'POST', body: JSON.stringify(data) }),
  reorder: (order: { entity: CustomFieldEntity; org_id: number | null; ids: number[] }): Promise<void> =>
    fetchAPI('/custom-fields/order', { method: 'PUT', body: JSON.stringify(order) }),
  update: (id: number, data: CustomFieldUpdate): Promise<CustomFieldDefinition> =>
    fetchAPI(`/custom-fields/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  remove: (id: number): Promise<void> =>
    fetchAPI(`/custom-fields/${id}`, { method: 'DELETE' }),
}

// Consumables
export const consumables = {
  list: (status?: string): Promise<Consumable[]> => fetchAPI('/consumables' + (status ? '?status=' + status : '')),
  get: (id: number): Promise<Consumable> => fetchAPI(`/consumables/${id}`),
  create: (data: ConsumableCreate): Promise<Consumable> => fetchAPI('/consumables', { method: 'POST', body: JSON.stringify(data) }),
  update: (id: number, data: ConsumableUpdate): Promise<Consumable> => fetchAPI(`/consumables/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  delete: (id: number): Promise<void> => fetchAPI(`/consumables/${id}`, { method: 'DELETE' }),
  adjust: (id: number, data: ConsumableAdjust): Promise<Consumable> => fetchAPI(`/consumables/${id}/adjust`, { method: 'POST', body: JSON.stringify(data) }),
  lowStock: (): Promise<Consumable[]> => fetchAPI('/consumables/low-stock'),
}
