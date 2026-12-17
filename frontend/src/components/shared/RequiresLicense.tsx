import { useTranslation } from '../../contexts/I18nContext'
import { Lock } from 'lucide-react'

// Inline upgrade notice for a Pro-only section inside a tab that is otherwise free.
export default function RequiresLicense({ tier = 'Pro', what }: { tier?: string; what: string }) {
  const { t } = useTranslation()
  const [before, after] = t('settings.requires_license', { what }).split('{tier}')
  return (
    <p className="flex items-center gap-2 text-sm text-[var(--brand-text-secondary)]">
      <Lock size={14} className="text-[var(--brand-primary)]" />
      <span>{before}<span className="text-[var(--brand-primary)] font-medium">{tier}</span>{after}</span>
    </p>
  )
}
