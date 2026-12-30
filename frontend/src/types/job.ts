// Job domain types

import type { FilamentType, PrinterSummary } from './printer';

export type JobStatus =
  | 'submitted'
  | 'rejected'
  | 'pending'
  | 'scheduled'
  | 'printing'
  | 'paused'
  | 'completed'
  | 'failed'
  | 'cancelled';

export interface ModelSummary {
  id: number;
  name: string;
}

type PrintCounts = { completed: number; failed: number; stopped: number }

export interface Job {
  name_match?: {
    file_id: number;
    file_name: string;
    model_id: number | null;
    model_name: string | null;
  } | null;
  file_print_record?: PrintCounts & {
    total: number;
    last_failed_reason: string | null;
    on_this_printer: PrintCounts | null;
  };
  ams_slot_nozzles?: { source_index: number; slot_number: number; nozzle: 'left' | 'right' | null }[];
  display_name?: string | null;
  ams_mapping?: number[] | null;
  ams_preview?: import("./archive").ArchiveAmsPreview | null;
  ams_mapping_editable?: boolean;
  manual_print_id?: number | null;
  manual_print_name?: string | null;
  dispatch_unavailable?: boolean;
  print_file_missing?: boolean;
  next_on_printer?: 'next' | 'waiting';
  experimental_manual_dispatch?: boolean;
  experimental_dispatch_disabled_reason?: string;
  move_printer_ids?: number[] | null;
  id: number;
  item_name: string;
  model_id: number | null;
  quantity: number | null;
  priority: number;
  duration_hours: number | null;
  colors_required: string | null;
  filament_type: FilamentType | null;
  notes: string | null;
  hold: boolean | null;
  due_date: string | null;
  not_before?: string | null;
  required_tags: string[];
  target_type: string | null;
  target_filter: string | null;
  status: JobStatus;
  printer_id: number | null;
  scheduled_start: string | null;
  scheduled_end: string | null;
  actual_start: string | null;
  actual_end: string | null;
  match_score: number | null;
  is_locked: boolean | null;
  created_at: string;
  updated_at: string;
  colors_list: string[];
  effective_duration: number | null;
  estimated_cost: number | null;
  suggested_price: number | null;
  model_revision_id: number | null;
  order_item_id: number | null;
  order_id: number | null;
  order_label: string | null;
  quantity_on_bed: number | null;
  queue_position: number | null;
  pinned_printer_id: number | null;
  pinned_printer_issue: 'pinned_printer_missing' | 'pinned_printer_inactive' | 'pinned_printer_deleted'
    | 'pinned_printer_inaccessible' | 'pinned_target_invalid' | null;
  outcome_correction_blocked?: boolean;
  no_start_state?: 'needs_check' | 'recorded';
  printer_has_dispatch_claim?: boolean;
  /** Why a queued job is not printing; computed by the server on GET /jobs and GET /jobs/{id}. */
  waiting_reason?: {
    code: 'awaiting_approval' | 'on_hold' | 'needs_filament_mapping' | 'printer_offline' | 'plug_wake_failed' | 'printer_offline_long' | 'printer_busy'
      | 'quiet_hours' | 'staggered_start' | 'plate_clear' | 'scheduled_later' | 'printer_reserved'
      | 'outside_available_hours' | 'longer_than_available_hours' | 'circuit_limit' | 'no_printer_can_run_it' | 'dispatch_refused' | (string & {});
    detail?: string | null;
    circuit_name?: string;
    hours?: number;
    nozzle?: { required: string; installed: string; scope?: 'loaded' };
    until?: string | null;
    ahead?: number | null;
    /** Present only when the caller may open the printer. */
    printer_id?: number | null;
  } | null;
  submitted_by: number | null;
  approved_by: number | null;
  approved_at: string | null;
  rejected_reason: string | null;
  charged_to_org_id: number | null;
  fail_reason: string | null;
  fail_notes: string | null;
  expected_end?: string | null;
  finish_attended?: boolean | null;
  ready_at?: string | null;
  deadline_state?: 'late' | 'tight' | null;
  printer: PrinterSummary | null;
  model: ModelSummary | null;
}

export interface JobCreate {
  item_name: string;
  model_id?: number;
  quantity?: number;
  priority?: number | string;
  duration_hours?: number;
  colors_required?: string;
  filament_type?: FilamentType;
  notes?: string;
  hold?: boolean;
  due_date?: string | null;
  not_before?: string | null;
  hold_start_until_due?: boolean;
  required_tags?: string[];
  target_type?: string;
  target_filter?: string;
  printer_id?: number | null;
  model_revision_id?: number;
}

export interface JobUpdate {
  // Entries, or the stored vector Job.ams_mapping serves (round-trips unchanged).
  ams_file_revision?: string;
  ams_mapping?: { source_slot: number; target_slot: number }[] | number[] | null;
  item_name?: string;
  model_id?: number;
  quantity?: number;
  priority?: number;
  /** Refused by PATCH (422): status moves only through the lifecycle and approval routes. */
  status?: JobStatus;
  /** The scheduler's assignment, never a pin. On a pinned job it must equal the pin (else 409). */
  printer_id?: number;
  scheduled_start?: string;
  scheduled_end?: string;
  duration_hours?: number;
  colors_required?: string;
  filament_type?: FilamentType;
  notes?: string;
  hold?: boolean;
  is_locked?: boolean;
  due_date?: string | null;
  not_before?: string | null;
  hold_start_until_due?: boolean;
  /** The only field that changes a pin: a printer id pins, null clears a specific pin. */
  pinned_printer_id?: number | null;
}

export interface JobSummary {
  display_name?: string | null;
  id: number;
  item_name: string;
  status: JobStatus;
  priority: number;
  printer_id: number | null;
  printer_name: string | null;
  scheduled_start: string | null;
  scheduled_end: string | null;
  duration_hours: number | null;
  colors_list: string[];
  match_score: number | null;
  finish_attended?: boolean | null;
  ready_at?: string | null;
  deadline_state?: 'late' | 'tight' | null;
}

// ---- Scheduler ----

export interface ScheduleResult {
  success: boolean;
  run_id: number;
  scheduled: number;
  skipped: number;
  setup_blocks: number;
  message: string;
  jobs: JobSummary[];
}

// ---- Timeline ----

export interface TimelineSlot {
  display_name?: string | null;
  start: string;
  end: string;
  printer_id: number;
  printer_name: string;
  job_id: number | null;
  item_name: string | null;
  status: JobStatus | null;
  mqtt_job_id: number | null;
  is_setup: boolean;
  colors: string[];
  finish_attended?: boolean | null;
  ready_at?: string | null;
  deadline_state?: 'late' | 'tight' | null;
}

export interface TimelineWindow {
  start: string;
  end: string;
}

export interface PrinterReservation {
  id: number
  printer_id: number
  starts_at: string
  ends_at: string
  org_id: number | null
  reserved_for_user_id: number | null
  holder: string
  note: string
  can_cancel: boolean
}

export interface TimelineResponse {
  reservations?: PrinterReservation[]
  reservations_enabled?: boolean
  reservations_mode?: 'all' | 'maintenance' | null
  farm_timezone?: string
  start_date: string;
  end_date: string;
  slot_duration_minutes: number;
  printers: PrinterSummary[];
  slots: TimelineSlot[];
  attended_hours_enabled?: boolean;
  attended_windows?: TimelineWindow[];
  unavailable?: { printer_id: number; starts_at: string; ends_at: string }[];
}

// ---- Print Jobs (MQTT tracked) ----

export type OutcomeAnswer = { answer: 'good' | 'reject'; by: string; at: string }

export interface PrintJob {
  ended_at?: string | null;
  energy_kwh?: number | null;
  energy_cost?: number | null;
  carbon_g?: number | null;
  remaining_minutes?: number | null;
  scheduled_job_id?: number | null;
  outcome_answer?: OutcomeAnswer | null;
  outcome_answer_allowed?: boolean;
  failure_correction_allowed?: boolean;
  failure_correction?: FailureCorrection | null;
  awaiting_confirmation?: boolean;
  recording_note?: string;
  duration_verified?: boolean;
  usage_verified?: boolean;
  display_name?: string | null;
  progress_percent: number | null;
  error_code: string | null;
  id: number;
  printer_id: number | null;
  printer_name: string;
  job_id: number | null;
  filename: string | null;
  job_name: string | null;
  status: string;
  progress: number;
  started_at: string | null;
  completed_at: string | null;
  duration_seconds: number | null;
  print_duration_seconds: number | null;
  duration_minutes: number | null;
  filament_used_g: number | null;
  [key: string]: unknown;
}

export interface PrintJobStats {
  total: number;
  completed: number;
  failed: number;
  avg_duration_hours: number | null;
  [key: string]: unknown;
}

// ---- Print Files ----

export interface PrintFile {
  display_name?: string | null;
  ams_preview?: import("./archive").ArchiveAmsPreview | null;
  thumbnail_b64: string | null;
  project_name: string;
  print_time_formatted: string;
  total_weight_grams: number | null;
  id: number;
  filename: string;
  file_size: number | null;
  uploaded_at: string;
  metadata: Record<string, unknown> | null;
  [key: string]: unknown;
}

// ---- Presets ----

export interface Preset {
  id: number;
  name: string;
  [key: string]: unknown;
}

export interface PresetCreate {
  [key: string]: unknown;
}

// ---- Job Move ----

export interface JobMoveRequest {
  printer_id: number;
  scheduled_start?: string;
}

// ---- Failure Logging ----

export interface FailureReason {
  id: number;
  name: string;
  [key: string]: unknown;
}

export interface JobFailureUpdate {
  fail_reason: string;
  fail_notes?: string;
}

// ---- Approval ----

export interface ApprovalSetting {
  require_job_approval: boolean;
}

export interface RecentTerminalJob {
  display_name?: string | null;
  id: number;
  item_name: string;
  status: 'completed' | 'failed';
  actual_end: string | null;
  duration_seconds: number | null;
  printer_name: string | null;
  model_name: string | null;
  fail_reason: string | null;
  thumbnail_data: string | null;
}

export interface FailureCorrection {
  by: string; at: string; reason_label: string; note: string;
}
