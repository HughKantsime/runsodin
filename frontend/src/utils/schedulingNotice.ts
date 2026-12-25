import type { Translate } from '../i18n/translate'

export interface SchedulingNotices {
  availability_notice?: string | null
  power_notice?: { circuit: string } | null
}

export function schedulingNotice(notices: SchedulingNotices, t: Translate) {
  return [
    notices.availability_notice && t('availability.notice'),
    notices.power_notice && t('waiting.circuit_limit', { name: notices.power_notice.circuit }),
  ].filter(Boolean).join(' ')
}
