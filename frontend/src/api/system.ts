import { english, type Translate } from '../i18n/translate'
import { controlledDownload, controlledRestore } from './controlledDownload'
import { fetchAPI } from './client'
import type { SmtpConfig, SmtpConfigResponse } from '../types'

const API_BASE = '/api'

// ---- System types ----

export type AttendedHoursDay = 'mon' | 'tue' | 'wed' | 'thu' | 'fri' | 'sat' | 'sun';

export interface AttendedOneOffWindow {
  start: string;
  end: string;
}

export interface AttendedHoursConfig {
  enabled: boolean;
  weekly: Record<AttendedHoursDay, [string, string][]>;
  visits: AttendedOneOffWindow[];
  away: AttendedOneOffWindow[];
  bed_clear_minutes: number;
}

export type AttendedHoursPatch = Omit<Partial<AttendedHoursConfig>, 'weekly'> & {
  weekly?: Partial<AttendedHoursConfig['weekly']>;
}

export interface AttendedHoursWindowSummary {
  start: string;
  end: string | null;
  active: boolean;
}

export interface AppConfig {
  spoolman_url?: string | null;
  blackout_start?: string;
  blackout_end?: string;
  blackout_timezone?: string | null;
  spoolman_usage_reporting?: 'legacy' | 'all' | 'manual_only' | 'none';
  scheduler_auto_plan?: boolean;
  scheduler_skip_offline_hours?: number;
  drop_folders?: boolean;
  allow_ams_drying_start?: boolean;
  idle_start?: boolean;
  scheduler_auto_plan_last_check?: string | null;
  scheduler_real_print_times?: boolean;
  scheduler_job_order?: 'queue' | 'shortest_first' | 'attended_finish';
  auto_start_gap_seconds?: number;
  auto_dispatch_enabled?: boolean;
  currency?: string | null;
  currency_basis?: "organization" | "global" | null;
  farm_timezone_effective?: { zone: string; source?: string };
  attended_hours?: AttendedHoursConfig;
  attended_hours_window?: AttendedHoursWindowSummary | null;
  [key: string]: unknown;
}

export interface RemoteAccess {
  configured: boolean; url: string | null; tailnet: boolean; tailnet_ice_configured: boolean;
  current_origin_verified: boolean; check_url: string | null; camera_transport: string;
}

export interface NetworkConfig {
  detected_ip: string;
  configured_ip: string;
}

export interface BackupEntry {
  filename: string;
  audit_keys?: boolean;
  size: number;
  size_bytes?: number;
  created_at: string;
  /** A staged PostgreSQL restore the startup coordinator refused; the database was not changed. */
  quarantined?: boolean;
  reason?: string | null;
  action?: string | null;
}

export interface SystemNotice {
  kind: 'restore_quarantined' | 'license_trial_ending' | 'license_expiring' | 'update_available' | 'folder_changed' | 'removal_unverified' | 'removal_interrupted';
  count?: number;
  version?: string;
  severity: 'critical' | 'warning';
  title: string;
  message: string;
  archive?: string;
  failed_at?: string | null;
  link: string;
  // license_trial_ending / license_expiring only
  buy_url?: string;
  expires_at?: string;
  days_left?: number;
  dismissible?: boolean;
}

/** Superadmin-only notices derived from current server state (GET /system/notices). */
export const systemNotices = {
  list: (): Promise<{ notices: SystemNotice[] }> => fetchAPI('/system/notices'),
  dismiss: (kind: SystemNotice['kind'] | `update_available:${string}`): Promise<{ status: string; kind: string }> =>
    fetchAPI(`/system/notices/${encodeURIComponent(kind)}/dismiss`, { method: 'POST' }),
}

export interface UpdateStatus {
  enabled: boolean
  stored_enabled: boolean
  disabled_reason: string | null
  installed: string
  newest: string | null
  published_at: string | null
  checked_at: string | null
  outcome: string | null
  available: boolean
  security: boolean
}

export const updates = {
  get: (): Promise<UpdateStatus> => fetchAPI('/system/updates'),
  configure: (enabled: boolean): Promise<UpdateStatus> =>
    fetchAPI('/system/updates', { method: 'PUT', body: JSON.stringify({ enabled }) }),
  check: (): Promise<UpdateStatus> => fetchAPI('/system/updates/check', { method: 'POST' }),
}

export interface StagedRestore {
  status: string;
  message: string;
  restart_required: boolean;
  candidate_sha256?: string;
}

export interface AdminLogEntry {
  timestamp: string;
  level: string;
  message: string;
  source: string;
}

export interface AutomaticRetentionRun {
  date: string;
  farm_timezone: string;
  started_at: string;
  finished_at?: string;
  state: 'running' | 'ok' | 'partial' | 'conflict' | 'failed';
  deleted?: Record<string, number>;
  refused?: string[];
}

export interface RetentionConfig {
  auto_cleanup?: boolean;
  last_auto_run?: AutomaticRetentionRun | null;
  completed_jobs_days: number;
  audit_logs_days: number;
  timelapses_days: number;
  alert_history_days: number;
  [key: string]: unknown;
}

export interface EnergyRateConfig {
  energy_cost_per_kwh: number;
}

export interface EducationModeConfig {
  enabled: boolean;
}

export interface LanguageConfig {
  language: string;
}

// Config
export const config = {
  get: (): Promise<AppConfig> => fetchAPI('/config'),
  update: (data: Omit<Partial<AppConfig>, 'attended_hours'> & { attended_hours?: AttendedHoursPatch }): Promise<AppConfig> => fetchAPI('/config', { method: 'PUT', body: JSON.stringify(data) }),
  addException: (kind: 'visits' | 'away', entry: AttendedOneOffWindow): Promise<AttendedHoursConfig> =>
    fetchAPI(kind === 'visits' ? '/config/attended-hours/visits' : '/config/attended-hours/absences', { method: 'POST', body: JSON.stringify(entry) }),
  removeException: (kind: 'visits' | 'away', entry: AttendedOneOffWindow): Promise<AttendedHoursConfig> =>
    fetchAPI(kind === 'visits' ? '/config/attended-hours/visits/remove' : '/config/attended-hours/absences/remove', { method: 'POST', body: JSON.stringify(entry) }),
  getRemoteAccess: (signal?: AbortSignal): Promise<RemoteAccess> => fetchAPI('/settings/remote-access', { signal, quiet: true }),
  getNetwork: (): Promise<NetworkConfig> => fetchAPI('/setup/network'),
  saveNetwork: (data: { host_ip: string }): Promise<{ success: boolean; host_ip: string }> => fetchAPI('/setup/network', { method: 'POST', body: JSON.stringify(data) }),
  testSpoolman: (): Promise<{ success: boolean; message: string }> => fetchAPI('/spoolman/test'),
}

// Backups
export const backups = {
  list: (): Promise<BackupEntry[]> => fetchAPI('/backups'),
  create: (): Promise<BackupEntry> => fetchAPI('/backups', { method: 'POST' }),
  remove: (filename: string): Promise<void> => fetchAPI(`/backups/${filename}`, { method: 'DELETE' }),
  stage: async (filename: string, t: Translate = english): Promise<StagedRestore> => {
    const response = await controlledRestore(`${API_BASE}/backups/${encodeURIComponent(filename)}/stage`, { method: 'POST', credentials: 'include' }, t)
    if (!response.ok) {
      const data = await response.json().catch(() => ({}))
      throw new Error(typeof data?.detail === 'string' ? data.detail : t('system.restore_staging_refused'))
    }
    return response.json()
  },
  download: async (filename: string, bundle = false, t: Translate = english): Promise<void> => {
    const res = await controlledDownload(`${API_BASE}/backups/${filename}${bundle ? "?bundle=true" : ""}`, 'backup', t)
    if (!res.ok) throw new Error(t('system.download_failed'))
    const blob = await res.blob()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename + (bundle ? '.zip' : '')
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
  },
}

export const adminBundle = {
  download: (t: Translate = english): Promise<void> => controlledDownload('/api/admin/support-bundle', 'support bundle', t)
    .then(res => {
      if (!res.ok) throw new Error(t('system.failed_to_generate_bundle'))
      return res.blob()
    })
    .then(blob => {
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `odin-support-bundle-${new Date().toISOString().slice(0, 10)}.zip`
      a.click()
      URL.revokeObjectURL(url)
    }),
};

export const adminLogs = {
  get: (source = 'backend', lines = 200, level: string | null = null, search: string | null = null, cursor: string | null = null, acknowledgeControlled = false): Promise<{ lines: string[]; source: string; next_cursor?: string | null; page_cursor?: string | null }> => {
    const params = new URLSearchParams({ source, lines: String(lines) })
    if (cursor) params.set('cursor', cursor)
    if (level) params.set('level', level)
    if (search) params.set('search', search)
    return fetchAPI(`/admin/logs?${params}`, { method: 'POST', headers: acknowledgeControlled ? { 'X-ODIN-Controlled-Ack': 'true' } : {} })
  },
  streamUrl: async (source = 'backend', level: string | null = null, search: string | null = null, acknowledgeControlled = false): Promise<string> => {
    const { token } = await fetchAPI<{ token: string }>('/admin/logs/stream-token', { method: 'POST', headers: acknowledgeControlled ? { 'X-ODIN-Controlled-Ack': 'true' } : {} })
    const params = new URLSearchParams({ source })
    if (level) params.set('level', level)
    if (search) params.set('search', search)
    params.set('token', token)
    return `/api/admin/logs/stream?${params}`
  },
};

export const smtpConfig = {
  get: (): Promise<SmtpConfigResponse> => fetchAPI('/smtp-config'),
  update: (data: Partial<SmtpConfig>): Promise<{ status: 'ok'; message: string }> => fetchAPI('/smtp-config', {
    method: 'PUT',
    body: JSON.stringify(data),
  }),
  testEmail: (): Promise<{ status: 'ok'; message: string }> => fetchAPI('/alerts/test-email', { method: 'POST' }),
};

type FrameTotal = { count: number; bytes: number }
export type FrameStorage = Record<'ready' | 'capturing' | 'failed' | 'attention', FrameTotal> & {
  partial: boolean
  issues: { id: number; reason: string }[]
}

type ArchiveSettings = { enabled: boolean; days: number; same_disk?: boolean; remove_original?: boolean }
type ArchiveStatus = ArchiveSettings & {
  eligible?: number
  eligible_bytes?: number
  checking?: number
  removal_paused?: boolean
  removed: number
  archive_only: number
  freed_bytes: number
  folder: 'not_set' | 'offline' | 'ready'
  message?: string
  verified: number
  bytes: number
  waiting: number
  failed: number
  reasons: string[]
  kept: number
  delete_pending: number
  last_run: string | null
}

export const timelapseArchive = {
  unlisted: (): Promise<{ count: number; files: string[] }> => fetchAPI('/config/timelapse-archive/unlisted'),
  get: (): Promise<ArchiveStatus> => fetchAPI('/config/timelapse-archive'),
  set: (settings: ArchiveSettings): Promise<ArchiveStatus> => fetchAPI('/config/timelapse-archive', {
    quiet: true, method: 'PUT', body: JSON.stringify(settings),
  }),
}

export const timelapseFrames = {
  get: (): Promise<{ remove_frames: boolean }> => fetchAPI('/config/timelapse-frames'),
  set: (remove_frames: boolean): Promise<{ remove_frames: boolean }> => fetchAPI('/config/timelapse-frames', {
    method: 'PUT', body: JSON.stringify({ remove_frames }),
  }),
  storage: (): Promise<FrameStorage> => fetchAPI('/config/timelapse-frames/storage'),
}

export interface MqttBrokerConfig {
  host: string
  port: number
  username: string
  password: string
  topic_prefix: string
  use_tls: boolean
  enabled: boolean
}

const brokerPath = '/config/mqtt-republish'
export const mqttBroker = {
  get: (): Promise<MqttBrokerConfig> => fetchAPI(brokerPath, { quiet: true }),
  save: (changes: Partial<MqttBrokerConfig>): Promise<{ status: string }> =>
    fetchAPI(brokerPath, { method: 'PUT', body: JSON.stringify(changes), quiet: true }),
  test: (connection: Omit<MqttBrokerConfig, 'enabled' | 'password'> & { password?: string }): Promise<{ success: boolean; message: string }> =>
    fetchAPI(brokerPath + '/test', { method: 'POST', body: JSON.stringify(connection), quiet: true }),
}

// Data Retention
export const retention = {
  get: (): Promise<RetentionConfig> => fetchAPI('/config/retention'),
  set: (data: Partial<RetentionConfig>): Promise<RetentionConfig> => fetchAPI('/config/retention', {
    method: 'PUT', body: JSON.stringify(data)
  }),
  runCleanup: (): Promise<unknown> => fetchAPI('/admin/retention/cleanup', { method: 'POST' }),
}

export const getEnergyRate = (): Promise<EnergyRateConfig> => fetchAPI('/settings/energy-rate')
export const setEnergyRate = (rate: number): Promise<EnergyRateConfig> => fetchAPI('/settings/energy-rate', { method: 'PUT', body: JSON.stringify({ energy_cost_per_kwh: rate }) })

// ---- Education Mode ----
export const getEducationMode = (): Promise<EducationModeConfig> => fetchAPI('/settings/education-mode')
export const setEducationMode = (enabled: boolean): Promise<EducationModeConfig> => fetchAPI('/settings/education-mode', { method: 'PUT', body: JSON.stringify({ enabled }) })

// ---- Language / i18n ----
export const getLanguage = (): Promise<LanguageConfig> => fetchAPI('/settings/language')
export const setLanguage = (lang: string): Promise<LanguageConfig> => fetchAPI('/settings/language', { method: 'PUT', body: JSON.stringify({ language: lang }) })

// ---- Diagnostics ----
export const diagnostics = {
  fetch: (acknowledged = false): Promise<Record<string, unknown>> => fetchAPI('/v1/system/diagnostics', { method: 'POST', headers: acknowledged ? { 'X-ODIN-Controlled-Ack': 'true' } : {} }),
  download: async (t: (key: string) => string = english): Promise<void> => {
    let data = await diagnostics.fetch()
    const omitted = (data.recent_logs as { omitted?: { code?: string } } | undefined)?.omitted
    if (omitted?.code === 'controlled_part_acknowledgement_required' && window.confirm(t('frame.include_logs'))) {
      data = await diagnostics.fetch(true)
    }
    const version = (data.odin_version as string) || 'unknown'
    const timestamp = new Date().toISOString().slice(0, 19).replace(/:/g, '-')
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `odin-diagnostics-${version}-${timestamp}.json`
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
  },
}
