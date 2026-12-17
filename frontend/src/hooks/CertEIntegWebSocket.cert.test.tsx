// Cert-E integ F14 14.3: the real useWebSocket hook consumes the producer wire fixture
// captured from the real create_app() /ws endpoint (tests/test_contracts/test_cert_E_integ_ws.py).
import { cleanup, renderHook, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider, QueryObserver } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import useWebSocket from './useWebSocket'
import wire from '../test-fixtures/cert-E-integ-ws-telemetry.json'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function mount() {
  const sockets: any[] = []
  class Socket {
    url: string
    onmessage: any
    sent: any[] = []
    constructor(url: string) { this.url = url; sockets.push(this) }
    send(v: any) { this.sent.push(v) }
    close() {}
  }
  const fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({ token: 'synthetic-ws-token' }) }))
  vi.stubGlobal('WebSocket', Socket)
  vi.stubGlobal('fetch', fetchMock)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['printers'], structuredClone(wire.printers_list))
  client.setQueryData(['printer', '9001'], structuredClone(wire.printer_detail))
  const wrapper = ({ children }: any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  renderHook(() => useWebSocket(), { wrapper })
  return { client, sockets, fetchMock }
}

describe('CertEInteg WebSocket live push', () => {
  it('connects to /ws with a ws-token and patches the printers cache from the real telemetry frame', async () => {
    const { client, sockets, fetchMock } = mount()
    await waitFor(() => expect(sockets[0]?.onmessage).toBeTypeOf('function'))
    expect(fetchMock).toHaveBeenCalledWith('/api/auth/ws-token', expect.objectContaining({ method: 'POST' }))
    expect(new URL(sockets[0].url).pathname).toBe('/ws')
    expect(new URL(sockets[0].url).searchParams.get('token')).toBe('synthetic-ws-token')
    const frame = wire.frames[0]
    act(() => sockets[0].onmessage({ data: JSON.stringify(frame) }))
    const printer: any = (client.getQueryData(['printers']) as any[]).find(p => p.id === 9001)
    expect(printer.nozzle_temp).toBe(frame.data.nozzle_temp)
    expect(printer.bed_temp).toBe(frame.data.bed_temp)
    expect(printer.gcode_state).toBe(frame.data.state)
    expect(printer.mc_percent).toBe(frame.data.progress)
  })

  it('updates printer detail from the same telemetry frame as the list', async () => {
    const { client, sockets } = mount()
    await waitFor(() => expect(sockets[0]?.onmessage).toBeTypeOf('function'))
    act(() => sockets[0].onmessage({ data: JSON.stringify(wire.frames[0]) }))
    expect(client.getQueryData(['printer', '9001'])).toMatchObject({ mc_percent: wire.frames[0].data.progress })
  })
})

it('refetches active spool and library lists once after a burst of inventory events', async () => {
  const { sockets, client } = mount()
  await waitFor(() => expect(sockets[0]?.onmessage).toBeTypeOf('function'))
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  vi.useFakeTimers()
  try {
    for (const type of ['inventory.spool_updated', 'inventory.filament_created']) {
      act(() => sockets[0].onmessage({ data: JSON.stringify({ type, data: { id: 1, org_id: null, changed: ['name'] } }) }))
      act(() => vi.advanceTimersByTime(300))
    }
    expect(invalidate).not.toHaveBeenCalled()
    act(() => vi.advanceTimersByTime(200))
    expect(invalidate.mock.calls.map(([arg]) => arg.queryKey)).toEqual([['spools'], ['filaments']])
  } finally { vi.useRealTimers() }
})

it('refetches the open Timeline when another operator moves a scheduled job', async () => {
  const { sockets, client } = mount()
  const key = ['timeline', 'foundry', '2026-12-01', 24]
  const read = vi.fn().mockResolvedValueOnce([{ start: '12:00' }]).mockResolvedValueOnce([{ start: '16:30' }])
  const observer = new QueryObserver(client, { queryKey: key, queryFn: read })
  const unsubscribe = observer.subscribe(() => {})
  try {
    await waitFor(() => expect(client.getQueryData(key)).toEqual([{ start: '12:00' }]))
    await waitFor(() => expect(sockets[0]?.onmessage).toBeTypeOf('function'))
    act(() => sockets[0].onmessage({ data: JSON.stringify({ type: 'job_schedule_changed', data: { job_id: 201 } }) }))
    await waitFor(() => expect(client.getQueryData(key)).toEqual([{ start: '16:30' }]))
  } finally { unsubscribe() }
})

it('never asks on connection and delivers background notifications when already granted', async () => {
  const request = vi.fn()
  const shown = vi.fn()
  class BrowserNotice {
    static permission = 'default'
    static requestPermission = request
    constructor(title: string) { shown(title) }
  }
  vi.stubGlobal('Notification', BrowserNotice)
  const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
  try {
    const { sockets } = mount()
    await waitFor(() => expect(sockets[0]?.onmessage).toBeTypeOf('function'))
    const alert = () => sockets[0].onmessage({ data: JSON.stringify({ type: 'alert_new', data: { title: 'Sample' } }) })
    act(alert)
    expect(shown).not.toHaveBeenCalled()
    BrowserNotice.permission = 'granted'
    act(alert)
    expect(shown).toHaveBeenCalledWith('Sample')
    expect(request).not.toHaveBeenCalled()
  } finally { hidden.mockRestore() }
})

it('refreshes both dashboard summaries, TV and printer notices on a local alert change', async () => {
  const { client } = mount()
  const keys = [['dash-alert-summary'], ['alert-summary'], ['alert-summary-tv'], ['alerts', 'foundry']]
  const observers = keys.map(queryKey => {
    const queryFn = vi.fn(async () => 0)
    client.setQueryData(queryKey, 1)
    return new QueryObserver(client, { queryKey, queryFn, staleTime: Infinity }).subscribe(() => {})
  })
  try {
    act(() => window.dispatchEvent(new Event('odin:alerts-changed')))
    await waitFor(() => expect(keys.map(key => client.getQueryData(key))).toEqual([0, 0, 0, 0]))
  } finally { observers.forEach(stop => stop()) }
})
