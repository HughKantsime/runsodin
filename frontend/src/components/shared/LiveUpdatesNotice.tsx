import { useTranslation } from '../../contexts/I18nContext'

export default function LiveUpdatesNotice({ paused }: { paused: boolean }) {
  const { t } = useTranslation()

  // The status region stays in the page while empty: screen readers announce text that
  // appears in an existing region, not a region that arrives already filled.
  return (
    <div role="status" className={paused ? 'px-4 py-2 bg-[var(--brand-card-bg)] border-b border-[var(--brand-card-border)] text-sm text-[var(--brand-text-secondary)]' : undefined}>
      {paused ? t('frame.live_paused') : null}
    </div>
  )
}
