import { useTranslation } from '../../contexts/I18nContext'
import { isOnline, type ReportedState } from '../../utils/shared'

type PlanningReport = ReportedState & { last_seen?: string | null; planning_skipped_hours?: number | null }

export default function PlanningSkipNotice({ printer }: { printer: PlanningReport }) {
  const { t } = useTranslation()
  const count = printer.planning_skipped_hours
  if (count == null || isOnline(printer)) return null
  return <p role="status" className="min-w-0 whitespace-normal [overflow-wrap:anywhere] text-sm">
    {t('printers.planning_skipped', { count })}
  </p>
}
