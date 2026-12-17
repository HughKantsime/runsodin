import { useTranslation } from '../../contexts/I18nContext'
interface ProBadgeProps {
  className?: string
}

export default function ProBadge({ className = '' }: ProBadgeProps) {
  const { t } = useTranslation()
  return (
    <span
      className={`inline-flex items-center text-xs text-[var(--brand-primary)] font-medium uppercase tracking-wider ml-auto ${className}`}
      title={t('frame.license')}
    >
      PRO
    </span>
  )
}
