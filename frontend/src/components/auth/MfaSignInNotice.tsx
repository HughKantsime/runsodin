import { renderNamed } from '../../i18n/renderNamed'
import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'

// Password sign-in uses router state. SSO hands off through the new document's history entry.
export default function MfaSignInNotice() {
  const { t } = useTranslation()
  const { state, pathname, search, hash } = useLocation()
  const navigate = useNavigate()
  const [remaining, setRemaining] = useState<number | null>(null)
  useEffect(() => {
    const result = state?.mfaCompletion ?? window.history.state?.mfaCompletion
    if (result === 'enrolled') {
      document.querySelector<HTMLAnchorElement>('a[href="#main-content"]')?.focus()
    } else if (Number.isInteger(result) && result >= 0) {
      setRemaining(result <= 3 ? result : null)
    } else return
    navigate({pathname, search, hash}, {replace: true})
  }, [state, pathname, search, hash, navigate])

  if (remaining === null) return null
  return <p role="status" className="px-4 py-3">
    {remaining === 0 ? t('access.depleted') : t('access.notice', { count: remaining })}{' '}
    {renderNamed(t('access.account'), { link: <Link to="/account" className="underline">{t('access.page')}</Link> })}
  </p>
}
