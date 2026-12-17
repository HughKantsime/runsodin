import { renderNamed } from '../../i18n/renderNamed'
import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { X, ExternalLink } from 'lucide-react'
import { useLicense } from '../../LicenseContext'

export default function UpgradeBanner() {
  const { t } = useTranslation()
  const { tier, loading, isPro } = useLicense()
  const [dismissed, setDismissed] = useState(false)

  if (loading || isPro || dismissed) return null

  return (
    <div className="flex items-center justify-between gap-3 px-4 py-2 bg-[var(--brand-card-bg)] border-b border-[var(--brand-card-border)] text-sm">
      <p className="text-[var(--brand-text-secondary)]">
        {renderNamed(t('frame.edition'), { edition: <span className="font-medium text-[var(--brand-text-primary)]">{t('general.community_edition')}</span> })}{' '}
        <a
          href="https://runsodin.com/pricing"
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-[var(--brand-primary)] hover:opacity-80 underline underline-offset-2"
        >
          {t('frame.unlimited')} <ExternalLink size={12} />
        </a>
      </p>
      <button
        onClick={() => setDismissed(true)}
        className="p-1 text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)] transition-colors shrink-0"
        aria-label={t('frame.dismiss_banner')}
      >
        <X size={14} />
      </button>
    </div>
  )
}
