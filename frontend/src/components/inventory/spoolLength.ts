/**
 * Used length for display beside a remaining length. The server sends `used_length_mm` only when the
 * filament has a density and a diameter, so a missing value shows nothing.
 */
export function usedLengthText(spool: { used_length_mm?: number | null }): string {
  return spool.used_length_mm != null ? ` · ${(spool.used_length_mm / 1000).toFixed(1)} m used` : ''
}
