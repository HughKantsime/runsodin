import { useTranslation } from '../../contexts/I18nContext'

export default function AlertCondition({ active }: { active?: boolean | null }) {
  const { t } = useTranslation()
  if (active == null) return null
  return <span className="block text-xs font-medium mt-1">{active ? t('alerts.still') : t('alerts.resolved')}</span>
}
