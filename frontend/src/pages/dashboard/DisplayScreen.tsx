import { useEffect, useState, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useLocation } from 'react-router-dom'
import { displayExchange, type DisplayClient } from '../../api/display'
import FoundryPage from '../../components/foundry/Page'
import { I18nProvider, useTranslation } from '../../contexts/I18nContext'
import useWebSocket from '../../hooks/useWebSocket'
import type { Locale } from '../../i18n/translate'
import { Boundary, TVDashboard } from '../../routePages'

export function DisplayEntry({ children, pendingLocale }: { children: ReactNode; pendingLocale?: Promise<Locale> }) {
  const { pathname, hash, key } = useLocation()
  const links = new URLSearchParams(hash.slice(1)).getAll('display')
  if (pathname.replace(/\/+$/, '') !== '/tv' || !links.length) return children
  return <I18nProvider localOnly pendingLocale={pendingLocale}>
    <FoundryPage name="/tv"><DisplayScreen key={key} link={links.length === 1 ? links[0] : ''} /></FoundryPage>
  </I18nProvider>
}

function DisplayScreen({ link }: { link: string }) {
  const { t } = useTranslation()
  const [session, setSession] = useState<DisplayClient | null>()
  const [start] = useState(() => displayExchange(link, setSession))
  useEffect(start, [start])
  if (!session) return <main className="grid min-h-screen place-items-center p-6 text-center">
    {session === null ? <p role="alert">{t('tvLink.invalid')}</p> : <p role="status">{t('display.printers')}</p>}
  </main>
  return <DisplayCache session={session} />
}

function DisplayCache({ session }: { session: DisplayClient }) {
  const [cache] = useState(() => new QueryClient({ defaultOptions: { queries: { retry: false } } }))
  return <QueryClientProvider client={cache}><LiveDisplay session={session} /></QueryClientProvider>
}

function LiveDisplay({ session }: { session: DisplayClient }) {
  useWebSocket(session.request)
  return <Boundary><TVDashboard display={session} /></Boundary>
}
