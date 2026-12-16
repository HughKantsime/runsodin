import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import type { Job, Printer } from '../../types'
import { nextJob, readQueue, useFloorData, useFoundryQueue } from './data'

const mocks = vi.hoisted(() => ({ request: vi.fn(), maySeeJobs: false }))
vi.mock('../../api/client', () => ({ fetchAPI: (...args: unknown[]) => mocks.request(...args) }))
vi.mock('../../api', async () => ({
  alerts: (await import('../../api/notifications')).alerts,
  printers: { list: async () => [] },
  printJobs: { list: async () => [] },
}))
vi.mock('../../permissions', () => ({ getCurrentUser: () => null, canAccessPage: (page: string) => page === 'alerts' || (page === 'jobs' && mocks.maySeeJobs) }))
afterEach(() => { cleanup(); mocks.maySeeJobs = false; vi.clearAllMocks() })

it('skips a missing print file on printer cards and rows until the file returns', () => {
  const printer = { id: 4 } as Printer
  const first = { id: 1, printer_id: 4, status: 'scheduled', print_file_missing: true } as Job
  const second = { id: 2, printer_id: 4, status: 'scheduled', next_on_printer: 'next' } as Job
  expect(nextJob(printer, [first, second])).toBe(second)
  expect(nextJob(printer, [first])).toBeUndefined()
  first.next_on_printer = 'waiting'
  first.waiting_reason = { code: 'dispatch_refused', detail: 'The print file for this job is missing.' }
  expect(nextJob(printer, [first])).toBe(first)
  first.print_file_missing = false
  first.waiting_reason = null
  first.next_on_printer = 'next'
  delete second.next_on_printer
  expect(nextJob(printer, [first, second])).toBe(first)
})

it('asks for the server choice on every page and never substitutes an unmarked job', async () => {
  const printer = { id: 4 } as Printer
  const earlier = { printer_id: 4, status: 'scheduled', scheduled_start: '2026-01-01' }
  const selected = { id: 101, printer_id: 4, status: 'scheduled', next_on_printer: 'next' }
  mocks.request.mockResolvedValueOnce(Array.from({ length: 100 }, (_, id) => ({ ...earlier, id })))
    .mockResolvedValueOnce([selected])
  const jobs = await readQueue()
  expect(mocks.request.mock.calls).toEqual([['/jobs?limit=100&offset=0&include_next=true'], ['/jobs?limit=100&offset=100&include_next=true']])
  expect(nextJob(printer, jobs)).toBe(selected)
  expect(nextJob(printer, jobs.slice(0, 100))).toBeUndefined()
})

it('refreshes with jobs mutations and hides cached choices after access changes', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  mocks.maySeeJobs = true
  const printer = { id: 4 } as Printer
  const first = { id: 1, printer_id: 4, next_on_printer: 'next' }
  const second = { ...first, id: 2 }
  mocks.request.mockResolvedValueOnce([first]).mockResolvedValueOnce([second])
  const { result, rerender, unmount } = renderHook(() => useFoundryQueue(), { wrapper })
  try {
    await waitFor(() => expect(nextJob(printer, result.current.data || [])?.id).toBe(1))
    await act(async () => { await client.invalidateQueries({ queryKey: ['jobs'] }) })
    await waitFor(() => expect(nextJob(printer, result.current.data || [])?.id).toBe(2))
    mocks.maySeeJobs = false
    rerender()
    expect(result.current.data).toBeUndefined()
    expect(mocks.request).toHaveBeenCalledTimes(2)
  } finally {
    unmount()
    client.clear()
  }
})

it('fetches floor notices once per refresh with 2,500 alerts available and keeps every paused printer', async () => {
  const history = Array.from({ length: 2500 }, (_, index) => ({
    id: index + 1,
    // The first 100 printers have old alerts buried under printer 101's noise.
    printer_id: Math.min(index + 1, 101),
    alert_type: 'print_paused',
    is_dismissed: false,
  }))
  mocks.request.mockImplementation(async (path: string) => {
    const url = new URL(path, 'http://localhost')
    if (url.searchParams.get('needs_you') === 'true') {
      // Emulate the server contract; backend tests exercise the SQL reduction.
      return [...new Map(history.map(alert => [alert.printer_id, alert])).values()]
    }
    const offset = Number(url.searchParams.get('offset') || 0)
    const limit = Number(url.searchParams.get('limit') || 25)
    return history.slice(offset, offset + limit)
  })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const { result, unmount } = renderHook(() => useFloorData(), { wrapper })
  try {
    await waitFor(() => expect(result.current.notices.isSuccess).toBe(true))
    expect(mocks.request).toHaveBeenCalledTimes(1)
    expect(mocks.request).toHaveBeenCalledWith('/alerts?needs_you=true')
    expect(result.current.notices.data).toHaveLength(101)
    expect(result.current.notices.data?.map(alert => alert.printer_id)).toEqual(Array.from({ length: 101 }, (_, i) => i + 1))
    await act(async () => { await result.current.notices.refetch() })
    expect(mocks.request).toHaveBeenCalledTimes(2)
    expect(result.current.notices.data).toHaveLength(101)
  } finally {
    unmount()
    client.clear()
  }
})
