import minorUnits from './currencyMinorUnits.json'

export function formatMoney(amount: unknown, currency: string | null, precision?: number | 'rate', fallback = 'Unknown', locale = 'en-US'): string {
  const value = typeof amount === 'string' && /^-?\d+(?:\.\d+)?$/.test(amount) ? Number(amount) : amount
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback

  const code = typeof currency === 'string' && Object.prototype.hasOwnProperty.call(minorUnits, currency) ? currency : null
  const units: number = code ? minorUnits[code] : 2
  let formatted: string
  if (precision === 'rate') {
    formatted = value.toLocaleString(locale, { minimumFractionDigits: units, maximumFractionDigits: 6 })
  } else {
    const digits = Number.isInteger(precision) && precision >= 0 && precision <= 20 ? precision : units
    // Calculator totals use the binary amount's toFixed rounding before display.
    formatted = Number(value.toFixed(digits)).toLocaleString(locale, {
      minimumFractionDigits: digits, maximumFractionDigits: digits,
    })
  }
  return code ? code + ' ' + formatted : formatted
}
