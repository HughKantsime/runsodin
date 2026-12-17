import { useTranslation } from '../../contexts/I18nContext'
import type { Job } from '../../types'
import { failureReasons } from './jobUtils'
import { reasonLabel } from './PrintFailureForm'

export default function FilePrintRecord({ record, showPrinter = true }: {
  record: Job['file_print_record']; showPrinter?: boolean
}) {
  const { t } = useTranslation()
  if (!record) return null
  const { total, completed, failed, stopped, last_failed_reason, on_this_printer: local } = record
  const reason = last_failed_reason && (reasonLabel(last_failed_reason, t) ??
    failureReasons(t).find(option => option.value === last_failed_reason)?.label ?? last_failed_reason)
  const parts = [t('filePrint.recent', { total, completed, failed, stopped })]
  if (reason) parts.push(t('filePrint.reason', { reason }))
  if (showPrinter && local) {
    parts.push(local.stopped ? t('filePrint.hereStopped', local) : t('filePrint.here', local))
  }
  return <p className="text-sm text-[var(--brand-text-secondary)] [overflow-wrap:anywhere]">{parts.join(t.locale === 'ja' ? '' : ' ')}</p>
}
