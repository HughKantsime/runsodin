import { english } from '../../i18n/translate'

/**
 * Used length for display beside a remaining length. The server sends `used_length_mm` only when the
 * filament has a density and a diameter, so a missing value shows nothing.
 */
export function usedLengthText(spool: { used_length_mm?: number | null }, t = english): string {
  return spool.used_length_mm != null ? t('spools.used', { length: (spool.used_length_mm / 1000).toFixed(1) }) : ''
}
