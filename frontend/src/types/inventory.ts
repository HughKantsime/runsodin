// Inventory domain types

import type { FilamentType } from './printer';

export type SpoolStatus = 'active' | 'empty' | 'archived';

export type CustomFieldEntity = 'spool' | 'filament';
export type CustomFieldType =
  | 'text'
  | 'integer'
  | 'integer_range'
  | 'float'
  | 'float_range'
  | 'datetime'
  | 'boolean'
  | 'choice';
export type CustomFieldValue = string | number | boolean | [number, number] | string[] | null;
export type CustomFieldValues = Record<string, CustomFieldValue>;

export interface CustomFieldDefinition {
  id: number;
  entity: CustomFieldEntity;
  org_id: number | null;
  key: string;
  label: string;
  field_type: CustomFieldType;
  choices: string[] | null;
  multi_choice: boolean;
  sort_order: number;
  created_at: string | null;
  can_edit?: boolean;
}

export interface CustomFieldCreate {
  entity: CustomFieldEntity;
  key: string;
  label: string;
  field_type: CustomFieldType;
  choices?: string[] | null;
  multi_choice?: boolean;
  sort_order?: number;
}

export interface CustomFieldUpdate {
  label?: string;
  choices?: string[];
  sort_order?: number;
  force?: boolean;
}

export interface PurchaseInput {
  currency: 'USD' | 'EUR' | 'GBP' | 'CAD' | 'AUD' | 'JPY' | 'CHF' | 'NZD';
  price: string;
  net_weight_g: string;
}
export type PurchaseEvidence =
  | { state: 'unavailable'; can_write: false }
  | { state: 'no_record'; can_write: false }
  | { state: 'unknown'; can_write: boolean; revision: number }
  | { state: 'recorded'; can_write: boolean; revision: number; evidence_nonce: string;
      currency: PurchaseInput['currency']; price_decimal: string; net_weight_g_decimal: string;
      weight_basis: string; provenance: string; recorded_at: string };

// ---- Spool ----

export interface SpoolTag {
  uid: string;
  label: string | null;
}

export interface OpenPrintTag extends FilamentRecordFields {
  name?: string;
  brand?: string;
  material: string | null;
  material_abbreviation?: string;
  color_hex?: string;
  diameter_assumed: boolean;
  remaining_weight_g: number | null;
  nominal_weight_g?: number;
  actual_weight_g?: number;
  preheat_temp_c?: number;
  ignored_values: number;
}

export type TagSource =
  | { reader_id: string; expected_scanned_at: string }
  | { uid: string; payload_b64: string; format?: 'openprinttag' | 'openprinttag-ndef' };

export interface CreateFromTagChoices {
  filament_id?: number;
  create_filament?: boolean;
  material?: string;
  initial_weight_g: number | null;
  remaining_weight_g: number | null;
  spool_weight_g: number | null;
}

export interface TagScanEntry {
  tag?: OpenPrintTag;
  reader_id: string;
  uid: string;
  scanned_at: string;
  matched_spool_id: number | null;
}

export interface LastTagScanResponse extends TagScanEntry {
  readers?: TagScanEntry[];
}

export interface TagScanResult {
  tag?: OpenPrintTag;
  tag_error?: string;
  uid: string;
  matched_spool_id: number | null;
  spool: SpoolLookup | null;
  known: boolean;
}

export interface PrinterTrayReading {
  grams: number
  nominal_g: number | null
  observed_at: string
  printer_id: number
  disagrees: boolean
}

export interface Spool {
  org_id?: number | null;
  printer_reading?: PrinterTrayReading
  id: number;
  color_name?: string | null
  filament_id: number;
  qr_code: string | null;
  rfid_tag: string | null;
  color_hex: string | null;
  initial_weight_g: number;
  remaining_weight_g: number;
  spool_weight_g: number;
  price: number | null;
  purchase_date: string | null;
  vendor: string | null;
  lot_number: string | null;
  status: SpoolStatus;
  sealed: boolean;
  org_write_allowed?: boolean;
  location_printer_id: number | null;
  location_slot: number | null;
  storage_location: string | null;
  notes: string | null;
  pa_profile: string | null;
  low_stock_threshold_g: number;
  spoolman_spool_id: number | null;
  created_at: string;
  updated_at: string;
  percent_remaining: number;
  /** Server flag: remaining_weight_g below this spool's low_stock_threshold_g. */
  is_low_stock?: boolean | null;
  filament_name: string | null;
  filament_material: string | null;
  filament_brand: string | null;
  filament_color_hex: string | null;
  remaining_length_mm?: number | null;
  used_length_mm?: number | null;
  can_use_by_length?: boolean;
  custom_fields?: CustomFieldValues;
  tags?: SpoolTag[];
}

export interface SpoolLookup {
  id: number;
  qr_code: string;
  brand: string | null;
  name: string | null;
  material: string | null;
  color_hex: string | null;
  remaining_weight: number | null;
  initial_weight: number | null;
  remaining_length_mm: number | null;
  used_length_mm: number | null;
  can_use_by_length: boolean;
  custom_fields?: CustomFieldValues;
  location_printer_id: number | null;
  location_slot: number | null;
  tags?: SpoolTag[];
}

export interface SpoolCreate {
  purchase_evidence?: PurchaseInput;
  color_name?: string | null
  filament_id: number;
  qr_code?: string;
  rfid_tag?: string;
  color_hex?: string;
  initial_weight_g?: number;
  remaining_weight_g?: number;
  spool_weight_g?: number;
  price?: number;
  purchase_date?: string;
  vendor?: string;
  lot_number?: string;
  status?: SpoolStatus;
  location_printer_id?: number;
  location_slot?: number;
  storage_location?: string;
  notes?: string;
  pa_profile?: string;
  low_stock_threshold_g?: number;
  spoolman_spool_id?: number;
  custom_fields?: CustomFieldValues;
}

export interface SpoolUpdate {
  color_name?: string | null;
  id: number;
  remaining_weight_g?: number;
  status?: SpoolStatus;
  location_printer_id?: number;
  location_slot?: number;
  storage_location?: string;
  notes?: string;
  pa_profile?: string;
  low_stock_threshold_g?: number;
  rfid_tag?: string;
  color_hex?: string;
  custom_fields?: CustomFieldValues;
}

export interface SpoolLoadRequest {
  id: number;
  printer_id: number;
  slot_number: number;
}

export interface SpoolUnloadRequest {
  id: number;
  storage_location?: string;
}

export interface SpoolUseRequest {
  id: number;
  weight_used_g?: number;
  length_mm?: number;
  notes?: string;
}

export interface SpoolScanAssignRequest {
  qr_code: string;
  printer_id: number;
  slot: number;
}

export interface SpoolDryingRequest {
  duration_hours: number;
  method?: string;
  temp_c?: number;
  notes?: string;
}

export interface SpoolDryingRecord {
  id: number;
  spool_id: number;
  duration_hours: number;
  method: string;
  temp_c: number | null;
  notes: string | null;
  dried_at: string;
}

export interface SpoolListFilters {
  q?: string;
  sort?: string;
  material?: string | string[];
  brand?: string | string[];
  storage_location?: string | string[];
  lot_number?: string | string[];
  sealed?: string;
  low_stock?: string;
  color?: string;
  color_distance?: string;
  status?: string;
  printer_id?: number | string;
  org_id?: number;
  tag?: string;
  custom?: Record<string, string | string[]>;
}

// ---- Filament Library ----

export type MultiColorDirection = 'coaxial' | 'longitudinal';

export interface FilamentRecordFields {
  density_g_cm3?: number | null;
  diameter_mm?: number | null;
  net_weight_g?: number | null;
  empty_spool_weight_g?: number | null;
  nozzle_temp_min_c?: number | null;
  nozzle_temp_max_c?: number | null;
  bed_temp_min_c?: number | null;
  bed_temp_max_c?: number | null;
  chamber_temp_c?: number | null;
  drying_temp_c?: number | null;
  drying_hours?: number | null;
  article_number?: string | null;
  finish?: string | null;
  pattern?: string | null;
  translucent?: boolean | null;
  glow?: boolean | null;
  multi_color_hexes?: string[] | null;
  multi_color_direction?: MultiColorDirection | null;
  custom_fields?: CustomFieldValues;
}

export interface Filament extends FilamentRecordFields {
  catalogue_type?: string | null;
  catalogue_code?: string | null;
  catalogue_colors?: string[] | null;
  id: number;
  brand: string;
  name: string;
  material: string;
  color_hex: string | null;
  cost_per_gram: number | null;
  is_custom: boolean;
  created_at: string;
}

export interface FilamentCreate extends FilamentRecordFields {
  brand: string;
  name: string;
  material?: string;
  color_hex?: string;
  cost_per_gram?: number | null;
  is_custom?: boolean;
}

export interface FilamentUpdate extends FilamentRecordFields {
  id: number;
  brand?: string;
  name?: string;
  material?: string;
  color_hex?: string;
  cost_per_gram?: number | null;
}

// ---- Consumables ----

export interface Consumable {
  managed_material?: boolean
  id: number;
  name: string;
  sku: string | null;
  unit: string;
  cost_per_unit: number;
  current_stock: number;
  min_stock: number;
  vendor: string | null;
  notes: string | null;
  status: string;
  created_at: string;
  updated_at: string;
  is_low_stock: boolean | null;
}

export interface ConsumableCreate {
  name: string;
  sku?: string;
  unit?: string;
  cost_per_unit?: number;
  current_stock?: number;
  min_stock?: number;
  vendor?: string;
  notes?: string;
  status?: string;
}

export interface ConsumableUpdate {
  name?: string;
  sku?: string;
  unit?: string;
  cost_per_unit?: number;
  current_stock?: number;
  min_stock?: number;
  vendor?: string;
  notes?: string;
  status?: string;
}

export interface ConsumableAdjust {
  quantity: number;
  type: 'restock' | 'deduct';
  notes?: string;
}
