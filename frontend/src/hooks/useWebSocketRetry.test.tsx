import { cleanup, render, renderHook, act, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LivePrintValues from '../components/printers/LivePrintValues'
import { sharePrinterData } from '../utils/printerLiveValues'
import useWebSocket, { tokenRetryDelayMs } from './useWebSocket'

// Regression (screen check 2026-11-13): a refused live-updates token (HTTP 429 after several
// reloads) ended the hook for good, so the page showed no live updates until it was reloaded.

let sockets: any[]
class Socket {
  onopen: any; onclose: any; onmessage: any; onerror: any
  constructor(public url: string) { sockets.push(this) }
  close() {}
}
const wrapper = ({ children }: any) => <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
const reply = (status: number, token?: string) => ({ ok: status === 200, status, json: async () => ({ token }) })
const settle = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms) }) }

beforeEach(() => { sockets = []; vi.useFakeTimers(); vi.stubGlobal('WebSocket', Socket) })
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals() })

describe('live updates paused', () => {
  it('counts from mount across failed token requests', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(429)))
    const { result } = renderHook(() => useWebSocket(), { wrapper })
    expect(result.current.paused).toBe(false)
    await settle(19900)
    expect(result.current.paused).toBe(false)
    await settle(100)
    expect(result.current.paused).toBe(true)
  })

  it('cancels the countdown when a socket opens at five seconds', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(200, 'local-token')))
    const { result } = renderHook(() => useWebSocket(), { wrapper })
    await settle(5000)
    act(() => sockets[0].onopen())
    await settle(55000)
    expect(result.current.paused).toBe(false)
  })

  it.each(['close', 'silence'])('counts from the loss of an open socket (%s) across failed connections', async loss => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(200, 'local-token')))
    const { result } = renderHook(() => useWebSocket(), { wrapper })
    await settle(5000)
    act(() => sockets[0].onopen())
    if (loss === 'close') act(() => sockets[0].onclose())
    else await settle(75000)
    await settle(5000)
    act(() => sockets[1].onclose())
    await settle(14999)
    expect(result.current.paused).toBe(false)
    await settle(1)
    expect(result.current.paused).toBe(true)
    act(() => sockets[1].onopen())
    expect(result.current.paused).toBe(true)
    act(() => sockets[2].onopen())
    expect(result.current.paused).toBe(false)
  })

  it('clears an existing pause when the session is refused', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(reply(503)).mockResolvedValueOnce(reply(503))
      .mockResolvedValueOnce(reply(503)).mockResolvedValue(reply(401)))
    const { result } = renderHook(() => useWebSocket(), { wrapper })
    await settle(20000)
    expect(result.current.paused).toBe(true)
    await settle(15000)
    expect(result.current.paused).toBe(false)
  })

  it('leaves no timer or update after unmount at ten seconds', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(503)))
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {})
    const { result, unmount } = renderHook(() => useWebSocket(), { wrapper })
    await settle(10000)
    unmount()
    expect(vi.getTimerCount()).toBe(0)
    await settle(20000)
    expect(result.current.paused).toBe(false)
    expect(errors).not.toHaveBeenCalled()
    errors.mockRestore()
  })
})

describe('live updates token retry', () => {
  it('backs off 5, 10, 20, 40 then 60 seconds', () => {
    expect([0, 1, 2, 3, 4, 5, 50].map(tokenRetryDelayMs)).toEqual([5000, 10000, 20000, 40000, 60000, 60000, 60000])
  })

  it('asks again after a rate-limited token and connects once one is issued', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(reply(429)).mockResolvedValueOnce(reply(503)).mockResolvedValue(reply(200, 'synthetic-local-token'))
    vi.stubGlobal('fetch', fetchMock)
    renderHook(() => useWebSocket(), { wrapper })
    await settle(0)
    expect(fetchMock).toHaveBeenCalledTimes(1); expect(sockets).toHaveLength(0)
    await settle(4999); expect(fetchMock).toHaveBeenCalledTimes(1)
    await settle(1); expect(fetchMock).toHaveBeenCalledTimes(2); expect(sockets).toHaveLength(0)
    await settle(10000)
    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(sockets).toHaveLength(1)
    expect(sockets[0].url).toContain('/ws?token=synthetic-local-token')
  })

  it('retries after a network error too', async () => {
    const fetchMock = vi.fn().mockRejectedValueOnce(new TypeError('offline')).mockResolvedValue(reply(200, 'synthetic-local-token'))
    vi.stubGlobal('fetch', fetchMock)
    renderHook(() => useWebSocket(), { wrapper })
    await settle(5000)
    expect(sockets).toHaveLength(1)
  })

  it('backs off after refusals with a live session and resets after connecting', async () => {
    const issued = reply(200, 'synthetic-local-token')
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(reply(403)).mockResolvedValueOnce(reply(200))
      .mockResolvedValueOnce(reply(403)).mockResolvedValueOnce(reply(200))
      .mockResolvedValueOnce(issued).mockResolvedValueOnce(reply(429)).mockResolvedValue(issued)
    vi.stubGlobal('fetch', fetchMock)
    renderHook(() => useWebSocket(), { wrapper })
    const post = ['/api/auth/ws-token', { method: 'POST', credentials: 'include' }]
    const check = ['/api/auth/me', { credentials: 'include' }]
    await settle(4999)
    expect(fetchMock.mock.calls).toEqual([post, check])
    await settle(1)
    expect(fetchMock.mock.calls).toEqual([post, check, post, check])
    await settle(9999)
    expect(fetchMock).toHaveBeenCalledTimes(4)
    expect(sockets).toHaveLength(0)
    await settle(1)
    expect(fetchMock.mock.calls).toEqual([post, check, post, check, post])
    expect(sockets).toHaveLength(1)
    act(() => { sockets[0].onopen(); sockets[0].onclose() })
    await settle(5000)
    expect(fetchMock).toHaveBeenCalledTimes(6)
    await settle(5000)
    expect(sockets).toHaveLength(2)
  })

  it.each([401, 403])('does not keep asking once the session is refused (%i)', async status => {
    const fetchMock = vi.fn().mockResolvedValueOnce(reply(401)).mockResolvedValue(reply(status))
    vi.stubGlobal('fetch', fetchMock)
    const { result } = renderHook(() => useWebSocket(), { wrapper })
    await settle(120001)
    expect(result.current.paused).toBe(false)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock).toHaveBeenLastCalledWith('/api/auth/me', { credentials: 'include' })
    expect(sockets).toHaveLength(0)
  })

  it.each(['offline', 429, 503])('retries when the session check fails (%s)', async outcome => {
    const fetchMock = vi.fn().mockResolvedValueOnce(reply(403))
    if (outcome === 'offline') fetchMock.mockRejectedValueOnce(new TypeError('offline'))
    else fetchMock.mockResolvedValueOnce(reply(Number(outcome)))
    fetchMock.mockResolvedValue(reply(200, 'synthetic-local-token'))
    vi.stubGlobal('fetch', fetchMock)
    renderHook(() => useWebSocket(), { wrapper })
    await settle(4999)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock).toHaveBeenLastCalledWith('/api/auth/me', { credentials: 'include' })
    await settle(1)
    expect(sockets).toHaveLength(1)
  })

  it('stops retrying when the page goes away', async () => {
    const fetchMock = vi.fn().mockResolvedValue(reply(429))
    vi.stubGlobal('fetch', fetchMock)
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    await settle(0)
    unmount()
    await settle(120000)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it.each(['token', 'rate limit', 'network error', 'refusal'])('ignores an in-flight token request completing after unmount: %s', async (outcome) => {
    let resolve!: (value: ReturnType<typeof reply>) => void
    let reject!: (reason: Error) => void
    const pending = new Promise<ReturnType<typeof reply>>((res, rej) => { resolve = res; reject = rej })
    const fetchMock = vi.fn(() => pending)
    vi.stubGlobal('fetch', fetchMock)
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    unmount()
    await act(async () => {
      if (outcome === 'network error') reject(new TypeError('offline'))
      else if (outcome === 'refusal') resolve(reply(403))
      else resolve(outcome === 'token' ? reply(200, 'synthetic-local-token') : reply(429))
    })
    expect(sockets).toHaveLength(0)
    expect(vi.getTimerCount()).toBe(0)
    await settle(120000)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(sockets).toHaveLength(0)
  })

  it('ignores a session check that finishes after unmount', async () => {
    let resolve!: (value: ReturnType<typeof reply>) => void
    const session = new Promise<ReturnType<typeof reply>>((res) => { resolve = res })
    const fetchMock = vi.fn().mockResolvedValueOnce(reply(403)).mockReturnValueOnce(session)
    vi.stubGlobal('fetch', fetchMock)
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    await settle(0)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    unmount()
    await act(async () => { resolve(reply(200)) })
    expect(sockets).toHaveLength(0)
    expect(vi.getTimerCount()).toBe(0)
    await settle(120000)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(sockets).toHaveLength(0)
  })

  it('ignores a token body that finishes decoding after unmount', async () => {
    let resolve!: (value: { token: string }) => void
    const body = new Promise<{ token: string }>((res) => { resolve = res })
    const json = vi.fn(() => body)
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json })
    vi.stubGlobal('fetch', fetchMock)
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    await settle(0)
    expect(json).toHaveBeenCalledTimes(1)
    unmount()
    await act(async () => { resolve({ token: 'synthetic-local-token' }) })
    expect(sockets).toHaveLength(0)
    expect(vi.getTimerCount()).toBe(0)
    await settle(120000)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(sockets).toHaveLength(0)
  })

  it('keeps the replacement socket available for cleanup when the old socket closes late', async () => {
    const fetchMock = vi.fn().mockResolvedValue(reply(200, 'synthetic-local-token'))
    vi.stubGlobal('fetch', fetchMock)
    let client = new QueryClient()
    const changingWrapper = ({ children }: any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    const { rerender, unmount } = renderHook(() => useWebSocket(), { wrapper: changingWrapper })
    await settle(0)
    const oldSocket = sockets[0]
    act(() => oldSocket.onopen())
    oldSocket.close = vi.fn()
    await settle(3000)
    // Changing the client restarts the effect; the old socket's close event is still queued.
    client = new QueryClient()
    rerender()
    await settle(0)
    expect(oldSocket.close).toHaveBeenCalledTimes(1)
    expect(sockets).toHaveLength(2)
    const currentSocket = sockets[1]
    currentSocket.close = vi.fn()
    act(() => currentSocket.onopen())
    act(() => oldSocket.onclose())
    unmount()
    expect(currentSocket.close).toHaveBeenCalledTimes(1)
    expect(vi.getTimerCount()).toBe(0)
    await settle(120000)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(sockets).toHaveLength(2)
  })

  it('does not schedule a retry or request a token when the socket closes after unmount', async () => {
    const fetchMock = vi.fn().mockResolvedValue(reply(200, 'synthetic-local-token'))
    vi.stubGlobal('fetch', fetchMock)
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    await settle(0)
    expect(sockets).toHaveLength(1)
    const socket = sockets[0]
    act(() => socket.onopen())
    // Browsers deliver close asynchronously, after effect cleanup has cleared its timer.
    socket.close = vi.fn(() => setTimeout(() => socket.onclose(), 0))
    unmount()
    expect(socket.close).toHaveBeenCalledTimes(1)
    await settle(0)
    const pendingTimers = vi.getTimerCount()
    await settle(120000)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(sockets).toHaveLength(1)
    expect(pendingTimers).toBe(0)
  })

  it('a later failure starts the backoff again from 5 seconds after a good connection', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(reply(429)).mockResolvedValueOnce(reply(200, 'synthetic-local-token')).mockResolvedValueOnce(reply(429)).mockResolvedValue(reply(200, 'synthetic-local-token'))
    vi.stubGlobal('fetch', fetchMock)
    renderHook(() => useWebSocket(), { wrapper })
    await settle(5000); expect(sockets).toHaveLength(1)
    await act(async () => { sockets[0].onclose() })      // server restarts: the hook reconnects in 5 s
    await settle(5000); expect(fetchMock).toHaveBeenCalledTimes(3); expect(sockets).toHaveLength(1)
    await settle(5000); expect(sockets).toHaveLength(2)   // 5 s again, not 10
  })
})

it('closes a silent socket at 75 seconds and refreshes printers when the replacement opens', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(200, 'local-token')))
  const client = new QueryClient()
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const wrapper = ({ children }: any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  renderHook(() => useWebSocket(), { wrapper })
  await settle(0)
  const first = sockets[0]
  first.close = vi.fn() // the dead connection never acknowledges the close
  act(() => first.onopen())
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['printers'] })
  await settle(74999)
  expect(first.close).not.toHaveBeenCalled()
  await settle(1)
  expect(first.close).toHaveBeenCalledOnce()
  await settle(5000)
  expect(sockets).toHaveLength(2)
  invalidate.mockClear()
  act(() => sockets[1].onopen())
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['printers'] })
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['printer'] })
})

it('renews the silence deadline on pings and plain text pongs', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(200, 'local-token')))
  renderHook(() => useWebSocket(), { wrapper })
  await settle(0)
  const socket = sockets[0]
  socket.close = vi.fn()
  socket.send = vi.fn()
  act(() => socket.onopen())
  await settle(60000)
  act(() => socket.onmessage({ data: '{"type":"ping"}' }))
  expect(socket.send).toHaveBeenCalledWith('ping')
  await settle(60000)
  const parse = vi.spyOn(JSON, 'parse')
  try {
    act(() => socket.onmessage({ data: 'pong' }))
    expect(parse).not.toHaveBeenCalledWith('pong')
  } finally { parse.mockRestore() }
  await settle(74999)
  expect(socket.close).not.toHaveBeenCalled()
})

it('refreshes printers when online and on returning to a visible tab', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(200, 'local-token')))
  const client = new QueryClient()
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const wrapper = ({ children }: any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const { unmount } = renderHook(() => useWebSocket(), { wrapper })
  await settle(0)
  act(() => window.dispatchEvent(new Event('online')))
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['printers'] })
  invalidate.mockClear()
  const visible = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
  try {
    act(() => document.dispatchEvent(new Event('visibilitychange')))
    expect(invalidate).not.toHaveBeenCalled()
    visible.mockReturnValue('visible')
    act(() => document.dispatchEvent(new Event('visibilitychange')))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['printers'] })
    unmount()
    invalidate.mockClear()
    window.dispatchEvent(new Event('online'))
    expect(invalidate).not.toHaveBeenCalled()
  } finally { visible.mockRestore() }
})

it('keeps the newest six readings across in-flight refetches and socket frames in list and detail', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(200, 'local-token')))
  const client = new QueryClient({ defaultOptions: { queries: { structuralSharing: sharePrinterData } } })
  const wrapper = ({ children }: any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const list = ['printers', 7], detail = ['printer', '9']
  const empty = { id: 9, mc_percent: null, mc_remaining_time: null, layer_num: null,
    total_layer_num: null, speed_level: null, speed_percent: null, telemetry_at: null }
  client.setQueryData(list, [empty])
  client.setQueryData(detail, empty)
  renderHook(() => useWebSocket(), { wrapper })
  await settle(0)
  const at = '2026-11-20T12:00:00.123456Z'
  const frame = { printer_id: 9, progress: 40, remaining_min: 0, current_layer: 4, total_layers: 10,
    speed_level: 2, speed_percent: 100, telemetry_at: at }
  const send = () => act(() => sockets[0].onmessage({ data: JSON.stringify({ type: 'printer_telemetry', data: frame }) }))
  send()
  const live = { id: 9, mc_percent: 40, mc_remaining_time: 0, layer_num: 4, total_layer_num: 10,
    speed_level: 2, speed_percent: 100, telemetry_at: at }
  for (const stamp of [null, '2026-11-20T12:00:00.123455Z', at, '2026-11-20T12:00:00.123457Z']) {
    const rest = { ...empty, name: 'Renamed', telemetry_at: stamp, speed_percent: 0 }
    await client.fetchQuery({ queryKey: list, queryFn: async () => [rest] })
    await client.fetchQuery({ queryKey: detail, queryFn: async () => rest })
    const expected = stamp && stamp > at ? rest : { ...live, name: rest.name }
    send()
    expect(client.getQueryData(detail)).toMatchObject(expected)
    expect(client.getQueryData(list)).toMatchObject([expected])
  }
})

it('recovers a mounted progress display from REST after a quiet connection is replaced', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(200, 'local-token')))
  const client = new QueryClient({ defaultOptions: { queries: { structuralSharing: sharePrinterData } } })
  let rest = { id: 9, api_type: 'bambu', telemetry_at: null, mc_percent: null, mc_remaining_time: null }
  function Card() {
    useWebSocket()
    const { data } = useQuery({ queryKey: ['printers'], queryFn: async () => [rest] })
    return data && <LivePrintValues printer={data[0]} />
  }
  render(<QueryClientProvider client={client}><Card /></QueryClientProvider>)
  await settle(1)
  const socket = sockets[0]
  socket.close = () => socket.onclose()
  act(() => socket.onopen())
  await settle(1)
  const reading = { printer_id: 9, telemetry_at: new Date().toISOString(), progress: 42 }
  act(() => socket.onmessage({ data: JSON.stringify({ type: 'printer_telemetry', data: reading }) }))
  await settle(1)
  expect(screen.getByText('42%')).toBeVisible()
  await settle(75000)
  expect(screen.getByText('42% as of 1 min ago')).toBeVisible()
  rest = { ...rest, telemetry_at: new Date().toISOString(), mc_percent: 67, mc_remaining_time: 15 }
  await settle(5000)
  act(() => sockets[1].onopen())
  await settle(1)
  expect(screen.getByText('67%')).toBeVisible()
  expect(screen.getByText('15m left')).toBeVisible()
})

it.each(['sparse', 'older'])('applies %s frames to list and detail without losing live values', async kind => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(200, 'local-token')))
  const client = new QueryClient({ defaultOptions: { queries: { structuralSharing: sharePrinterData } } })
  const wrapper = ({ children }: any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const list = ['printers'], detail = ['printer', '9']
  const at = '2026-11-20T12:00:02Z'
  const printer = { id: 9, mc_percent: 42, speed_percent: 125, telemetry_at: at }
  client.setQueryData(list, [printer])
  client.setQueryData(detail, printer)
  renderHook(() => useWebSocket(), { wrapper })
  await settle(0)
  const send = (data: object) => act(() => sockets[0].onmessage({
    data: JSON.stringify({ type: 'printer_telemetry', data: { printer_id: 9, ...data } }),
  }))
  const expectBoth = (expected: object) => {
    expect(client.getQueryData(detail)).toMatchObject(expected)
    expect(client.getQueryData(list)).toMatchObject([expected])
  }
  if (kind === 'older') {
    send({ telemetry_at: '2026-11-20T12:00:01Z', progress: 10, bed_temp: 60, state: 'PAUSE', gcode_file: 'part' })
    expectBoth({ ...printer, bed_temp: 60, gcode_state: 'PAUSE', gcode_file: 'part' })
  } else {
    send({ telemetry_at: '2026-11-20T12:00:03Z', bed_temp: 60 })
    expectBoth({ mc_percent: 42, speed_percent: 125, bed_temp: 60 })
    send({ telemetry_at: '2026-11-20T12:00:04Z', progress: null })
    expectBoth({ mc_percent: null, speed_percent: 125 })
  }
})
