import { fetchAPI, downloadBlob } from './client'

export type FieldKind = 'text' | 'number' | 'date' | 'choice'
export interface FieldDefinition {
  key?: string
  label: string
  kind: FieldKind
  choices?: string[] | null
  required: boolean
  retired: boolean
}
export interface FieldSettings { org_id: number; fields: FieldDefinition[]; layout?: string[] | null; reset_layout?: boolean }
export interface FieldValue {
  key: string; label: string; type: FieldKind; value: string; entered_by: number | null; entered_at: string
}
export interface TraceabilityRecord {
  custom_fields?: FieldValue[]
  custom_field_definitions?: (FieldDefinition & { key: string })[]
  custom_fields_missing?: string[]
  job_id: number; attempt: number; captured_at: string; inspection_required: boolean;
  inspection: { inspection_result: 'pass' | 'fail' | null; inspection_notes: string | null; inspected_by: number | null; inspected_at: string | null };
  delivery: { delivered_at: string | null; delivered_by: number | null };
  file: { name: string | null; sha256: string | null };
  serials?: string[]; serial_assignment_error?: string;
  [key: string]: unknown;
}
export interface InspectionPolicy { org_id: number; target_kind: 'printer_tag' | 'product'; target_key: string; required: boolean }
export const traceability = {
  fields: (org: number) => fetchAPI<FieldSettings>(`/jobs/traceability/fields?org_id=${org}`),
  saveFields: (settings: FieldSettings) => fetchAPI<FieldSettings>('/jobs/traceability/fields', { method: 'PUT', body: JSON.stringify(settings) }),
  saveValues: (id: number, attempt: number, values: Record<string, string | null>) =>
    fetchAPI<TraceabilityRecord>(`/jobs/${id}/traceability/fields`, { method: 'PUT', body: JSON.stringify({ attempt, values }) }),
  get: (id: number) => fetchAPI<TraceabilityRecord>(`/jobs/${id}/traceability`),
  inspect: (id: number, result: 'pass' | 'fail', notes: string) => fetchAPI<TraceabilityRecord>(`/jobs/${id}/inspection`, { method: 'PUT', body: JSON.stringify({ result, notes }) }),
  deliver: (id: number) => fetchAPI<TraceabilityRecord>(`/jobs/${id}/deliver`, { method: 'POST' }),
  certificate: (id: number) => downloadBlob(`/jobs/${id}/certificate?bundle=true`, `job-${id}-certificate.zip`),
  batch: (start: string, end: string) => downloadBlob(`/jobs/traceability/export?${new URLSearchParams({ start: new Date(`${start}T00:00:00`).toISOString(), end: new Date(`${end}T00:00:00`).toISOString() })}`, 'traceability.zip'),
  policies: (org: number) => fetchAPI<InspectionPolicy[]>(`/jobs/traceability/policies?org_id=${org}`),
  policy: (policy: InspectionPolicy) => fetchAPI<InspectionPolicy>('/jobs/traceability/policies', { method: 'PUT', body: JSON.stringify(policy) }),
}
