import type { Translate } from '../../i18n/translate'

// Keep chart data numeric and the English precision and grouping unchanged.
export function metricFormat(t: Translate) {
  function number(value: unknown, digits?: number) {
    if (typeof value !== 'number' || !Number.isFinite(value)) return t('common.unknown')
    if (t.locale === 'en') return digits == null ? String(value) : value.toFixed(digits)
    return value.toLocaleString(t.locale, { minimumFractionDigits: digits, maximumFractionDigits: digits ?? 20 })
  }
  function percent(value: number, digits?: number) {
    if (!Number.isFinite(value)) return t('common.unknown')
    return number(value, digits) + (t.locale === 'de' || t.locale === 'es' ? '\u00a0%' : '%')
  }
  const hours = (value: unknown, digits?: number) => Number.isFinite(value)
    ? t('metrics.hours', { value: number(value, digits) }) : t('common.unknown')
  const countOf = (count: number) => ({ count, number: number(count) })
  return { number, percent, hours, countOf }
}
