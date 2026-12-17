import { english, type Translate } from '../i18n/translate'
import { fetchAPI } from './client'

// GET /api/print-files/{id}/plates (facts) and /plates/{n}/thumbnail (one picture).
// null warnings = the slicer did not report them ("not available"); [] = "none recorded".
export interface PlateFilament { slot: number; type: string; color: string | null; grams: number | null }
export interface PlateWarning { message: string | null; level: string | null; code: string | null }
export interface PlateFacts {
  index: number
  has_thumbnail: boolean
  filaments: PlateFilament[]
  print_time_seconds: number | null
  weight_grams: number | null
  layer_height: number | null
  warnings: PlateWarning[] | null
}
export interface PrintFilePlates {
  status: "available"
  reason: null
  version: number
  file_hash: string
  slicer: { name: string | null; version: string | null } | null
  plate_count: number
  plates: PlateFacts[]
}


function reasons(t: Translate) {
  return {
    no_slicer_facts: t('library.this_g_code_file_has_no'),
    binary_gcode: t('library.this_binary_g_code_file_has'),
    unsupported_type: t('library.this_file_type_does_not_contain'),
    not_sliced: t('library.this_project_has_no_sliced_plates'),
    file_missing: t('library.the_stored_print_file_is_no'),
    missing_hash: t('library.this_file_has_no_recorded_fingerprint'),
    hash_mismatch: t('library.the_stored_file_has_changed_since'),
    parse_refused: t('library.the_file_could_not_be_read'),
    parse_failed: t('library.the_slice_details_could_not_be'),
  }
}
export const unavailableReasons = reasons(english)

export function plateReason(reason: string, t: Translate) {
  return Object.prototype.hasOwnProperty.call(unavailableReasons, reason)
    ? reasons(t)[reason as keyof typeof unavailableReasons] : reason
}
type FactsResult = PrintFilePlates | { status: 'not_available'; file_hash: string | null; reason: keyof typeof unavailableReasons }

export const printFilePlates = {
  completedJobs: (fileId: number) => fetchAPI<{ id: number; printer_name: string; actual_end: string | null; plate_index: number | null; ams_mapping: number[] | null }[]>(`/print-files/${fileId}/completed-jobs`),
  // Visible files without facts get a reason. A busy analysis worker returns 429.
  facts: (fileId: number, signal?: AbortSignal): Promise<FactsResult> =>
    fetchAPI<FactsResult>(`/print-files/${fileId}/plates`, { signal, quiet: true }),
}

const MAX_PLATE_THUMBNAIL_BYTES = 262144

// The authenticated thumbnail route as a blob; any non-image or non-200 answer is "no picture".
export async function fetchPlateThumbnail(fileId: number, plate: number, signal?: AbortSignal): Promise<Blob | null> {
  let response: Response
  try {
    response = await fetch(`/api/print-files/${fileId}/plates/${plate}/thumbnail`, { credentials: 'include', cache: 'no-store', signal })
  } catch {
    return null
  }
  if (!response.ok) return null
  const mediaType = (response.headers.get('Content-Type') || '').split(';')[0].trim().toLowerCase()
  if (mediaType !== 'image/png' && mediaType !== 'image/jpeg') return null
  try {
    const blob = await response.blob()
    return blob.size > 0 && blob.size <= MAX_PLATE_THUMBNAIL_BYTES ? blob : null
  } catch {
    return null
  }
}
