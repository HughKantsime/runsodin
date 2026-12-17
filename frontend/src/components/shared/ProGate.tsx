import { renderNamed } from '../../i18n/renderNamed'
import { useTranslation } from '../../contexts/I18nContext'
import { type ReactNode, type MouseEvent } from 'react'
import { useLicense } from '../../LicenseContext'
import { useNavigate } from 'react-router-dom'
import { Lock, ExternalLink, ArrowLeft } from 'lucide-react'

interface ProGateProps {
  feature: string
  children: ReactNode
  inline?: boolean
  tier?: string
}

export default function ProGate({ feature, children, inline = false, tier = 'Pro' }: ProGateProps) {
  const { t } = useTranslation()
  const { hasFeature, loading } = useLicense()
  const navigate = useNavigate()

  if (loading) return null
  if (hasFeature(feature)) return children

  if (inline) {
    return (
      <div className="relative">
        <div className="opacity-30 pointer-events-none select-none blur-[1px]">{children}</div>
        <div className="absolute inset-0 flex items-center justify-center">
          <div className="bg-[var(--brand-card-bg)]/80 border border-[var(--brand-card-border)] rounded-md px-4 py-3 flex items-center gap-2 shadow-lg">
            <Lock size={14} className="text-[var(--brand-primary)]" />
            <span className="text-sm text-[var(--brand-text-secondary)]">
              {renderNamed(t('frame.requires'), { tier: <span className="text-[var(--brand-primary)] font-medium">{tier}</span> })}
            </span>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="flex flex-col items-center justify-center min-h-[60vh] text-center px-4">
      <div className="w-16 h-16 rounded-full bg-[var(--brand-primary)]/10 border border-[var(--brand-primary)]/20 flex items-center justify-center mb-6">
        <Lock size={28} className="text-[var(--brand-primary)]" />
      </div>
      <h2 className="text-xl font-semibold text-[var(--brand-text-primary)] mb-2">{t('frame.feature', { tier })}</h2>
      <p className="text-[var(--brand-text-secondary)] max-w-md mb-6">
        {renderNamed(t('frame.upgrade'), { tier: <span className="text-[var(--brand-primary)] font-medium">{tier}</span> })}
      </p>
      <div className="flex items-center gap-3">
        <button
          onClick={() => navigate('/')}
          className="inline-flex items-center gap-2 px-5 py-2.5 bg-[var(--brand-card-bg)] hover:bg-[var(--brand-card-border)] text-[var(--brand-text-primary)] rounded-md transition-colors"
        >
          <ArrowLeft size={14} /> {t('nav.back')}
        </button>
        <a href="https://runsodin.com/#pricing" target="_blank" rel="noopener noreferrer"
          className="inline-flex items-center gap-2 px-5 py-2.5 bg-[var(--brand-primary)] hover:opacity-90 text-white font-semibold rounded-md transition-colors"
          onClick={(e: MouseEvent<HTMLAnchorElement>) => {
            if (!navigator.onLine) {
              e.preventDefault()
              alert(t('frame.offline'))
            }
          }}
        >
          {t('setupPrinter.view_pricing')} <ExternalLink size={14} />
        </a>
      </div>
    </div>
  )
}
