export interface InstalledNozzle {
  mounted?: boolean
  virtual_slot_id?: number
  nozzle_id?: number; position?: number; type?: string | null
  extruder?: number; side: string; diameter: number | null; flow: string | null
  material: string | null; wear: number | null; observed_at: string; present?: boolean | null
}

// Printer domain types

export type FilamentType =
  | 'empty'
  | 'Unknown'
  | 'PLA'
  | 'PETG'
  | 'ABS'
  | 'ASA'
  | 'TPU'
  | 'PA'
  | 'PC'
  | 'PVA'
  | 'OTHER'
  | 'PLA_SUPPORT'
  | 'PLA_CF'
  | 'PETG_CF'
  | 'NYLON_CF'
  | 'NYLON_GF'
  | 'PC_ABS'
  | 'PC_CF'
  | 'SUPPORT'
  | 'HIPS'
  | 'PPS'
  | 'PPS_CF'
  | 'ASA_AERO'
  | 'ASA_CF'
  | 'PET_CF'
  | 'PPA_CF'
  | 'TPU_AMS'
  | 'PCTG';

// ---- Filament Slots ----

export type NozzleSide = 'left' | 'right';

export interface FilamentSlot {
  device_status?: 'ready' | 'empty' | 'runout' | 'moving' | 'unreported' | null;
  reported_by_printer?: boolean;
  nozzle?: NozzleSide | null;
  printer_reading?: import('./inventory').PrinterTrayReading
  externally_fed?: boolean
  mapping_status?: string | null;
  rack_filament?: { id: number; source?: 'printer'; type?: string; preset?: string | null; color?: string | null; observed_at: string } | null
  catalogue_name?: string | null;
  catalogue_choices?: { id: number; name: string }[];
  do_not_feed?: boolean;
  do_not_feed_note?: string | null;
  id: number;
  printer_id: number;
  slot_number: number;
  filament_type: FilamentType;
  color: string | null;
  color_hex: string | null;
  spoolman_spool_id: number | null;
  assigned_spool_id: number | null;
  spool_confirmed: boolean | null;
  loaded_at: string | null;
  remaining: number | null;
  /** Grams left on the assigned spool. */
  remaining_weight?: number | null;
  spool_change_pending?: boolean;
  observed_state?: string | null;
  preset_id?: string | null;
  preset?: string | null;
  brand?: string | null;
  material_type: string | null;
}

export interface FilamentSlotUpdate {
  do_not_feed?: boolean;
  do_not_feed_note?: string | null;
  filament_type?: FilamentType;
  color?: string;
  color_hex?: string;
  spoolman_spool_id?: number | null;
  assigned_spool_id?: number | null;
  spool_confirmed?: boolean | null;
}

// ---- Printer ----

export type PrintControlAction = 'pause' | 'resume' | 'stop'
export interface Printer {
  plug_type?: string;
  bed_clear_minutes?: number | null;
  wait_for_plate_clear?: boolean;
  telemetry_at?: string | null;
  mc_percent?: number | null;
  mc_remaining_time?: number | null;
  layer_num?: number | null;
  total_layer_num?: number | null;
  speed_level?: number | null;
  speed_percent?: number | null;
  pending_control?: { action: PrintControlAction; sent_at: string; deadline_at: string } | null;
  unproven_controls?: PrintControlAction[];
  unavailable_controls?: PrintControlAction[];
  training_warnings?: string[];
  feeding_slot?: number | null;
  /** With 'unsupported', ODIN does not show the feeding slot for this printer model. */
  feeding_state?: 'ams_slot' | 'external_spool' | 'none' | 'unknown' | 'unsupported';
  feeding_observed_at?: string | null;
  ams_drying?: Array<AmsDryingReading & { unit: number; label?: string | null }>;
  ams_humidity?: { level: number | null; percent: number | null };
  chamber_temp?: number | null;
  firmware_version?: string | null;
  firmware_since?: string | null;
  firmware_update?: string | null;
  real_print_times?: { factor: number; samples: number; used_for_planning?: boolean } | null;
  last_print_outcome?: { print_id: number; answer: 'good' | 'reject' | null; by: string | null; at: string | null; allowed: boolean; reason_label?: string | null } | null;
  plate_clear?: { needed: boolean; has_waiting_job: boolean; releases_job: { id: number; name: string } | null; last_print_ended_at: string | null } | null;
  plate_clear_confirmed_at?: string | null;
  ace_status?: string | null;
  // Reported by GET /api/printers; null for a manual printer (no api_type).
  support_source?: string | null;
  support_level?: 'supported' | 'experimental' | 'unsupported' | null;
  unidentified_rack?: boolean;
  experimental_actions_enabled?: boolean;
  experimental_send_jobs?: boolean;
  current_print_display_name?: string | null;
  availability?: { available: boolean; until: string | null } | null;
  maintenance?: import('../api/printerMaintenance').MaintenanceState;
  id: number;
  name: string;
  model: string | null;
  slot_count: number;
  is_active: boolean;
  api_type: string | null;
  api_host: string | null;
  /** Effective camera URL (configured, or generated for Bambu X1C/X1E/H2D), credentials masked. */
  camera_url: string | null;
  camera_enabled?: boolean;
  org_write_allowed?: boolean;
  dispatch_needs_recovery?: boolean;
  camera_source?: 'configured' | 'auto' | null;
  nickname: string | null;
  bed_temp: number | null;
  bed_target_temp: number | null;
  nozzle_temp: number | null;
  nozzle_target_temp: number | null;
  gcode_state: string | null;
  state_needs_attention?: boolean;
  display_state?: 'offline' | 'needs_attention' | 'paused' | 'printing' | 'busy' | 'ready' | 'unknown';
  print_stage: string | null;
  hms_errors: string | null;
  lights_on: boolean | null;
  nozzle_type: string | null;
  nozzle_diameter: number | null;
  fan_speed: number | null;
  installed_nozzles?: InstalledNozzle[] | null;
  bed_x_mm: number | null;
  bed_y_mm: number | null;
  last_seen: string | null;
  planning_skipped_hours?: number | null;
  connection_issue?: 'auth' | 'no_free_slot' | null;
  total_print_hours: number | null;
  total_print_count: number | null;
  hours_since_maintenance: number | null;
  prints_since_maintenance: number | null;
  last_error_code: string | null;
  last_error_message: string | null;
  last_error_at: string | null;
  camera_discovered: boolean | null;
  tags: string[];
  timelapse_enabled: boolean;
  machine_type: string | null;
  filament_slots: FilamentSlot[];
  loaded_colors: string[];
  shared: boolean;
  org_id: number | null;
  has_api_key: boolean;
  created_at: string | null;
  updated_at: string;
}

export interface PrinterCreate {
  bed_clear_minutes?: number | null;
  wait_for_plate_clear?: boolean;
  name: string;
  model?: string;
  slot_count?: number;
  is_active?: boolean;
  api_type?: string;
  api_host?: string;
  api_key?: string;
  camera_url?: string;
  nickname?: string;
  tags?: string[];
  timelapse_enabled?: boolean;
  shared?: boolean;
  initial_slots?: Array<{
    slot_number: number;
    filament_type?: FilamentType;
    color?: string;
    color_hex?: string;
  }>;
}

export interface PrinterUpdate {
  bed_clear_minutes?: number | null;
  wait_for_plate_clear?: boolean;
  name?: string;
  model?: string;
  slot_count?: number;
  is_active?: boolean;
  api_type?: string;
  api_host?: string;
  api_key?: string;
  camera_url?: string;
  nickname?: string;
  tags?: string[];
  timelapse_enabled?: boolean;
  shared?: boolean;
  bed_x_mm?: number;
  bed_y_mm?: number;
}

export interface PrinterSummary {
  id: number;
  name: string;
  model: string | null;
  is_active: boolean;
  loaded_colors: string[];
}

// ---- Nozzle Lifecycle ----

export interface NozzleInstall {
  nozzle_type?: string;
  nozzle_diameter?: number;
  notes?: string;
}

export interface NozzleLifecycle {
  id: number;
  printer_id: number;
  nozzle_type: string | null;
  nozzle_diameter: number | null;
  notes: string | null;
  installed_at: string;
  removed_at: string | null;
  print_hours_accumulated: number | null;
  print_count: number | null;
}

// ---- Telemetry ----

export interface TelemetryDataPoint {
  recorded_at: string;
  bed_temp: number | null;
  nozzle_temp: number | null;
  bed_target: number | null;
  nozzle_target: number | null;
  fan_speed: number | null;
}

export interface HmsErrorHistoryEntry {
  id: number;
  printer_id: number;
  code: string;
  message: string | null;
  severity: string;
  source: string;
  occurred_at: string;
}

export interface HmsHistoryResponse {
  entries: HmsErrorHistoryEntry[];
  frequency: Record<string, number>;
  total: number;
}

// ---- Maintenance ----

export type MaintenanceTarget = 'all' | 'models' | 'printers';

export interface MaintenanceTask {
  id: number;
  name: string;
  description: string | null;
  printer_model_filter: string | null;
  applies_to: MaintenanceTarget | null;
  applies_to_values: (string | number)[] | null;
  applies_to_summary?: { count: number; printer_names?: string[]; hidden_printer_count?: number };
  interval_print_hours: number | null;
  display_interval_print_hours: number | null;
  display_interval_filament_g: number | null;
  interval_days: number | null;
  interval_print_count: number | null;
  interval_filament_g: number | null;
  estimated_cost: number;
  estimated_downtime_min: number;
  is_active: boolean;
  created_at: string;
}

export interface MaintenanceTaskCreate {
  name: string;
  description?: string;
  printer_model_filter?: string | null;
  applies_to?: MaintenanceTarget | null;
  applies_to_values?: (string | number)[] | null;
  interval_print_hours?: number;
  interval_days?: number;
  interval_print_count?: number | null;
  interval_filament_g?: number | null;
  estimated_cost?: number;
  estimated_downtime_min?: number;
  is_active?: boolean;
}

export interface MaintenanceTaskUpdate {
  name?: string;
  description?: string;
  printer_model_filter?: string | null;
  applies_to?: MaintenanceTarget | null;
  applies_to_values?: (string | number)[] | null;
  interval_print_hours?: number;
  interval_days?: number;
  interval_print_count?: number | null;
  interval_filament_g?: number | null;
  estimated_cost?: number;
  estimated_downtime_min?: number;
  is_active?: boolean;
}

export interface MaintenanceLog {
  id: number;
  printer_id: number;
  task_id: number | null;
  task_name: string;
  performed_by: string | null;
  notes: string | null;
  cost: number;
  downtime_minutes: number;
  print_hours_at_service: number;
  print_count_at_service: number | null;
  filament_g_at_service: number | null;
  performed_at: string;
}

export interface MaintenanceLogCreate {
  printer_id: number;
  task_id?: number;
  task_name: string;
  performed_by?: string;
  notes?: string;
  cost?: number;
  downtime_minutes?: number;
  print_hours_at_service?: number;
  /** Back-dated service time (ISO date or datetime). Omit for now. Not in the future, not before 2020-01-01. */
  performed_at?: string;
}

// ---- Smart Plug ----

interface PlugWarnings {
  last_skip?: string | null;
  cooldown_notice?: string | null;
  power_mismatch?: boolean;
}

/** Wire shape of GET/PUT /printers/{id}/plug. Omitted PUT fields keep their stored values. */
export interface PlugConfig extends PlugWarnings {
  type: 'tasmota' | 'homeassistant' | 'mqtt' | null;
  /** Tasmota IP or Home Assistant URL. */
  host?: string | null;
  /** Home Assistant entity id, or the MQTT topic for MQTT plugs. */
  entity_id?: string | null;
  energy_source?: string | null;
  /** Write-only Home Assistant token; never returned by GET. */
  auth_token?: string;
  auto_on?: boolean;
  auto_off?: boolean;
  cooldown_minutes?: number;
  power_state?: boolean | null;
  energy_kwh?: number;
  configured?: boolean;
}

export interface PlugEnergyData {
  total_kwh: number;
  power_w: number | null;
  voltage: number | null;
  current: number | null;
}

export interface PlugState extends PlugWarnings {
  power_state: boolean | null;
}

// ---- AMS Environment ----

export interface AmsEnvironmentData {
  labels?: Record<string, string>
  printer_id: number;
  hours: number;
  humidity_unit?: 'level' | 'unknown';
  units: Record<string, Array<{
    time: string;
    temperature: number | null;
    humidity: number | null;
    humidity_percent?: number | null;
  }>>;
}

export interface AmsDryingReading {
  status: 'off' | 'checking' | 'drying' | 'cooling' | 'stopping' | 'error' | 'heat_out_of_control';
  minutes_left: number | null;
  target_temp_c: number | null;
  filament: string | null;
}

export type DryingControl = { stop: true; hardware_id?: number } | {
  hardware_id: number
  stop?: false
  reason: string | null
  filament?: string
  temp_c?: number
  hours?: number
  max_hours?: number
}

export interface AmsCurrentData {
  can_stop_drying: boolean;
  units: Array<{
    drying?: AmsDryingReading | null;
    drying_control?: DryingControl;
    recorded_at: string;
    label?: string;
    unit: number;
    temperature: number | null;
    humidity: number | null;
    humidity_percent?: number | null;
  }>;
}

// ---- Connection Test ----

export interface ConnectionTestRequest {
  serial?: string;
  access_code?: string;
  api_type: string;
  api_host: string;
  api_key?: string;
}

export interface ConnectionTestResult {
  state?: string;
  bed_temp?: number;
  detail?: string;
  model?: string | null;
  ams_slots?: number;
  ams_ht_slots?: number;
  success: boolean;
  message: string;
  /** Failed test: the server's sentence, and why (see CONNECTION_FAILURE_REASONS). */
  error?: string;
  reason?: string;
  printer_info?: Record<string, unknown>;
}

// ---- Camera ----

export interface Camera {
  nickname?: string | null;
  model?: string | null;
  id: number;
  name: string | null;
  camera_enabled: boolean;
  has_camera: boolean;
  display_order: number;
}

export interface PrintObject {
  id: string;
  number: number;
  name: string | null;
  state: 'printing' | 'skipped';
  skippable: boolean;
  bounds: { x: number; y: number; w: number; h: number } | null;
  outline: null;
}

export interface PrintObjects {
  printer_id: number;
  supported: boolean;
  reason_code: string | null;
  reason: string | null;
  retry_after_seconds: number | null;
  experimental: boolean;
  source: 'bambu_3mf' | null;
  print: { print_job_id: number; job_id: number | null; name: string | null; plate: number | null } | null;
  skipped_reported: boolean;
  current_object_id: string | null;
  can_skip: boolean;
  max_selectable: number;
  picture: { available: boolean; aspect: number | null; front_edge: 'bottom' | null };
  objects: PrintObject[];
}

export interface SkipObjectsReceipt {
  success: boolean;
  outcome: 'accepted' | 'nothing_to_send';
  sent: string[];
  already_skipped: string[];
  message: string;
}
