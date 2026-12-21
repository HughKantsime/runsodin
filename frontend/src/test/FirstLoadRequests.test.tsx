import { Fragment, StrictMode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, test, vi } from 'vitest'
import SessionApp from '../SessionApp'
import { LicenseProvider } from '../LicenseContext'
import { auth } from '../api'
import useWebSocket from '../hooks/useWebSocket'
import { canAccessPage, clearSensitiveBrowserState, getCurrentUser, refreshPermissions } from '../permissions'

vi.mock('../hooks/useWebSocket', () => ({ default: vi.fn(() => ({ paused: false })) }))

afterEach(async () => {
  cleanup()
  vi.mocked(useWebSocket).mockReset()
  await clearSensitiveBrowserState()
  document.title = ''
  vi.unstubAllGlobals()
})

async function openCalculator(strict = false) {
  const Wrapper = strict ? StrictMode : Fragment
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: 30000, refetchInterval: 60000 } } })
  const replies: Record<string, unknown> = {
    '/api/auth/me': { id: 1, username: 'member', group_id: 7, role: 'operator' },
    '/api/permissions': { page_access: { calculator: ['operator'], jobs: ['operator'] } },
    '/api/license': { valid: true, tier: 'pro', features: ['branding'] },
    '/api/orgs/7/settings': { branding_app_name: 'Test workshop' },
    '/api/alerts/unread-count': { unread_count: 3 },
    '/api/settings/education-mode': { enabled: false },
    '/api/printers': [],
    '/api/models': [],
  }
  const counts: Record<string, number> = {}
  vi.stubGlobal('__APP_VERSION__', 'test')
  vi.stubGlobal('fetch', async (url: string) => {
    counts[url] = (counts[url] ?? 0) + 1
    return Response.json(replies[url.split('?')[0]] ?? {})
  })
  render(<Wrapper><QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/calculator']}>
      <LicenseProvider><SessionApp /></LicenseProvider>
    </MemoryRouter>
  </QueryClientProvider></Wrapper>)
  await screen.findByRole('heading', { name: /pricing calculator/i })
  await screen.findAllByRole('button', { name: 'Notifications, 3 unread' })
  await waitFor(() => expect(document.title).toContain('Test workshop'))
  await waitFor(() => expect(client.isFetching()).toBe(0))
  return { counts, client, replies }
}

test.each([false, true])('loads each shared resource once for an organization member (StrictMode %s)', async strict => {
  const { counts } = await openCalculator(strict)
  expect(counts).toMatchObject({
    '/api/branding': 1,
    '/api/orgs/7/settings': 1,
    '/api/auth/me': 1,
    '/api/permissions': 1,
    '/api/license': 1,
    '/api/alerts/unread-count': 1,
    '/api/settings/education-mode': 1,
    '/api/stats': 1,
  })
})

test('shows paused live updates in the main shell and hides them on the login page', async () => {
  vi.mocked(useWebSocket).mockReturnValue({ paused: true })
  await openCalculator()
  const message = 'Live updates are paused. ODIN is reconnecting.'
  expect(screen.getByRole('main').previousElementSibling).toBe(screen.getByText(message))
  await act(async () => { await auth.logout() })
  await screen.findByLabelText('Username')
  expect(screen.queryByText(message)).not.toBeInTheDocument()
})

test('permission refresh updates the sidebar, organization branding and access together', async () => {
  const { client, replies } = await openCalculator()
  expect(screen.getByText('member · operator')).toBeInTheDocument()
  expect(canAccessPage('jobs')).toBe(true)
  replies['/api/auth/me'] = { id: 1, username: 'member', group_id: null, role: 'viewer' }
  await act(async () => { await refreshPermissions() })
  await screen.findByText('member · viewer')
  await screen.findByRole('heading', { name: 'No dashboard access' })
  expect(canAccessPage('jobs')).toBe(false)
  expect(client.getQueryData(['auth', 'me'])).toEqual(getCurrentUser())
  await waitFor(() => expect(document.title).not.toContain('Test workshop'))
})

test('sign-out clears the principal even if a previous refresh finishes late', async () => {
  const { client } = await openCalculator()
  let finish!: (value: unknown) => void
  const delayed = new Promise(resolve => { finish = resolve })
  const pending = refreshPermissions({ ok: true, json: () => delayed } as Response)
  await act(async () => { await auth.logout() })
  finish({ id: 1, username: 'member', group_id: 7, role: 'operator' })
  expect(await pending).toBeNull()
  expect(getCurrentUser()).toBeNull()
  expect(client.getQueryData(['auth', 'me'])).toBeNull()
  expect(canAccessPage('jobs')).toBe(false)
  await screen.findByLabelText('Username')
})

test('signing in again replaces the cached account and its branding', async () => {
  const { client, replies } = await openCalculator()
  await act(async () => { await auth.logout() })
  const username = await screen.findByLabelText('Username')
  const claims = btoa(JSON.stringify({ sub: 'second', role: 'viewer', exp: Date.now() / 1000 + 60 }))
  replies['/api/auth/login'] = { token_type: 'bearer', access_token: `synthetic.${claims}.synthetic` }
  const second = { id: 2, username: 'second', group_id: 8, role: 'viewer' }
  replies['/api/auth/me'] = second
  replies['/api/orgs/8/settings'] = { branding_app_name: 'Second workshop' }
  fireEvent.change(username, { target: { value: 'second' } })
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: crypto.randomUUID() } })
  fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))
  await screen.findByText('second · viewer')
  expect(client.getQueryData(['auth', 'me'])).toMatchObject(second)
  await waitFor(() => expect(document.title).toContain('Second workshop'))
})
