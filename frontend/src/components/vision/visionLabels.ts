import type { Translate } from '../../i18n/translate'

export function detectionLabel(type: string, t: Translate) {
  switch (type) {
    case 'spaghetti': return t('vis.spaghetti')
    case 'first_layer': return t('vis.first_layer')
    case 'detachment': return t('vis.detachment')
    case 'build_plate_empty': return t('vis.plate_ready')
    case 'nozzle_clump': return t('vis.nozzle_clumping')
    case 'air_print': return t('vis.air_printing')
    case 'shift_collapse': return t('vis.shift_or_collapse')
    case 'chute_pileup': return t('vis.waste_chute_full')
    default: return type
  }
}

export function detectionCode(type: string, t: Translate) {
  if (type === 'false_positive') return t('vis.false_positive')
  if (t.locale === 'en') return type
  if (type === 'build_plate_empty') return t('vis.empty_build_plate')
  return detectionLabel(type, t)
}

export function reviewStatus(status: string, t: Translate) {
  switch (status) {
    case 'pending': return t('vis.pending')
    case 'confirmed': return t('vis.confirmed')
    case 'dismissed': return t('vis.dismissed')
    case 'auto_paused': return t('vis.auto_paused')
    case 'informational': return t('vis.informational')
    default: return status
  }
}

export function modelReadiness(state: string | undefined, t: Translate) {
  switch (state) {
    case 'standby': return t('vis.standby_loads_when_detection_starts')
    case 'loaded': return t('vis.loaded_inference_not_yet_verified')
    case 'ready': return t('vis.ready')
    case 'unavailable': return t('vis.unavailable')
    case 'unknown': return t('vis.unknown')
    default: return state || t('vis.unknown')
  }
}
