import { useTranslation } from '../../contexts/I18nContext'
import { ExternalLink } from 'lucide-react'
import { Modal } from '../ui'

interface UpgradeModalProps {
  isOpen: boolean
  onClose: () => void
  resource?: 'printers' | 'users'
}

export default function UpgradeModal({ isOpen, onClose, resource = 'printers' }: UpgradeModalProps) {
  const { t } = useTranslation()
  return (
    <Modal isOpen={isOpen} onClose={onClose} title={t('setupPrinter.limit_reached')} size="sm" mobileSheet={false}>
      <p className="text-sm text-[var(--brand-text-secondary)] mb-6">
        {resource === 'users' ? t('setupPrinter.you_ve_reached_the_community_tier') : t('setupPrinter.you_ve_reached_the_community_tier_2')}
      </p>
      <div data-modal-footer className="flex items-center gap-3">
        <button
          onClick={onClose}
          className="flex-1 px-4 py-2.5 bg-[var(--brand-card-bg)] hover:bg-[var(--brand-card-border)] text-[var(--brand-text-secondary)] rounded-md text-sm transition-colors"
        >
          {t('common.close')}
        </button>
        <a
          href="https://runsodin.com/pricing"
          target="_blank"
          rel="noopener noreferrer"
          className="flex-1 inline-flex items-center justify-center gap-2 px-4 py-2.5 border border-[var(--brand-card-border)] hover:bg-[var(--brand-card-border)] text-[var(--brand-text-primary)] font-medium rounded-md text-sm transition-colors"
        >
          {t('setupPrinter.view_pricing')} <ExternalLink size={14} />
        </a>
      </div>
    </Modal>
  )
}
