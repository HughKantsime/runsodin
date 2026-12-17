import type { Translate } from '../../i18n/translate'

// Preserve ungrouped English values and all significant digits of fractional seconds.
export function displayNumber(value: number, t: Translate) {
  return t.locale === 'en' ? String(value) : value.toLocaleString(t.locale, { maximumSignificantDigits: 21 })
}

export function frameCount(count: number, t: Translate) {
  return t('tl.frames', { count, number: displayNumber(count, t) })
}

export function byteCount(count: number, t: Translate) {
  return t('tl.bytes', { count, number: count.toLocaleString(t.locale === 'en' ? undefined : t.locale) })
}
