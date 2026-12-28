import { english } from '../i18n/translate'
import { fetchAPI } from './client'
import type {
  Alert,
  AlertSummary,
  UnreadCount,
  AlertListParams,
  AlertPreference,
  AlertPreferenceResponse,
  VapidKeyResponse,
  PushSubscriptionCreate,
} from '../types'

export const alerts = {
  list: (params: AlertListParams = {}, signal?: AbortSignal): Promise<Alert[]> => {
    const query = new URLSearchParams();
    if (params.dashboard) query.set('dashboard', 'true');
    if (params.current_only) query.set('current_only', 'true');
    if (params.needs_you) query.set('needs_you', 'true');
    if (params.severity) query.set('severity', params.severity);
    if (params.alert_type) query.set('alert_type', params.alert_type);
    if (params.is_read !== undefined) query.set('is_read', String(params.is_read));
    if (params.is_dismissed !== undefined) query.set('is_dismissed', String(params.is_dismissed));
    if (params.include_dismissed) query.set('include_dismissed', 'true');
    if (params.limit) query.set('limit', String(params.limit));
    if (params.offset) query.set('offset', String(params.offset));
    if (params.before_created_at !== undefined) query.set('before_created_at', params.before_created_at);
    if (params.before_id !== undefined) query.set('before_id', String(params.before_id));
    const qs = query.toString();
    return fetchAPI(`/alerts${qs ? '?' + qs : ''}`, { signal });
  },
  unreadCount: (): Promise<UnreadCount> => fetchAPI('/alerts/unread-count'),
  currentSummary: (): Promise<AlertSummary> => fetchAPI('/alerts/summary?current_only=true'),
  summary: (): Promise<AlertSummary> => fetchAPI('/alerts/summary'),
  markRead: (id: number): Promise<void> => fetchAPI(`/alerts/${id}/read`, { method: 'PATCH' }),
  markAllRead: (): Promise<void> => fetchAPI('/alerts/mark-all-read', { method: 'POST' }),
  remove: async (id: number): Promise<{status: 'ok'; alert_id: number}> => {
    const receipt = await fetchAPI<{status: string; alert_id: number}>(`/alerts/${id}`, { method: 'DELETE' })
    if (receipt?.status !== 'ok' || receipt.alert_id !== id) throw new Error('Deletion was not confirmed')
    return {status: 'ok', alert_id: id}
  },
  dismiss: (id: number): Promise<void> => fetchAPI(`/alerts/${id}/dismiss`, { method: 'PATCH' }),
};

export interface FirstLayerPrinter {
  id: number
  name: string
  support: 'yes' | 'slicer' | 'no'
}

export const alertPreferences = {
  firstLayerSupport: (): Promise<FirstLayerPrinter[]> => fetchAPI('/alert-preferences/first-layer-support'),
  get: (): Promise<AlertPreferenceResponse[]> => fetchAPI('/alert-preferences'),
  update: (preferences: AlertPreference[]): Promise<void> => fetchAPI('/alert-preferences', {
    method: 'PUT',
    body: JSON.stringify({ preferences }),
  }),
};

export const pushNotifications = {
  getVapidKey: (): Promise<VapidKeyResponse> => fetchAPI('/push/vapid-key'),
  subscribe: (data: PushSubscriptionCreate): Promise<void> => fetchAPI('/push/subscribe', {
    method: 'POST',
    body: JSON.stringify(data),
  }),
  unsubscribe: (): Promise<void> => fetchAPI('/push/subscribe', { method: 'DELETE' }),
};

export const pushKeys = {
  /** Superadmin: replace the VAPID pair; every browser subscription must re-register. */
  rotate: (): Promise<{ status: string; public_key: string; subscriptions_invalidated: number }> =>
    fetchAPI('/push/vapid-key/rotate', { method: 'POST' }),
};

export type PushTestStatus = 'sent' | 'not_configured' | 'bad_device_token' | 'topic_mismatch' | 'auth_error' | 'other' | 'education_scope'
export interface PushTestDevice { device_id: number; status: PushTestStatus; reason: string | null; apns_id: string | null; token_fingerprint: string }
export interface PushTestResult { sent: number; total_devices: number; devices: PushTestDevice[] }

export const pushTest = {
  /** Admin: send one test notification to each phone registered to the signed-in user (ignores quiet hours). */
  send: (): Promise<PushTestResult> => fetchAPI('/push/test', { method: 'POST' }),
};

export interface TemperatureAlertSettings {
  enabled: boolean
  under_c: number
  over_c: number
  sustain_minutes: number
  warmup_minutes: number
  idle_hot_nozzle_c: number
  idle_hot_bed_c: number
  disabled_printer_ids: number[]
}

export const temperatureAlerts = {
  /** Platform admin: temperature-anomaly alert settings. */
  get: (): Promise<TemperatureAlertSettings> => fetchAPI('/config/temperature-alerts', { quiet: true }),
  update: (data: TemperatureAlertSettings): Promise<TemperatureAlertSettings> => fetchAPI('/config/temperature-alerts', {
    method: 'PUT',
    body: JSON.stringify(data),
  }),
};

/** Plain-words line for one device's test result. */
export function describePushTestDevice(device: PushTestDevice, t = english): string {
  const PUSH_TEST_COPY: Record<PushTestStatus, string> = {
    sent: t('phoneTest.sent_check_the_phone'),
    not_configured: t('phoneTest.push_unavailable'),
    bad_device_token: t('phoneTest.push_rejected'),
    topic_mismatch: t('phoneTest.push_mismatch'),
    auth_error: t('phoneTest.push_key'),
    education_scope: t('phoneTest.push_education'),
    other: t('phoneTest.push_unexpected'),
  }
  const phone = device.token_fingerprint ? t('phoneTest.phone_ending_token_fingerprint', { token_fingerprint: device.token_fingerprint }) : t('phoneTest.phone_device_id', { device_id: device.device_id })
  const reason = device.status !== 'sent' && device.reason ? ` (${device.reason})` : ''
  const status = Object.prototype.hasOwnProperty.call(PUSH_TEST_COPY, device.status) ? PUSH_TEST_COPY[device.status] : PUSH_TEST_COPY.other
  return t('phoneTest.phone_status_reason', { phone, status, reason })
}


export interface PauseReminderSettings {
  enabled: boolean
  first_hours: number
  repeat_hours: number
}

export const pauseReminders = {
  get: (): Promise<PauseReminderSettings> => fetchAPI('/config/pause-reminders', { quiet: true }),
  update: (data: { enabled: boolean; first_hours: number | null; repeat_hours: number | null }): Promise<PauseReminderSettings> =>
    fetchAPI('/config/pause-reminders', { method: 'PUT', body: JSON.stringify(data), quiet: true }),
}

export const offlineAlerts = {
  get: (): Promise<{ grace_minutes: number }> => fetchAPI('/config/printer-offline', { quiet: true }),
  update: (grace_minutes: number): Promise<{ grace_minutes: number }> =>
    fetchAPI('/config/printer-offline', { method: 'PUT', body: JSON.stringify({ grace_minutes }), quiet: true }),
}
