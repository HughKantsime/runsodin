// Cert-E F13-13.3-03/04/05: real Alerts page + real API client replaying responses
// captured from the real backend (tests/test_contracts/test_cert_E_notif_wire.py).
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Alerts from './Alerts'
import { getCurrentUser } from '../../permissions'
import fixture from '../../test-fixtures/cert-E-notif-alerts.json'

vi.mock('../../permissions', async (importOriginal) => ({ ...(await importOriginal<any>()), getCurrentUser: vi.fn() }))

type Call = { method: string; path: string }
let calls: Call[] = []
let afterRead = false
let afterDismiss = false
const exchanges = fixture.exchanges as Record<string, any>
const TITLES = ['P1S-09: Synthetic hinge failed', 'Maintenance Due: P1S-10', 'P1S-09: Synthetic bracket finished']

function installWire() {
  calls = []; afterRead = false; afterDismiss = false
  globalThis.fetch = vi.fn(async (input: any, init: any = {}) => {
    const method = (init.method || 'GET').toUpperCase()
    const path = String(input).replace(/^\/api/, '')
    calls.push({ method, path })
    let key = `${method} ${path}`
    if (afterRead && key === 'GET /alerts?is_read=false&limit=25') key += ' (after read)'
    if (afterDismiss && key === 'GET /alerts?limit=25') key += ' (after dismiss)'
    if (method === 'PATCH' && path.endsWith('/read')) afterRead = true
    if (method === 'PATCH' && path.endsWith('/dismiss')) afterDismiss = true
    const body = path === '/alerts/unread-count' ? fixture.unread_counts[afterRead ? 1 : 0] : exchanges[key]
    return new Response(JSON.stringify(body ?? { detail: `unmapped ${key}` }), { status: body === undefined ? 500 : 200, headers: { 'Content-Type': 'application/json' } })
  }) as any
}

function show() {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><Alerts /></MemoryRouter></QueryClientProvider>)
}

function visibleTitles() {
  return TITLES.filter(title => screen.queryByText(title))
}

beforeEach(() => { installWire(); vi.mocked(getCurrentUser).mockReturnValue({ username: 'admin', role: 'admin' } as any) })
afterEach(() => { cleanup(); vi.clearAllMocks() })

test('CertENotif: produced alerts render newest first with server-resolved printer names', async () => {
  show()
  await screen.findByText(TITLES[0])
  expect(calls).toContainEqual({ method: 'GET', path: '/alerts?limit=25' })
  const order = screen.getAllByText(/^(P1S-09|Maintenance Due):/).map(n => n.textContent)
  expect(order).toEqual(TITLES)
  expect(screen.getAllByText('P1S-09')).toHaveLength(2)
  expect(screen.getByText('3 unread')).toBeInTheDocument()
})

test.each([
  ['Critical', '/alerts?severity=critical&limit=25', [TITLES[0]]],
  ['Warning', '/alerts?severity=warning&limit=25', [TITLES[1]]],
  ['Info', '/alerts?severity=info&limit=25', [TITLES[2]]],
  ['Unread', '/alerts?is_read=false&limit=25', TITLES],
])('CertENotif: %s filter tab queries the server filter and shows its result', async (tab, path, expected) => {
  show()
  await screen.findByText(TITLES[0])
  fireEvent.click(screen.getByRole('button', { name: tab }))
  await waitFor(() => expect(calls.slice(-1)[0]).toEqual({ method: 'GET', path }))
  await waitFor(() => expect(visibleTitles()).toEqual(expected))
})

test('CertENotif: mark individual alert read sends PATCH and the unread filter then excludes it', async () => {
  show()
  const title = await screen.findByText(TITLES[0])
  const card = title.closest('.rounded-md.border') as HTMLElement
  fireEvent.click(within(card).getByRole('button', { name: 'Mark read' }))
  await waitFor(() => expect(calls).toContainEqual({ method: 'PATCH', path: `/alerts/${fixture.ids.print_failed}/read` }))
  await waitFor(() => expect(within(card).queryByRole('button', { name: 'Mark read' })).toBeNull())
  expect(screen.getByText('2 unread')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Unread' }))
  await waitFor(() => expect(visibleTitles()).toEqual([TITLES[1], TITLES[2]]))
})

test.each(['operator', 'admin'])('CertENotif: %s deletes an alert via confirmed DELETE receipt', async (role) => {
  vi.mocked(getCurrentUser).mockReturnValue({ username: role, role } as any)
  const changed = vi.fn(); window.addEventListener('odin:alerts-changed', changed)
  try {
    show()
    const title = await screen.findByText(TITLES[2])
    const card = title.closest('.rounded-md.border') as HTMLElement
    fireEvent.click(within(card).getByRole('button', { name: 'Delete alert' }))
    await waitFor(() => expect(screen.queryByText(TITLES[2])).toBeNull())
    expect(calls).toContainEqual({ method: 'DELETE', path: `/alerts/${fixture.ids.print_complete}` })
    expect(changed).toHaveBeenCalledTimes(1)
    expect(visibleTitles()).toEqual([TITLES[0], TITLES[1]])
  } finally { window.removeEventListener('odin:alerts-changed', changed) }
})

test('CertENotif: viewer gets no delete action on real alerts', async () => {
  vi.mocked(getCurrentUser).mockReturnValue({ username: 'student', role: 'viewer' } as any)
  show()
  await screen.findByText(TITLES[0])
  expect(screen.queryAllByRole('button', { name: 'Delete alert' })).toHaveLength(0)
  expect(screen.getAllByRole('button', { name: 'Mark read' })).toHaveLength(3)
})

test('CertENotif: a dismissed alert stays gone after reload and is listed under the Dismissed tab', async () => {
  const changed = vi.fn(); window.addEventListener('odin:alerts-changed', changed)
  try {
    show()
    const title = await screen.findByText(TITLES[1])
    const card = title.closest('.rounded-md.border') as HTMLElement
    fireEvent.click(within(card).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(calls).toContainEqual({ method: 'PATCH', path: `/alerts/${fixture.ids.maintenance_overdue}/dismiss` }))
    await waitFor(() => expect(screen.queryByText(TITLES[1])).toBeNull())
    expect(changed).toHaveBeenCalledTimes(1)
  } finally { window.removeEventListener('odin:alerts-changed', changed) }
  // Reload: the server's default list (captured after the dismiss) no longer contains it.
  cleanup(); show()
  await screen.findByText(TITLES[0])
  // Initial list, live refresh after dismiss, then the explicit reload.
  expect(calls.filter(call => call.path === '/alerts?limit=25')).toHaveLength(3)
  expect(screen.queryByText(TITLES[1])).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Dismissed' }))
  await waitFor(() => expect(calls[calls.length - 1]).toEqual({ method: 'GET', path: '/alerts?is_dismissed=true&limit=25' }))
  const dismissedTitle = await screen.findByText(TITLES[1])
  const dismissedCard = dismissedTitle.closest('.rounded-md.border') as HTMLElement
  expect(within(dismissedCard).queryByRole('button', { name: 'Dismiss' })).toBeNull()
})
