import { useTranslation } from '../../contexts/I18nContext'

export default function LiveUpdatesNotice({ paused }: { paused: boolean }) {
  const { t } = useTranslation()
  if (!paused) return null

  return (
    <div role="status" className="px-4 py-2 bg-[var(--brand-card-bg)] border-b border-[var(--brand-card-border)] text-sm text-[var(--brand-text-secondary)]">
      {t('frame.live_paused')}
    </div>
  )
}
