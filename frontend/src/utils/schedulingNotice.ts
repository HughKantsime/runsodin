import type { Translate } from '../i18n/translate'

// Manual starts and moves share a single, backwards-compatible warning string.
export function schedulingNotice(notice: string, t: Translate) {
  const match = /Waiting for power: the circuit (.+) is at its limit\.$/s.exec(notice)
  if (!match) return t('availability.notice')
  const power = t('waiting.circuit_limit', { name: match[1] })
  return match.index ? `${t('availability.notice')} ${power}` : power
}
