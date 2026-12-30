// Archive domain types

import type { FilamentSlot, NozzleSide } from './printer';
import type { PaginatedResponse } from './common';

export type RefusalParams = Record<string, string | number>
interface SettlementRefusal {
  not_settleable?: string | null
  not_settleable_text?: string | null
  not_settleable_params?: RefusalParams | null
}
export interface FilamentReason {
  reason: string | null
  reason_text?: string | null
  reason_params?: RefusalParams | null
}

export interface Archive extends SettlementRefusal {
  materials?: { material: string; grams: number | null }[];
  material?: string | null;
  material_source?: 'spool' | 'file' | 'job' | null;
  accounting_state?: string;
  accounting_reason?: string | null;
  settleable?: boolean;
  shortfall_closable?: boolean;
  shortfall_movable?: boolean;
  accounting_badge?: string | null;
  accounting_badge_text?: string | null;
  accounting_cause?: AccountingCause;
  accounting_settled?: { by: string | null; at: string } | null;
  consumption?: { spool_id: number | null; grams_used: number | null; inventory_shortfall_g?: number; shortfall_moved_g?: number; shortfall_moved_from?: number; shortfall_moved_to?: number; balance_kept?: boolean; grams_recorded?: number; slot_number?: number; measured_grams?: number | null; reason?: string; remaining_unknown?: boolean; deducted_now_g?: number }[];
  print_job_id?: number;
  outcome_answer?: import('./job').OutcomeAnswer | null;
  outcome_answer_allowed?: boolean;
  failure_correction_allowed?: boolean;
  failure_correction?: import('./job').FailureCorrection | null;
  display_name?: string | null;
  print_name: string;
  printer_display: string;
  printer_nickname: string | null;
  user_name: string | null;
  actual_duration_seconds: number | null;
  filament_used_grams: number | null;
  ams_grams?: number;
  ams_incomplete?: boolean;
  cost_estimate: number | null;
  started_at: string | null;
  id: number;
  item_name: string;
  printer_id: number | null;
  printer_name: string | null;
  status: string;
  duration_hours: number | null;
  filament_used_g: number | null;
  colors_used: string[];
  notes: string | null;
  recording_note?: string | null;
  tags: string[];
  completed_at: string | null;
  created_at: string;
  file_id: number | null;
  thumbnail_url: string | null;
  [key: string]: unknown;
}

export interface ArchiveUpdate {
  notes?: string;
  tags?: string[];
}

export interface ArchiveListParams {
  accounting?: string;
  page?: number;
  per_page?: number;
  printer_id?: number | string;
  status?: string;
  search?: string;
  start_date?: string;
  end_date?: string;
  tag?: string;
}

export interface ArchiveLogParams {
  page?: number;
  per_page?: number;
  printer_id?: number | string;
  user_id?: number | string;
  status?: string;
  search?: string;
  start_date?: string;
  end_date?: string;
  tag?: string;
}

export interface ArchiveCompareResult {
  diff: Record<string, { a: string | number | null; b: string | number | null }>;
  a: Archive;
  b: Archive;
  [key: string]: unknown;
}

// One-based file filament IDs (filaments_json.slot) and one-based printer trays.
export type AmsMapping = { source_slot: number; target_slot: number }[];

export interface ArchiveAmsRequirement {
  extruder?: 0 | 1;
  slot: number; color: string; material: string;
  diameter?: number; tool?: string; eligible?: number[]; different_colors?: number[]; selection_note?: string;
}
export interface ArchiveAmsSlot { device_status?: FilamentSlot['device_status']; nozzle?: NozzleSide | null; filament_type?: string; catalogue_name?: string | null; do_not_feed?: boolean; externally_fed?: boolean; slot: number; color: string; color_hex: string; material: string; spool_id: number | null }
export interface ArchiveAmsSuggestion { source_slot: number; target_slot: number; confidence: 'exact' | 'material_only' }

export interface ArchiveAmsPreview {
  ams_file_revision?: string;
  rack_mapping?: AmsMapping;
  planned_loads?: string[];
  required: ArchiveAmsRequirement[];
  available: ArchiveAmsSlot[];
  suggested_mapping: ArchiveAmsSuggestion[];
  /** Why this printer can't map the file's filaments; a job can still be created without a mapping. */
  file_note?: string;
  /** A material-only suggestion stays off until someone picks or confirms the slots. */
  confirm_suggestions?: boolean;
}

export interface ArchiveReprintRequest {
  printer_id?: number;
  plate_index?: number;
  ams_mapping?: { source_slot: number; target_slot: number }[];
  [key: string]: unknown;
}

// ---- Projects ----

export interface Project {
  color: string;
  archive_count: number;
  expected_parts: number | null;
  id: number;
  name: string;
  description: string | null;
  status: string;
  created_at: string;
  updated_at: string;
  archives: Archive[];
  [key: string]: unknown;
}

export interface ProjectImportResult {
  id: number
  name: string
  status: 'imported'
  archives: number
  files: number
}

export interface ProjectCreate {
  name: string;
  description?: string;
  status?: string;
}

export interface ProjectUpdate {
  name?: string;
  description?: string;
  status?: string;
}

// ---- Tags ----

export interface Tag {
  name: string;
  count: number;
}

export interface TagRenameRequest {
  old: string;
  new: string;
}

// ---- Timelapse ----

export interface TimelapseList {
  total: number; offset: number; limit: number; timelapses: Timelapse[];
}

export interface Timelapse {
  can_retry_video?: boolean;
  has_poster?: boolean;
  poster_version?: string;
  archived_at?: string;
  original?: 'present' | 'removing' | 'removed' | 'restoring';
  archive_version?: string;
  archive_reason?: string;
  needs_attention?: boolean;
  attention_reason?: string;
  leftovers?: { relative_path: string; reason: string; byte_count: number | null }[];
  id: number;
  printer_id: number;
  printer_name?: string;
  print_job_id: number | null;
  print_name: string | null;
  filename: string;
  frame_count: number;
  duration_seconds: number | null;
  file_size_mb: number | null;
  status: string;
  created_at: string;
  completed_at: string | null;
}

export interface TimelapseListParams {
  printer_id?: number | string;
  status?: string;
  limit?: number;
  offset?: number;
}

export interface TimelapseTrimRequest {
  start_seconds: number;
  end_seconds: number;
}

export interface TimelapseSpeedRequest {
  multiplier: number;
}

export interface AccountingCause { code: string; text?: string; title: string; next_step: string }
type AmountSource = 'measured' | 'sliced_estimate' | 'unknown'
type SpoolLink = 'start_snapshot' | 'confirmed_later' | 'change_pending' | 'not_known'

export interface ShortfallOptions extends FilamentReason {
  archive_id: number
  entries: { spool_id: number; grams_used: number; shortfall_g: number }[]
  suggested: { spool_id: number; fell_g: number; first_g: number; last_g: number }[]
  movable: boolean
}

export interface SettlementLine {
  slot_number: number | null; spool_id: number | null; spool_label: string | null
  grams: number | null; amount_source: AmountSource; spool_link: SpoolLink
  ams_reading_g?: number
}
export interface SettlementQueueRow extends Pick<SettlementPreview, 'archive_id' | 'job_id' | 'cause'> {
  print_name: string | null; printer_id: number | null; printer_name: string | null; completed_at: string
  later_balance: boolean; hidden_usage: boolean; lines: SettlementLine[]
  balances: { spool_id: number; balance_before: number; deduction_g: number; balance_after: number }[]
}
export interface SettlementQueue { rows: SettlementQueueRow[]; total?: number; next_after: string | null }

export interface SettlementPreview extends SettlementRefusal {
  archive_id: number; job_id: number | null; accounting_state: string; accounting_reason: string | null;
  cause: AccountingCause; settleable: boolean; not_settleable: string | null;
  grams: { measured: number | null; sliced_estimate: number | null };
  suggested: { slot_number: number | null; spool_id: number; spool_label: string; grams: number | null; remaining_g: number | null; amount_source?: AmountSource; spool_link?: SpoolLink; ams_reading_g?: number }[];
  manual_usage: { usage_id: number; spool_id: number; grams: number; used_at: string; notes: string }[];
  prior_usage: string | null;
  balance_set_after_print: { spool_id: number; at: string | null; how: string }[];
}
export type NoDeduction = 'nothing_extruded' | 'recorded_by_hand' | 'spool_not_tracked' | 'accept_existing' | 'balance_already_updated';
export interface FilamentSettlement {
  entries: { spool_id: number; grams: number }[];
  counted_usage_ids: number[]; separate_usage_ids: number[];
  no_deduction: NoDeduction | null; note: string; deduct_despite_later_balance: number[];
}
export interface AccountingSummary { unresolved: number; by_cause: { code: string; text?: string; title: string; count: number }[]; oldest_completed_at: string | null }


export interface CorrectionPreview extends FilamentReason {
  archive_id: number
  spools: (FilamentReason & {
    spool_id: number
    grams_recorded: number
    minimum_g: number
    grams_used: number
    can_correct: boolean
    correction: null | {
      by: string | null
      at: string
      grams_recorded: number
      grams_corrected: number
      balance_changed: boolean
      undo_reason: string | null
      undo_reason_text?: string | null
      undo_reason_params?: RefusalParams | null
    }
  })[]
}

export interface CorrectionResult {
  archive_id: number
  spools: (FilamentReason & { spool_id: number; grams_recorded: number; grams_corrected: number; returned_g: number; balance_changed: boolean; reason: string })[]
}
