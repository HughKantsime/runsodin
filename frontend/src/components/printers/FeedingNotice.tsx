import { useTranslation } from '../../contexts/I18nContext'
import type { Printer } from '../../types'
import { isActivePrintState, type ReportedState } from '../../utils/shared'

type FeedingReport = ReportedState & Pick<Printer, 'feeding_state'> & { filament_slots?: unknown[] }

export default function FeedingNotice({ printer }: { printer: FeedingReport }) {
  const { t } = useTranslation()
  if (printer.api_type !== 'bambu' || !printer.filament_slots?.length) return null
  const style = 'mt-2 min-w-0 text-sm [overflow-wrap:anywhere]'
  if (printer.feeding_state === 'external_spool') return <p className={style}>{t('slot.feeding_external')}</p>
  if (printer.feeding_state !== 'unknown' || !isActivePrintState(printer)) return null
  return <p className={style + ' text-[var(--brand-text-muted)]'} title={t('slot.feeding_hint')}>{t('slot.feeding_unknown')}</p>
}

export function FeedingLabel() {
  const { t } = useTranslation()
  return <span className="text-sm font-medium [overflow-wrap:anywhere]">{t('slot.feeding')}</span>
}
