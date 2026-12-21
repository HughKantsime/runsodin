import type { Alert } from '../types/notification'
import type { Translate } from '../i18n/translate'
import { formatDate } from './shared'

export function alertTitle(alert: Alert, t: Translate) {
  const meta = alert.metadata_json
  return alert.alert_type === 'printer_offline' && meta?.kind === 'group_outage' && typeof meta.make === 'string'
    ? t('outage.title', { make: meta.make }) : alert.title
}

export function alertMessage(alert: Alert, t: Translate, locale?: string) {
  const meta = alert.metadata_json
  if (alert.alert_type === 'queue_skipped' && meta?.reason === 'printer_offline_long' && typeof meta.hours === 'number') {
    return t('waiting.printer_offline_long', { count: meta.hours })
  }
  if (alert.alert_type !== 'printer_offline' || !meta) return alert.message
  if (meta.kind === 'group_outage' && Array.isArray(meta.printer_ids) && typeof meta.make === 'string'
      && typeof meta.total === 'number' && typeof meta.minutes === 'number') {
    const sentences = [t('outage.report', {
      affected: meta.printer_ids.length, total: meta.total, make: meta.make, count: meta.minutes,
    })]
    if (meta.others === 'online') sentences.push(t('outage.online'))
    if (meta.others === 'offline') sentences.push(t('outage.offline'))
    if (typeof meta.changed === 'number' && meta.changed > 0 && Array.isArray(meta.examples)) {
      const names = meta.examples.map(({ name, old, new: version }) => t('outage.change', { name, old, version }))
      const examples = t.locale === 'en' ? names.join(', ') : new Intl.ListFormat(t.locale).format(names)
      sentences.push(t('outage.firmware', { count: meta.changed, examples }))
    }
    sentences.push(t('outage.check'))
    return sentences.join(t.locale === 'ja' ? '' : ' ')
  }
  const seen = meta.last_seen
  if (typeof seen !== 'string' || (t.locale !== 'en' && !locale)) return alert.message
  return alert.message?.replace(/^Last seen at [^.]+ UTC\./, () => `Last seen at ${formatDate(seen, locale)}.`)
}
