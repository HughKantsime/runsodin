import { downloadBlob, fetchAPI } from './client'
import type { PrintObjects, SkipObjectsReceipt } from '../types/printer'
import type {
  Printer,
  PrinterCreate,
  PrinterUpdate,
  FilamentSlotUpdate,
  ConnectionTestRequest,
  ConnectionTestResult,
  TelemetryDataPoint,
  HmsHistoryResponse,
  NozzleInstall,
  NozzleLifecycle,
  MaintenanceTask,
  MaintenanceTaskCreate,
  MaintenanceTaskUpdate,
  MaintenanceLog,
  MaintenanceLogCreate,
  PlugConfig,
  PlugEnergyData,
  PlugState,
  AmsEnvironmentData,
  AmsCurrentData,
  Camera,
} from '../types'

export interface RestartQuestion {
  state?: 'pending' | 'investigation'
  candidate_ids?: number[]
  message?: string
  id: string
  print_job_id: number
  raised_at: string
  print_name: string
  reported_name: string | null
}

export type PowerBlocker = { redacted: true; reason: 'other_organisation' | 'deleted_printer' } | {
  redacted: false
  operation: string
  command: 'ON' | 'OFF' | 'TOGGLE'
  automatic: boolean
  seconds_remaining: number | null
  wait_message?: string | null
  command_started_at: string
  revision: number
  can_attest: boolean
  blocks_dispatch: boolean
}

type BlockedPlugState = 'on' | 'off' | 'settings_changed' | 'not_readable_mqtt' | 'unreadable'
type PowerDecision = { status: 'cleared' | 'finished_by_odin' }
  | { status: 'already_cleared'; attested_by_name: string; attested_at: string }

export interface DispatchRecoveryInspection {
  restart_question?: RestartQuestion | null
  answer_restart_question?: boolean
  refresh_required?: boolean
  refresh?: { method: 'GET'; endpoint: string }
  state: string
  filament_slots_changed?: boolean | null
  release_available: boolean
  attempt_handle?: string
  snapshot_handle?: string
  actions?: { hold: boolean; reconcile_retain: boolean; release: boolean }
  blockers?: string[]
  job_id?: number | null
  job?: { status: string; held: boolean } | null
  receipt_present?: boolean
  observed_print?: { id: number; status: string } | null
  education?: { submission_id: number; status: string; reservation_state: string | null } | null
  guidance?: string
}

export type DispatchRecoveryAction = 'hold' | 'reconcile-retain' | 'release'
export interface DispatchRecoveryDecision {
  outcome: 'held' | 'retained' | 'released'
  held: boolean
  claim_retained: boolean
  refresh_required: boolean
}

export interface MoonrakerDiscoveryPrinter {
  name: string
  host: string
  ip: string
  port: number
  address: string
  already_configured: boolean
  confirmed: boolean | null
  note?: string | null
  klippy_state: string | null
  hostname: string | null
}

export interface MoonrakerDiscoveryResult {
  printers: MoonrakerDiscoveryPrinter[]
  reason: string | null
}

export interface SealedSlotMatch {
  id: number
  filament_brand: string | null
  filament_name: string
  filament_material: string
  filament_color_hex: string | null
  color_name: string | null
  storage_location: string | null
}

export type CameraSearchReason = 'printer_unreachable' | 'no_webcam_listed' | 'no_mjpeg_webcam'
  | 'not_same_host' | 'no_answer' | 'blocked_by_policy'

export const printers = {
  toggleCamera: (id: number, enabled?: boolean) => fetchAPI<{ camera_enabled: boolean }>(`/cameras/${id}/toggle`, {
    method: 'PATCH', body: enabled === undefined ? undefined : JSON.stringify({ enabled }),
  }),
  rediscoverCamera: (id: number) => fetchAPI<
    { found: true; camera_url: string; camera_enabled: true; reason: null }
    | { found: false; camera_url: null; camera_enabled: boolean; reason: CameraSearchReason; pickup_reason?: 'different_host' | 'invalid'; host?: string }
  >(`/printers/${id}/camera/rediscover`, { method: 'POST' }),
  plateCleared: (id: number, expected: { expected_release_job_id: number | null } | { expected_has_waiting_job: boolean }) => fetchAPI<{ success: boolean; message: string; plate_clear_confirmed_at?: string }>(`/printers/${id}/plate-cleared`, { method: 'POST', body: JSON.stringify(expected), quiet: true }),
  recoverDispatch: (id: number, action: DispatchRecoveryAction, body: Record<string, unknown>): Promise<DispatchRecoveryDecision> => fetchAPI(`/printers/${id}/dispatch-recovery/${action}`, { method: 'POST', body: JSON.stringify(body) }),
  answerRestartQuestion: (id: number, question_id: string, answer: 'same' | 'new'): Promise<{ outcome: string; print_job_id: number }> => fetchAPI(`/printers/${id}/dispatch-recovery/restart-question`, { method: 'POST', body: JSON.stringify({ question_id, answer }) }),
  powerBlockers: (id: number): Promise<PowerBlocker[]> =>
    fetchAPI(`/printers/${id}/plug/blockers`, { quiet: true }),
  blockedPlugState: (id: number, operation: string): Promise<{ state: BlockedPlugState }> =>
    fetchAPI(`/printers/${id}/plug/blockers/${encodeURIComponent(operation)}/plug-state`, { quiet: true }),
  attestPower: (id: number, operation: string, revision: number, confirm: string): Promise<PowerDecision> =>
    fetchAPI(`/printers/${id}/plug/blockers/${encodeURIComponent(operation)}/attest`, {
      method: 'POST', body: JSON.stringify({ confirm, revision }), quiet: true,
    }),
  dispatchRecovery: (id: number): Promise<DispatchRecoveryInspection> => fetchAPI(`/printers/${id}/dispatch-recovery`),
  list: (activeOnly = false, tag = '', orgId: number | null = null): Promise<Printer[]> => fetchAPI('/printers?active_only=' + activeOnly + (tag ? '&tag=' + encodeURIComponent(tag) : '') + (orgId != null ? '&org_id=' + orgId : '')),
  allTags: (): Promise<string[]> => fetchAPI('/printers/tags'),
  get: (id: number | string): Promise<Printer> => fetchAPI('/printers/' + id),
  create: (data: PrinterCreate): Promise<Printer> => fetchAPI('/printers', { method: 'POST', body: JSON.stringify(data) }),
  update: (id: number, data: PrinterUpdate): Promise<Printer> => fetchAPI('/printers/' + id, { method: 'PATCH', body: JSON.stringify(data) }),
  delete: async (id: number): Promise<{ training_warnings: string[] }> => {
    let warnings: string[] = []
    await fetchAPI('/printers/' + id, { method: 'DELETE', onResponse: response => {
      try {
        const value: unknown = JSON.parse(response.headers.get('X-ODIN-Training-Warnings') || '[]')
        if (Array.isArray(value)) warnings = value.filter((item): item is string => typeof item === 'string')
      } catch { /* A malformed advisory header must not report a successful deletion as failed. */ }
    } })
    return { training_warnings: warnings }
  },
  reorder: (ids: number[]): Promise<void> => fetchAPI('/printers/reorder', { method: 'POST', body: JSON.stringify({ printer_ids: ids }) }),
  toggleLights: (id: number): Promise<{ lights_on?: boolean; success?: boolean }> => fetchAPI(`/printers/${id}/lights`, { method: 'POST' }),
  updateSlot: (printerId: number, slotNumber: number, data: FilamentSlotUpdate): Promise<void> =>
    fetchAPI('/printers/' + printerId + '/slots/' + slotNumber, { method: 'PATCH', body: JSON.stringify(data) }),
  testConnection: (data: ConnectionTestRequest): Promise<ConnectionTestResult> => fetchAPI('/printers/test-connection', { method: 'POST', body: JSON.stringify(data) }),
  syncAms: (printerId: number): Promise<unknown> => fetchAPI(`/printers/${printerId}/sync-ams`, { method: 'POST' }),
  clearErrors: (printerId: number): Promise<void> => fetchAPI(`/printers/${printerId}/clear-errors`, { method: 'POST' }),
  printObjects: (printerId: number): Promise<PrintObjects> => fetchAPI(`/printers/${printerId}/print-objects`, { quiet: true }),
  skipObjects: (printerId: number, printJobId: number, objectIds: string[]): Promise<SkipObjectsReceipt> => fetchAPI(`/printers/${printerId}/skip-objects`, { method: 'POST', quiet: true, body: JSON.stringify({ print_job_id: printJobId, object_ids: objectIds }) }),
  setSpeed: (printerId: number, speed: number): Promise<{ lights_on?: boolean; success?: boolean }> => fetchAPI(`/printers/${printerId}/speed`, { method: 'POST', body: JSON.stringify({ speed }) }),
  unchargedPrints: (printerId: number, slot: number): Promise<{ observed_state: string | null; count: number; grams: number | null }> => fetchAPI(`/printers/${printerId}/slots/${slot}/uncharged-prints`),
  confirmTrayIdentity: (printerId: number, slot: number, data: { observed_state: string; decision: 'same' | 'new'; spool_id?: number }): Promise<{ spool_id: number; replayed: boolean }> => fetchAPI(`/printers/${printerId}/slots/${slot}/confirm-identity`, { method: 'POST', body: JSON.stringify(data) }),
  sealedMatches: (printerId: number, slot: number): Promise<SealedSlotMatch[]> => fetchAPI(`/printers/${printerId}/slots/${slot}/sealed-matches`, { quiet: true }),
  assignSlotSpool: (printerId: number, slotNumber: number, spoolId: number, chargeEarlierState?: string):
    Promise<{ offered_archive_ids?: number[]; charged_archive_ids?: number[] }> => {
    const charge = chargeEarlierState ? `&charge_earlier_state=${encodeURIComponent(chargeEarlierState)}` : ''
    return fetchAPI(`/printers/${printerId}/slots/${slotNumber}/assign?spool_id=${spoolId}&confirmed=true${charge}`, { method: 'POST' })
  },
  getCameras: (): Promise<Camera[]> => fetchAPI('/cameras'),
  discoverMoonraker: (): Promise<MoonrakerDiscoveryResult> => fetchAPI('/printers/discover/moonraker', { method: 'POST' }),
}

export const printerTelemetry = {
  get: (printerId: number | string, hours = 24): Promise<TelemetryDataPoint[]> => fetchAPI(`/printers/${printerId}/telemetry?hours=${hours}`),
  hmsHistory: (printerId: number, days = 30): Promise<HmsHistoryResponse> => fetchAPI(`/printers/${printerId}/hms-history?days=${days}`),
  nozzle: (printerId: number): Promise<NozzleLifecycle | null> => fetchAPI(`/printers/${printerId}/nozzle`),
  nozzleStatus: (printerId: number): Promise<unknown> => fetchAPI(`/printers/${printerId}/nozzle-status`),
  installNozzle: (printerId: number, data: NozzleInstall): Promise<NozzleLifecycle> => fetchAPI(`/printers/${printerId}/nozzle`, { method: 'POST', body: JSON.stringify(data) }),
  retireNozzle: (printerId: number, nozzleId: number): Promise<NozzleLifecycle> => fetchAPI(`/printers/${printerId}/nozzle/${nozzleId}/retire`, { method: 'PATCH' }),
  nozzleHistory: (printerId: number): Promise<NozzleLifecycle[]> => fetchAPI(`/printers/${printerId}/nozzle/history`),
}

export const maintenance = {
  getStatus: (): Promise<{
    printer_id: number; printer_name: string; printer_model: string | null;
    total_print_hours: number; total_print_count: number; total_filament_g: number; prints_since_maintenance: number;
    hours_since_maintenance: number; overall_status: string;
    failure_rate?: {
      last_30_days: { completed: number; failed: number; rate_percent: number | null };
      last_90_days: { completed: number; failed: number; rate_percent: number | null };
    };
    tasks: { task_id: number | null; task_name: string; description: string | null;
      interval_print_hours: number | null; interval_days: number | null;
      interval_print_count: number | null; interval_filament_g: number | null;
      display_interval_print_hours: number | null; display_interval_filament_g: number | null;
      display_filament_g_since_service: number | null;
      prints_since_service: number | null; filament_g_since_service: number | null; due_detail: string | null;
      hours_since_service: number; days_since_service: number; last_serviced: string | null;
      last_by: string | null; status: string; progress_percent: number;
      next_due_print_hours: number | null; hours_until_due: number | null; next_due_date: string | null;
      is_default?: boolean }[];
  }[]> => fetchAPI('/maintenance/status'),
  getTasks: (): Promise<MaintenanceTask[]> => fetchAPI('/maintenance/tasks'),
  createTask: (data: MaintenanceTaskCreate): Promise<MaintenanceTask> => fetchAPI('/maintenance/tasks', { method: 'POST', body: JSON.stringify(data) }),
  updateTask: (id: number, data: MaintenanceTaskUpdate): Promise<MaintenanceTask> => fetchAPI('/maintenance/tasks/' + id, { method: 'PATCH', body: JSON.stringify(data) }),
  deleteTask: (id: number): Promise<void> => fetchAPI('/maintenance/tasks/' + id, { method: 'DELETE' }),
  getLogs: (printerId?: number | string, limit?: number): Promise<MaintenanceLog[]> => {
    const params = new URLSearchParams()
    if (printerId) params.set('printer_id', String(printerId))
    if (limit) params.set('limit', String(limit))
    return fetchAPI('/maintenance/logs' + (params.toString() ? '?' + params : ''))
  },
  exportLogs: (printerId: string, dateFrom: string, dateTo: string) => {
    const params = new URLSearchParams()
    if (printerId) params.set('printer_id', printerId)
    if (dateFrom) params.set('date_from', dateFrom)
    if (dateTo) params.set('date_to', dateTo)
    return downloadBlob('/export/maintenance-logs' + (params.toString() ? '?' + params : ''), 'maintenance_log_export.csv')
  },
  createLog: (data: MaintenanceLogCreate): Promise<MaintenanceLog> => fetchAPI('/maintenance/logs', { method: 'POST', body: JSON.stringify(data) }),
  deleteLog: (id: number): Promise<void> => fetchAPI('/maintenance/logs/' + id, { method: 'DELETE' }),
  seedDefaults: (): Promise<void> => fetchAPI('/maintenance/seed-defaults', { method: 'POST' }),
}

// Bulk Operations
type SkippedItem<Key extends string> = Record<Key, number> & { detail: string }
type BulkResult<Key extends string> = { status: 'ok'; affected: number; skipped?: SkippedItem<Key>[] }
type RescheduleResult = { status: 'ok'; affected: number; skipped: number; skipped_items?: SkippedItem<'job_id'>[] }
type JobBulkResult = BulkResult<'job_id'> | RescheduleResult
export type BulkUpdateResult = JobBulkResult | BulkResult<'printer_id'> | BulkResult<'spool_id'>

export const bulkOps = {
  jobs: (jobIds: number[], action: string, extra: Record<string, unknown> = {}): Promise<JobBulkResult> => fetchAPI('/jobs/bulk-update', {
    method: 'POST', body: JSON.stringify({ job_ids: jobIds, action, ...extra })
  }),
  printers: (printerIds: number[], action: string, extra: Record<string, unknown> = {}): Promise<BulkResult<'printer_id'>> => fetchAPI('/printers/bulk-update', {
    method: 'POST', body: JSON.stringify({ printer_ids: printerIds, action, ...extra })
  }),
  spools: (spoolIds: number[], action: string, extra: Record<string, unknown> = {}): Promise<BulkResult<'spool_id'>> => fetchAPI('/spools/bulk-update', {
    method: 'POST', body: JSON.stringify({ spool_ids: spoolIds, action, ...extra })
  }),
}

// ---- Smart Plug ----
export const getPlugConfig = (printerId: number): Promise<PlugConfig> => fetchAPI(`/printers/${printerId}/plug`)
export const updatePlugConfig = (printerId: number, config: Partial<PlugConfig>): Promise<PlugConfig> => fetchAPI(`/printers/${printerId}/plug`, { method: 'PUT', body: JSON.stringify(config) })
export interface PlugTestResult {
  ok: boolean
  power_state: 'on' | 'off' | null
  reason: 'unreachable' | 'refused' | 'bad_response' | 'not_supported' | 'blocked' | 'invalid' | null
}
export const testPlug = (printerId: number, config: Pick<PlugConfig, 'type' | 'host' | 'entity_id' | 'auth_token'>): Promise<PlugTestResult> =>
  fetchAPI(`/printers/${printerId}/plug/test`, { method: 'POST', body: JSON.stringify(config), quiet: true })
export const removePlugConfig = (printerId: number): Promise<void> => fetchAPI(`/printers/${printerId}/plug`, { method: 'DELETE' })
export interface PlugPowerReceipt { accepted?: boolean; power_state: boolean | null }
// Keep the same nonce after a lost/error response; a retry may only replay its
// retained result. getRandomValues also works on self-hosted HTTP LAN origins.
const pendingPowerNonces = new Map<string, string>()
const pendingPowerRequests = new Map<string, Promise<PlugPowerReceipt>>()
const newPowerRequestNonce = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('')
const plugCommand = async (printerId: number, action: string, requestNonce?: string, confirm = false): Promise<PlugPowerReceipt> => {
  const key = `${printerId}:${action}`
  const pending = pendingPowerRequests.get(key)
  if (pending) return pending
  const nonce = requestNonce || pendingPowerNonces.get(key) || newPowerRequestNonce()
  pendingPowerNonces.set(key, nonce)
  const body = confirm ? JSON.stringify({ confirm_power_cut: true }) : undefined
  const operation = fetchAPI<PlugPowerReceipt>(`/printers/${printerId}/plug/${action}`, { method: 'POST', headers: { 'X-Power-Request-Nonce': nonce }, body, quiet: true })
    .then(receipt => {
      if (pendingPowerNonces.get(key) === nonce) pendingPowerNonces.delete(key)
      return receipt
    }).finally(() => pendingPowerRequests.delete(key))
  pendingPowerRequests.set(key, operation)
  return operation
}
export const plugPowerOn = (printerId: number, requestNonce?: string): Promise<PlugPowerReceipt> => plugCommand(printerId, 'on', requestNonce)
export const plugPowerOff = (printerId: number, requestNonce?: string, confirm = false): Promise<PlugPowerReceipt> => plugCommand(printerId, 'off', requestNonce, confirm)
export const plugPowerToggle = (printerId: number, requestNonce?: string, confirm = false): Promise<PlugPowerReceipt> => plugCommand(printerId, 'toggle', requestNonce, confirm)
export const getPlugEnergy = (printerId: number): Promise<PlugEnergyData> => fetchAPI(`/printers/${printerId}/plug/energy`)
export const getMqttEnergyReport = (printerId: number): Promise<{ topic_set: boolean, reading: PlugEnergyData | null }> =>
  fetchAPI(`/printers/${printerId}/plug/mqtt-energy`, { quiet: true })
export const getPlugState = (printerId: number): Promise<PlugState> => fetchAPI(`/printers/${printerId}/plug/state?include_status=true`)

// ---- AMS Environmental Monitoring ----
export const getAmsEnvironment = (printerId: number, hours = 24, unit: number | null = null): Promise<AmsEnvironmentData> => {
  let url = `/printers/${printerId}/ams/environment?hours=${hours}`
  if (unit !== null) url += `&unit=${unit}`
  return fetchAPI(url)
}
export const getAmsCurrent = (printerId: number): Promise<AmsCurrentData> => fetchAPI(`/printers/${printerId}/ams/current`)

export type DryingStart = { temp_c: number; hours: number; hardware_id: number }
export const startAmsDrying = (printerId: number, unit: number, settings: DryingStart): Promise<{ message: string }> =>
  fetchAPI(`/printers/${printerId}/ams/${unit}/drying/start`, { method: 'POST', body: JSON.stringify(settings), quiet: true })
export const stopAmsDrying = (printerId: number, unit: number, hardwareId?: number): Promise<{ message: string }> => {
  const query = hardwareId == null ? '' : `?hardware_id=${hardwareId}`
  return fetchAPI(`/printers/${printerId}/ams/${unit}/drying/stop${query}`, { method: 'POST', quiet: true })
}
