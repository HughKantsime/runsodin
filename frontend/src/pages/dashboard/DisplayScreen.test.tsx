import { StrictMode } from 'react'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { displayExchange, type DisplayClient } from '../../api/display'
import { LicenseProvider } from '../../LicenseContext'
import SessionApp from '../../SessionApp'
import { DisplayEntry } from './DisplayScreen'

const exchange = '/api/display/session'
const link = 'fixture-link'
const fragment = '#display=' + link
const socketUrls: string[] = []
class Socket {
  constructor(url: string) { socketUrls.push(url) }
  close() {}
}

function Location() {
  return <output>{useLocation().pathname}</output>
}

function open(path: string, handler: (url: string, options?: RequestInit) => Promise<Response>) {
  vi.stubGlobal('WebSocket', Socket)
  vi.stubGlobal('__APP_VERSION__', 'test')
  const fetcher = vi.fn(handler)
  vi.stubGlobal('fetch', fetcher)
  render(<StrictMode><QueryClientProvider client={new QueryClient()}>
    <MemoryRouter initialEntries={[path]}><Location />
      <DisplayEntry><LicenseProvider><SessionApp /></LicenseProvider></DisplayEntry>
    </MemoryRouter>
  </QueryClientProvider></StrictMode>)
  return fetcher
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  socketUrls.length = 0
})

const socketFixture = ['socket', 'fixture'].join('-')

it.each([false, true])('exchanges once and loads only wall data, cameras %s', async cameras => {
  const fetcher = open('/tv' + fragment, async url => {
    if (url === exchange) return Response.json({ id: 4, cameras })
    if (url === '/api/v1/printers?active_only=true') return Response.json([{ id: 9, name: 'Wall printer', camera_url: 'masked' }])
    if (url === '/api/v1/alerts/summary') return Response.json({ total: 0 })
    if (url === '/api/v1/auth/ws-token') return Response.json({ token: socketFixture })
    return new Response(null, { status: 401 })
  })
  expect(await screen.findByText('Wall printer')).toBeInTheDocument()
  expect(screen.getByText('/tv')).toBeInTheDocument()
  expect(screen.queryByTitle('Exit TV Mode (Esc)')).toBeNull()
  const urls = fetcher.mock.calls.map(([url]) => url)
  expect(new Set(urls)).toEqual(new Set([exchange, '/api/v1/printers?active_only=true', '/api/v1/alerts/summary', '/api/v1/auth/ws-token']))
  expect(urls.filter(url => url === exchange)).toHaveLength(1)
  expect(fetcher.mock.calls[0][1]).toMatchObject({ method: 'POST', body: JSON.stringify({ token: link }) })
  expect(JSON.stringify(fetcher.mock.calls)).not.toContain(fragment)
  expect(JSON.stringify(fetcher.mock.calls.slice(1))).not.toContain(link)
  expect(socketUrls).toHaveLength(1)
  expect(socketUrls[0]).toMatch(/\/ws\?token=socket-fixture$/)
  expect(document.querySelector('img')?.getAttribute('src')).toBe(cameras ? '/api/v1/cameras/9/mjpeg?tv_display=4' : undefined)
})

it('an invalid exchange stays on the wall with no sign-in or setup requests', async () => {
  const fetcher = open('/tv' + fragment, async () => new Response(null, { status: 401 }))
  expect(await screen.findByRole('alert')).toHaveTextContent('This display link is no longer valid')
  expect(screen.getByText('/tv')).toBeInTheDocument()
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([exchange])
})

it('a bare /tv still requires a signed-in session', async () => {
  const fetcher = open('/tv', async url => url.startsWith('/api/auth/me') || url.endsWith('/ws-token')
    ? new Response(null, { status: 401 }) : Response.json({}))
  await waitFor(() => expect(screen.getByText('/login')).toBeInTheDocument())
  expect(fetcher.mock.calls.map(([url]) => url)).toContain('/api/auth/me')
  expect(fetcher.mock.calls.map(([url]) => url)).not.toContain(exchange)
})

it('renews before expiry, coalesces concurrent refusals and stops after revocation', async () => {
  vi.useFakeTimers()
  const update = vi.fn()
  let exchanges = 0
  let requests = 0
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === exchange) return ++exchanges > 3 ? new Response(null, { status: 401 }) : Response.json({ id: 4, cameras: false })
    return new Response(null, { status: [3, 4].includes(++requests) ? 200 : 401 })
  }))
  const stop = displayExchange(link, update)()
  await vi.advanceTimersByTimeAsync(13 * 60_000)
  expect(exchanges).toBe(2)
  const session: DisplayClient = update.mock.calls[0][0]
  const data = await Promise.all([session.request('/printers?active_only=true'), session.request('/alerts/summary')])
  expect(data.map(response => response.status)).toEqual([200, 200])
  expect(exchanges).toBe(3)
  await session.request('/printers?active_only=true')
  expect(update).toHaveBeenLastCalledWith(null)
  expect(exchanges).toBe(4)
  stop()
})

it('removes stale wall data when renewal is unavailable for the rest of the session', async () => {
  vi.useFakeTimers()
  const update = vi.fn()
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json({ id: 4, cameras: true }))
    .mockRejectedValue(new Error('offline'))
  vi.stubGlobal('fetch', fetcher)
  const stop = displayExchange(link, update)()
  await vi.advanceTimersByTimeAsync(14 * 60_000)
  expect(update).toHaveBeenLastCalledWith(expect.objectContaining({ id: 4 }))
  await vi.advanceTimersByTimeAsync(60_000)
  expect(update).toHaveBeenLastCalledWith(undefined)
  fetcher.mockResolvedValue(Response.json({ id: 4, cameras: true }))
  await vi.advanceTimersByTimeAsync(30_000)
  expect(update).toHaveBeenLastCalledWith(expect.objectContaining({ id: 4 }))
  stop()
})
