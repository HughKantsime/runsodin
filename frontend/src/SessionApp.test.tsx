import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, test, vi } from 'vitest'
import { useBranding } from './BrandingContext'
import { LicenseProvider } from './LicenseContext'
import SessionApp from './SessionApp'

vi.mock('./hooks/useWebSocket', () => ({ default: () => {} }))
vi.mock('./App', async importOriginal => {
  const app = await importOriginal<typeof import('./App')>()
  return {
    ...app,
    default() {
      const branding = useBranding()
      return <><output aria-label="Resolved branding">{branding.brandingResolved && branding.app_name}</output><app.default /></>
    },
  }
})

afterEach(() => {
  cleanup()
  document.title = ''
  vi.unstubAllGlobals()
})

test.each(['/tv', '/login/', '/setup', '/reset-password', '/overlay/1', '/login'])(
  'applies global branding at %s without waiting for the signed-in query or a slow licence', async path => {
    const client = new QueryClient()
    const pending = new Promise<Response>(() => {})
    const fetcher = vi.fn(async (url: string) => {
      if (url === '/api/branding') return Response.json({ app_name: 'Global workshop' })
      if (url === '/api/license') return path === '/login' ? pending : Response.json({ features: ['branding'] })
      if (url === '/api/permissions') return pending
      if (url === '/api/auth/me' || url === '/api/overlay/1') return new Response(null, { status: 401 })
      return Response.json({})
    })
    vi.stubGlobal('__APP_VERSION__', 'test')
    vi.stubGlobal('fetch', fetcher)
    await act(async () => {
      render(<QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>
          <LicenseProvider><SessionApp /></LicenseProvider>
        </MemoryRouter>
      </QueryClientProvider>)
    })
    expect(screen.getByLabelText('Resolved branding')).toHaveTextContent('Global workshop')
    expect(document.title).toContain('Global workshop')
    expect(client.getQueryData(['auth', 'me'])).toBeUndefined()
    expect(fetcher.mock.calls.some(([url]) => url === '/api/permissions')).toBe(path === '/tv')
    if (path === '/login/') expect(screen.getByLabelText('Username')).toBeInTheDocument()
  },
)
