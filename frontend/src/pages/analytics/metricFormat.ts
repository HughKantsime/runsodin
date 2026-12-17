import type { Translate } from '../../i18n/translate'

// Keep chart data numeric and the English precision and grouping unchanged.
export function metricFormat(t: Translate) {
  function number(value: unknown, digits?: number, withUnit?: (formatted: string) => string) {
    const n = typeof value === 'string' && value.trim() ? Number(value) : value
    if (typeof n !== 'number' || !Number.isFinite(n)) return t('common.unknown')
    const formatted = t.locale === 'en'
      ? digits == null ? String(n) : n.toFixed(digits)
      : n.toLocaleString(t.locale, { minimumFractionDigits: digits, maximumFractionDigits: digits ?? 20 })
    return withUnit ? withUnit(formatted) : formatted
  }
  const percent = (value: unknown, digits?: number) => number(value, digits,
    text => text + (t.locale === 'de' || t.locale === 'es' ? '\u00a0%' : '%'))
  const hours = (value: unknown, digits?: number) => number(value, digits, text => t('metrics.hours', { value: text }))
  const countOf = (count: number) => ({ count, number: number(count) })
  return { number, percent, hours, countOf }
}
