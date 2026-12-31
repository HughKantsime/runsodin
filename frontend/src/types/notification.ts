// Notification domain types

export const alertTypeLabels = {
  print_started: 'Print started',
  print_complete: 'Print complete',
  print_failed: 'Print failed',
  print_paused: 'Print paused',
  print_cancelled: 'Print cancelled',
  printer_error: 'Printer errors',
  printer_offline: 'Printer offline',
  spool_low: 'Spool Low',
  maintenance_overdue: 'Maintenance due',
  job_submitted: 'Job submitted',
  job_approved: 'Job approved',
  job_rejected: 'Job rejected',
  spaghetti_detected: 'Spaghetti detected',
  first_layer_issue: 'First layer issue',
  detachment_detected: 'Print detached',
  first_layer_done: 'First layer done',
  bed_cooled: 'Bed cooled',
  queue_added: 'Job queued',
  queue_skipped: 'Job skipped',
  queue_failed_start: 'Job failed to start',
  audit_integrity: 'Audit integrity',
  system: 'System alerts',
} as const

export type AlertType = keyof typeof alertTypeLabels

export type AlertSeverity = 'info' | 'warning' | 'critical';

export interface Alert {
  id: number;
  user_id: number;
  alert_type: AlertType;
  severity: AlertSeverity;
  title: string;
  message: string | null;
  condition_active?: boolean | null;
  is_read: boolean;
  is_dismissed: boolean;
  printer_id: number | null;
  job_id: number | null;
  spool_id: number | null;
  metadata_json: Record<string, unknown> | null;
  created_at: string;
  printer_name: string | null;
  job_name: string | null;
  spool_name: string | null;
}

export interface AlertSummary {
  print_paused: number;
  print_failed: number;
  spool_low: number;
  maintenance_overdue: number;
  total: number;
}

export interface UnreadCount {
  unread_count: number;
}

export interface AlertListParams {
  /** Latest undismissed pause/error per active printer; independent of history paging. */
  needs_you?: boolean;
  dashboard?: boolean;
  current_only?: boolean;
  severity?: AlertSeverity;
  alert_type?: AlertType;
  is_read?: boolean;
  /** true = only dismissed, false = only not dismissed; omitted = not dismissed unless include_dismissed */
  is_dismissed?: boolean;
  include_dismissed?: boolean;
  limit?: number;
  offset?: number;
  before_created_at?: string;
  before_id?: number;
}

export interface AlertPreference {
  alert_type: AlertType;
  in_app: boolean;
  browser_push: boolean;
  email: boolean;
  threshold_value: number | null;
}

export interface AlertPreferenceResponse extends AlertPreference {
  id: number;
  user_id: number;
}

export interface AlertPreferencesUpdate {
  preferences: AlertPreference[];
}

// ---- Push Notifications ----

export interface VapidKeyResponse {
  public_key: string;
}

export interface PushSubscriptionCreate {
  endpoint: string;
  p256dh_key: string;
  auth_key: string;
}

// ---- SMTP ----

export interface SmtpConfig {
  auth: 'password' | 'microsoft365';
  tenant_id: string;
  client_id: string;
  client_secret: string;
  enabled: boolean;
  host: string;
  port: number;
  username: string;
  password: string;
  from_address: string;
  use_tls: boolean;
  encryption: 'starttls' | 'implicit';
  verify_certificate?: boolean;
  ca_certificate: string;
  /** Application URL used in emailed links (password reset). */
  base_url?: string;
}

export interface SmtpConfigResponse {
  auth: SmtpConfig['auth'];
  tenant_id: string;
  client_id: string;
  client_secret_set: boolean;
  enabled: boolean;
  host: string;
  port: number;
  username: string;
  password_set: boolean;
  from_address: string;
  use_tls: boolean;
  encryption?: SmtpConfig['encryption'];
  encryption_stored?: boolean;
  verify_certificate: boolean | null;
  verify_certificate_inferred?: boolean;
  ca_certificate: string;
  base_url: string;
}
