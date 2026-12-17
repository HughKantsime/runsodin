import { useTranslation } from '../../contexts/I18nContext'
import { Link } from 'react-router-dom'
import { FileQuestion } from 'lucide-react'

export default function NotFound() {
  const { t } = useTranslation()
  return (
    <div className="flex flex-col items-center justify-center min-h-[50vh] p-8 text-center">
      <FileQuestion size={32} className="text-[var(--brand-text-muted)] mb-3" />
      <h2 className="text-lg font-semibold text-[var(--brand-text-primary)] mb-1">{t('nav.missing')}</h2>
      <p className="text-sm text-[var(--brand-text-muted)] mb-6">{t('nav.missing_detail')}</p>
      <Link to="/" className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-accent)] text-white rounded-lg text-sm transition-colors">
        {t('nav.back')}
      </Link>
    </div>
  )
}
