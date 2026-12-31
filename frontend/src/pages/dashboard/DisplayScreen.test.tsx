import { StrictMode } from 'react'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import ReactDOM from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { displayExchange, type DisplayClient } from '../../api/display'
import { LicenseProvider } from '../../LicenseContext'
import SessionApp from '../../SessionApp'
import { DisplayEntry } from './DisplayScreen'

const exchange = '/api/display/session'
const link = ['fixture', 'link'].join('-')
const fragment = '#display=' + link
const sockets: Socket[] = []
class Socket {
  onopen!: () => void
  onmessage!: (event: MessageEvent) => void
  constructor(readonly url: string) { sockets.push(this) }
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
  sockets.length = 0
})

const socketFixture = ['socket', 'fixture'].join('-')
const socketUrl = 'ws://' + location.host + '/ws?token=' + socketFixture

function wall(cameras: boolean) {
  return async (url: string) => {
    if (url === exchange) return Response.json({ id: 4, cameras })
    if (url === '/api/v1/printers?active_only=true') return Response.json([
      // A real printer row carries last_seen. Without it the Classic header counts the printer as offline, like its card.
      { id: 9, name: 'Wall printer', camera_url: 'masked', gcode_state: 'RUNNING', mc_percent: 21, last_seen: new Date().toISOString() },
    ])
    if (url === '/api/v1/alerts/summary') return Response.json({ total: 0 })
    if (url === '/api/v1/auth/ws-token') return Response.json({ token: socketFixture })
    return new Response(null, { status: 401 })
  }
}

it.each([
  { path: '/tv', cameras: false },
  { path: '/tv', cameras: true },
  { path: '/tv/', cameras: false },
])('exchanges once and loads only wall data at $path, cameras $cameras', async ({ path, cameras }) => {
  const fetcher = open(path + fragment, wall(cameras))
  expect(await screen.findByText('Wall printer')).toBeInTheDocument()
  expect(screen.getByText(path)).toBeInTheDocument()
  expect(screen.queryByTitle('Exit TV Mode (Esc)')).toBeNull()
  const urls = fetcher.mock.calls.map(([url]) => url)
  expect(new Set(urls)).toEqual(new Set([exchange, '/api/v1/printers?active_only=true', '/api/v1/alerts/summary', '/api/v1/auth/ws-token']))
  expect(urls.filter(url => url === exchange)).toHaveLength(1)
  expect(fetcher.mock.calls[0][1]).toMatchObject({ method: 'POST', body: JSON.stringify({ token: link }) })
  expect(JSON.stringify(fetcher.mock.calls)).not.toContain(fragment)
  expect(JSON.stringify(fetcher.mock.calls.slice(1))).not.toContain(link)
  expect(sockets).toHaveLength(1)
  expect(sockets[0].url).toBe(socketUrl)
  expect(document.querySelector('img')?.getAttribute('src')).toBe(cameras ? '/api/v1/cameras/9/mjpeg?tv_display=4' : undefined)
})

it('keeps the TV polling through a failed refetch and shows the next answer without reloading', async () => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  const reload = vi.fn()
  vi.stubGlobal('location', { host: location.host, protocol: location.protocol, reload })
  const respond = wall(false)
  let reads = 0
  const fetcher = open('/tv' + fragment, async url => {
    if (url === '/api/v1/printers?active_only=true') {
      if (++reads === 2) return new Response(null, { status: 502 })
      if (reads === 3) return Response.json([{ id: 9, name: 'Updated printer' }])
    }
    return respond(url)
  })
  expect(await screen.findByText('Wall printer')).toBeVisible()
  await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
  expect(await screen.findByRole('alert')).toHaveTextContent('Printer data unavailable')
  await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
  expect(await screen.findByText('Updated printer')).toBeVisible()
  expect(fetcher.mock.calls.every(([url]) => url.startsWith('/api/'))).toBe(true)
  expect(reload).not.toHaveBeenCalled()
})

it('boots the real app in the browser language and keeps live updates on display routes', async () => {
  const root = document.createElement('div')
  root.id = 'root'
  document.body.append(root)
  const roots = vi.spyOn(ReactDOM, 'createRoot')
  const language = vi.spyOn(navigator, 'language', 'get').mockReturnValue('de-DE')
  history.replaceState(null, '', '/tv' + fragment)
  vi.stubGlobal('WebSocket', Socket)
  vi.stubGlobal('__APP_VERSION__', 'test')
  const respond = wall(false)
  const calls: Request[] = []
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input instanceof Request ? input : new URL(input, location.origin), init)
    calls.push(request)
    return respond(request.url.slice(location.origin.length))
  })
  try {
    await act(async () => { await import('../../main'); await vi.dynamicImportSettled() })
    expect(await screen.findByText('Wall printer')).toBeInTheDocument()
    expect(screen.getByText('Im Druck: 1/1')).toBeInTheDocument()
    expect(screen.getByTestId('tv-printer-progress')).toHaveTextContent('21%')
    expect(sockets).toHaveLength(1)
    await act(async () => { sockets[0].onopen() })
    act(() => sockets[0].onmessage(new MessageEvent('message', { data: JSON.stringify({
      type: 'printer_telemetry', data: { printer_id: 9, progress: 57 },
    }) })))
    await waitFor(() => expect(screen.getByTestId('tv-printer-progress')).toHaveTextContent('57%'))
    expect(location.pathname).toBe('/tv')
    expect(sockets.map(socket => socket.url)).toEqual([socketUrl])
    const allowed = ['GET /api/v1/printers?active_only=true', 'GET /api/v1/alerts/summary', 'POST /api/v1/auth/ws-token']
    expect(calls.filter(call => call.url === location.origin + exchange)).toHaveLength(1)
    for (const call of calls) {
      expect(call.url).not.toContain(link)
      expect(JSON.stringify([...call.headers])).not.toContain(link)
      if (call.url === location.origin + exchange) {
        expect(call.method).toBe('POST')
        expect(await call.text()).toBe(JSON.stringify({ token: link }))
      } else {
        expect(call.url.startsWith(location.origin + '/')).toBe(true)
        expect(allowed).toContain(call.method + ' ' + call.url.slice(location.origin.length))
        expect(await call.text()).not.toContain(link)
      }
    }
  } finally {
    act(() => { roots.mock.results[0]?.value.unmount() })
    roots.mockRestore()
    language.mockRestore()
    root.remove()
    history.replaceState(null, '', '/')
  }
})

it.each(['/tv', '/tv/'])('an invalid exchange stays on %s with no sign-in or setup requests', async path => {
  const fetcher = open(path + fragment, async () => new Response(null, { status: 401 }))
  expect(await screen.findByRole('alert')).toHaveTextContent('This display link is no longer valid')
  expect(screen.getByText(path)).toBeInTheDocument()
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([exchange])
})

it.each(['/tv', '/tv/'])('a bare %s still requires a signed-in session', async path => {
  const fetcher = open(path, async url => url.startsWith('/api/auth/me') || url.endsWith('/ws-token')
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
