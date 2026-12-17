import type { Alert } from '../types/notification'
import { formatDate } from './shared'

export function alertMessage(alert: Alert, locale?: string) {
  const seen = alert.metadata_json?.last_seen
  if (alert.alert_type !== 'printer_offline' || typeof seen !== 'string') return alert.message
  return alert.message?.replace(/^Last seen at [^.]+ UTC\./, () => `Last seen at ${formatDate(seen, locale)}.`)
}
