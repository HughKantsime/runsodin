import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../ui/PageState'
import { Navigate } from 'react-router-dom'
import { canAccessPage } from '../../permissions'

interface RoleGateProps {
  page: string
  children: React.ReactNode
}

// Guards a route by its page-access key (Settings > Access > Permissions). A role without the
// key is sent to the dashboard; on the dashboard itself it sees a notice instead (no redirect loop).
export default function RoleGate({ page, children }: RoleGateProps) {
  const { t } = useTranslation()
  if (!canAccessPage(page)) {
    if (page === 'dashboard') {
      return (
        <PageState kind="error" className="p-6" role="alert">
          <h1 className="text-lg font-semibold">{t('access.dashboard')}</h1>
          <p className="text-sm text-[var(--brand-text-secondary)]">{t('access.role')}</p>
        </PageState>
      )
    }
    return <Navigate to="/" replace />
  }
  return children
}
