import { useEffect } from 'react'
import { skipToken, useQuery, useQueryClient } from '@tanstack/react-query'
import { useLocation } from 'react-router-dom'
import { BrandingProvider } from './BrandingContext'
import { useLicense } from './LicenseContext'
import { getCurrentUser, PRINCIPAL_CHANGED } from './permissions'
import { OrgProvider } from './contexts/OrgContext'
import { I18nProvider } from './contexts/I18nContext'
import type { Locale } from './i18n/translate'
import App from './App'

export default function SessionApp({ pendingLocale }: { pendingLocale?: Promise<Locale> }) {
  const client = useQueryClient()
  // Login, permission edits and sign-out can all happen outside ProtectedRoute.
  useEffect(() => {
    const sync = () => {
      const user = getCurrentUser()
      if (!user) void client.cancelQueries({ queryKey: ['auth', 'me'], exact: true })
      client.setQueryData(['auth', 'me'], user)
    }
    window.addEventListener(PRINCIPAL_CHANGED, sync)
    return () => window.removeEventListener(PRINCIPAL_CHANGED, sync)
  }, [client])

  // Public pages have no ProtectedRoute. Their optional identity check must
  // never seed the authenticated query before permissions have loaded.
  const { pathname } = useLocation()
  const publicPage = ['/login', '/setup', '/reset-password'].includes(pathname) || pathname.startsWith('/overlay/')
  const { data: principal, isPending } = useQuery<{ group_id?: number } | null>({
    queryKey: ['auth', 'me'], queryFn: skipToken,
  })
  const license = useLicense()
  const groupId = publicPage && isPending ? undefined : principal?.group_id ?? null
  const pending = (!publicPage && isPending) || (groupId !== null && license.loading)
  return <BrandingProvider pending={pending} groupId={groupId} licensed={license.hasFeature('branding')}>
    <OrgProvider>
      <I18nProvider pendingLocale={pendingLocale} beforeSignIn={publicPage || pathname === '/tv'}>
        <App />
      </I18nProvider>
    </OrgProvider>
  </BrandingProvider>
}
