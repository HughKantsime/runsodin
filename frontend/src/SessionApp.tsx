import { useEffect } from 'react'
import { skipToken, useQuery, useQueryClient } from '@tanstack/react-query'
import { useLocation } from 'react-router-dom'
import { BrandingProvider } from './BrandingContext'
import { useLicense } from './LicenseContext'
import { getCurrentUser, PRINCIPAL_CHANGED } from './permissions'
import { OrgProvider } from './contexts/OrgContext'
import { I18nProvider } from './contexts/I18nContext'
import type { Locale } from './i18n/translate'
import App, { matchStandalonePage } from './App'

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

  const standalone = matchStandalonePage(useLocation().pathname)
  const { data: principal, isPending } = useQuery<{ id: number, group_id?: number } | null>({
    queryKey: ['auth', 'me'], queryFn: skipToken,
  })
  const license = useLicense()
  // TV gets its identity from ProtectedRoute. Other standalone pages may check
  // for an existing session without populating the authenticated query.
  const optionalIdentity = standalone && standalone[0].route.path !== '/tv' && isPending
  const groupId = optionalIdentity ? undefined : principal?.group_id ?? null
  const pending = (!standalone && isPending) || (groupId != null && license.loading)
  return <BrandingProvider pending={pending} principalId={principal?.id} groupId={groupId} licensed={license.hasFeature('branding')}>
    <OrgProvider>
      <I18nProvider pendingLocale={pendingLocale} beforeSignIn={!!standalone}>
        <App />
      </I18nProvider>
    </OrgProvider>
  </BrandingProvider>
}
