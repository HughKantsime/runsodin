import { I18nProvider, useTranslation } from '../../contexts/I18nContext'
import type { Locale, Translate } from '../../i18n/translate'
import PageState from '../ui/PageState'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import LoginContinuation, { readLoginAuthority, verifyLoginSession, type LoginAuthority, type MfaCompletion } from './LoginContinuation'
import { Loader2 } from 'lucide-react'

export const oidcNavigation = {
  finish(mfaCompletion?: MfaCompletion) {
    if (mfaCompletion === undefined) return window.location.replace('/')
    // The router mounts after the callback's full-document navigation.
    window.history.replaceState({mfaCompletion}, '', '/')
    window.location.reload()
  },
}

// The one-time code arrives in the URL fragment (never sent to a server, so it
// can't reach access logs); provider errors arrive in the query string.
function readCallback() {
  const { pathname, search, hash } = window.location
  const params = new URLSearchParams(search)
  const fragment = new URLSearchParams(hash.startsWith('#') ? hash.slice(1) : '')
  if (!['/', '/login'].includes(pathname) ||
      (!fragment.has('oidc_code') && !fragment.has('roster_code') && !params.has('error'))) return null
  const roster = fragment.has('roster_code')
  const connection = fragment.get('roster_connection') || ''
  const endpoint = roster && /^[0-9a-f-]{36}$/.test(connection) ? `/api/auth/classroom/${connection}/exchange` : '/api/auth/oidc/exchange'
  const codes = fragment.getAll(roster ? 'roster_code' : 'oidc_code')
  return { error: params.get('error'), endpoint, code: !params.has('error') && codes.length === 1 &&
    (!roster || (/^[0-9a-f-]{36}$/.test(connection) && fragment.getAll('roster_connection').length === 1 && !fragment.has('oidc_code'))) ? codes[0].trim() : '' }
}

function failureMessage(error: string | null, t: Translate) {
  switch (error) {
    case 'sso_license_required': return t('access.license')
    case 'roster_import_required': return t('access.roster')
    case 'oidc_group_not_allowed': return t('access.denied')
    case 'oidc_groups_unavailable': return t('access.groups')
    default: return t('access.failed')
  }
}

async function establishSession(code: string, endpoint: string) {
  if (!code) throw new Error('Invalid callback')
  const options = { credentials: 'include', cache: 'no-store', redirect: 'error' } as const
  const request = {
    ...options, method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code }),
  }
  const exchange = endpoint === '/api/auth/oidc/exchange'
    ? await fetch('/api/auth/oidc/exchange', request)
    : await fetch(endpoint, request)
  if (!exchange.ok || exchange.redirected) throw new Error('Exchange failed')
  const data = await exchange.json()
  const authority = readLoginAuthority(data)
  if (authority) return authority
  if (typeof data.access_token !== 'string' || data.token_type !== 'bearer') throw new Error('Invalid sign-in response')
  await verifyLoginSession(data.access_token)
  return null
}

// Must wrap all providers: none may issue unauthenticated requests mid-callback.
export default function OIDCBootstrap({ children, pendingLocale }: { children: ReactNode; pendingLocale?: Promise<Locale> }) {
  const [callback] = useState(readCallback)
  const [failed, setFailed] = useState(false)
  const [authority, setAuthority] = useState<LoginAuthority | null>(null)
  const operation = useRef<Promise<LoginAuthority | null> | null>(null)

  useEffect(() => {
    if (!callback) return
    let active = true
    window.history.replaceState(null, '', '/login')
    // StrictMode replays effects; keep the entire one-time exchange operation.
    operation.current ??= establishSession(callback.code, callback.endpoint)
    operation.current.then(result => {
      if (active) { if (result) setAuthority(result); else oidcNavigation.finish() }
    }).catch(() => { if (active) setFailed(true) })
    return () => { active = false }
  }, [callback])

  if (!callback) return children
  return <I18nProvider pendingLocale={pendingLocale} localOnly>
    <CallbackStatus authority={authority} failed={failed} error={callback.error} />
  </I18nProvider>
}

function CallbackStatus({ authority, failed, error }: {
  authority: LoginAuthority | null
  failed: boolean
  error: string | null
}) {
  const { t } = useTranslation()
  return (
    <main className="min-h-screen flex items-center justify-center p-4"
      style={{ backgroundColor: 'var(--brand-content-bg)' }}>
      <div className="text-center max-w-md">
        <h1 className="mb-4" style={{ color: 'var(--brand-accent)' }}>O.D.I.N.</h1>
        {authority ? <LoginContinuation authority={authority}
          onComplete={oidcNavigation.finish} onRestart={() => window.location.replace('/login')} /> : failed ? <PageState kind="error" role="alert">
          <p>{failureMessage(error, t)}</p>
          <a href="/login" className="inline-block mt-4 underline"
            style={{ color: 'var(--brand-accent)' }}>{t('access.back')}</a>
        </PageState> : <div role="status">
          <Loader2 aria-hidden="true" size={32} className="animate-spin mx-auto mb-4"
            style={{ color: 'var(--brand-accent)' }} />
          <p>{t('access.completing')}</p>
        </div>}
      </div>
    </main>
  )
}
