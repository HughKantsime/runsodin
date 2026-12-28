// cert-D jobsC: real Timeline page rendered against /timeline, /printers and /jobs/{id} bodies captured by
// tests/test_contracts/test_cert_D_jobsC_wire.py. Only the HTTP client boundary is replaced.
import React from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import Timeline from './Timeline'
import wire from '../../test-fixtures/certD-jobsC-wire.json'

const api = vi.hoisted(() => ({ timeline: vi.fn(), get: vi.fn(), list: vi.fn() }))
vi.mock('../../api', () => ({
  timeline: { get: api.timeline }, printers: { list: vi.fn(async () => wire.printers) },
  jobActions: { move: vi.fn() }, jobs: { get: api.get, list: api.list }, printJobs: { get: vi.fn() },
}))
vi.mock('react-hot-toast', () => ({ default: { success: vi.fn(), error: vi.fn() } }))

const jobsById: Record<number, any> = { 203: wire.job_203, 204: wire.job_204, 205: wire.job_205 }
function mount(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(<QueryClientProvider client={client}><MemoryRouter><Timeline /></MemoryRouter></QueryClientProvider>)
}
declare const process: { env: Record<string, string | undefined> }  // vitest runs under node
beforeEach(() => {
  // Local midnight == UTC midnight so the page's startOfDay(now) matches the captured window start.
  process.env.TZ = 'UTC'
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(new Date('2026-10-12T12:00:00Z'))
  api.timeline.mockResolvedValue(wire.timeline)
  api.get.mockImplementation(async (id: number) => jobsById[id])
})
afterEach(() => { cleanup(); vi.useRealTimers(); vi.clearAllMocks() })

it('centres now on first data and preserves the user’s scroll when a refetch changes a job', async () => {
  const client = new QueryClient()
  const view = mount(client)
  const area = view.container.querySelector<HTMLElement>('.overflow-auto.isolate')!
  Object.defineProperty(area, 'clientWidth', { value: 400 })
  await screen.findAllByText('CertC printing')
  expect(area.scrollLeft).toBe(48 * 20 - 200) // noon, 15-minute slots

  area.scrollLeft = 2800
  api.timeline.mockResolvedValue({
    ...wire.timeline,
    slots: wire.timeline.slots.map(slot => slot.job_id === 204 ? { ...slot, display_name: 'Updated print' } : slot),
  })
  await act(async () => { await client.refetchQueries({ queryKey: ['timeline'] }) })
  await screen.findAllByText('Updated print')
  expect(area.scrollLeft).toBe(2800)
})

it('returns to now on Today, zoom, range and week changes', async () => {
  const view = mount()
  const area = view.container.querySelector<HTMLElement>('.overflow-auto.isolate')!
  await screen.findAllByText('CertC printing')
  area.scrollLeft = 2800
  fireEvent.click(screen.getByRole('button', { name: 'Today' }))
  expect(area.scrollLeft).toBe(48 * 20)
  area.scrollLeft = 2800
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
  expect(area.scrollLeft).toBe(48 * 25)
  area.scrollLeft = 2800
  fireEvent.change(screen.getByLabelText('Days shown'), { target: { value: '14' } })
  await waitFor(() => expect(area.scrollLeft).toBe(48 * 25))
  fireEvent.click(screen.getByRole('button', { name: 'Previous week' }))
  await waitFor(() => expect(area.scrollLeft).toBe((7 * 96 + 48) * 25))
})

it('F04-4.8-01 one Gantt row per captured printer; each captured slot sits only on its printer row', async () => {
  const view = mount()
  await screen.findAllByText('CertC printing')
  const rows = Array.from(view.container.querySelectorAll('.timeline-grid')).map(g => (g as HTMLElement).dataset.printerId)
  for (const printer of wire.printers) {
    expect(printer).toMatchObject({
      telemetry_at: null, mc_percent: null, mc_remaining_time: null, layer_num: null, total_layer_num: null,
      speed_level: null, speed_percent: null, pending_control: null, unavailable_controls: [], unproven_controls: [],
      support_source: expect.any(String), unidentified_rack: false,
    })
  }
  expect(rows).toEqual(wire.printers.map((p: any) => String(p.id)))
  const p9 = view.container.querySelector('.timeline-grid[data-printer-id="9"]') as HTMLElement
  const p10 = view.container.querySelector('.timeline-grid[data-printer-id="10"]') as HTMLElement
  expect(p9).toHaveTextContent('CertC printing'); expect(p9).not.toHaveTextContent('CertC order scheduled')
  expect(p10).toHaveTextContent('CertC order scheduled'); expect(p10).not.toHaveTextContent('CertC printing')
  expect(api.timeline.mock.calls[0][1]).toBe(7)
})

it('F04-4.8-02 horizontal axis: captured 02:00-05:00 and 06:00-09:00 intervals map to left/width in 15-minute slots, and zoom rescales', async () => {
  const view = mount()
  await screen.findAllByText('CertC printing')
  const block = (printer: number, name: string) => within(view.container.querySelector(`.timeline-grid[data-printer-id="${printer}"]`) as HTMLElement).getByText(name).parentElement!.parentElement!
  // default slotWidth 20px, SLOT_MINUTES 15: 02:00 -> slot 8 -> 160px, 3h -> 12 slots -> 238px; 06:00 -> 480px
  expect(block(10, 'CertC order scheduled')).toHaveStyle({ left: '160px', width: '238px' })
  expect(block(9, 'CertC printing')).toHaveStyle({ left: '480px', width: '238px' })
  expect(screen.getAllByText('02:00').length).toBeGreaterThan(0)
  fireEvent.click(view.container.querySelector('.lucide-zoom-in')!.closest('button')!)
  expect(block(10, 'CertC order scheduled')).toHaveStyle({ left: '200px', width: '298px' })
})

// The "Job Details" drawer shows the slicer estimate alongside the job's actual start/end and actual duration.
it.each(['desktop', 'mobile'])('F04-4.7-02 one merged completed print on %s opens the queue job with its schedule and actual duration', async surface => {
  vi.setSystemTime(new Date('2026-10-11T13:00:00Z'))
  api.timeline.mockResolvedValue(wire.timeline_two_day)
  const view = mount()
  await screen.findAllByText('CertC printing')
  const region = view.container.querySelector<HTMLElement>(surface === 'desktop' ? '.timeline-grid[data-printer-id="9"]' : '.md\\:hidden')!
  const block = within(region).getByRole('button', { name: /CertC completed overdue/ })
  expect(block).toHaveAttribute('data-timeline-job', '205')
  if (surface === 'desktop') expect(block).toHaveStyle({ left: '800px', width: '198px' })
  else expect(block).toHaveTextContent('2h 30m')
  fireEvent.click(block)
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(205))
  expect(await screen.findByText('Priority')).toBeInTheDocument()
  expect(screen.getByText('Duration').closest('div')).toHaveTextContent('Duration2h 0m')
  expect(screen.getByText('Actual duration').closest('div')).toHaveTextContent('Actual duration2h 30m')
  expect(screen.getByText('Estimated').closest('div')).toHaveTextContent('Estimated2h') // wire duration_hours 2.0 kept
})

it('uses each matching Jobs total even with printers but no scheduled work', async () => {
  api.timeline.mockResolvedValue({ ...wire.timeline, slots: [] })
  const waiting = [{ status: 'pending', hold: false }, { status: 'pending', hold: true }, { status: 'scheduled', hold: true }]
  api.list.mockImplementation(async (statuses, _org, params, total) => {
    const rows = waiting.filter(job => statuses.includes(job.status) && (!params.held || job.hold))
    total(rows.length)
    return rows.slice(0, params.limit)
  })
  mount()
  expect(await screen.findByRole('link', { name: 'Pending (2)' })).toHaveAttribute('href', '/jobs?status=pending')
  expect(screen.getByRole('link', { name: 'of which 1 held' })).toHaveAttribute('href', '/jobs?status=pending&held=1')
  expect(screen.getByRole('link', { name: 'Scheduled on hold (1)' })).toHaveAttribute('href', '/jobs?status=scheduled&held=1')
  expect(api.list).toHaveBeenCalledWith(['pending'], null, expect.objectContaining({ limit: 1, held: true }), expect.any(Function))
  expect(api.list).toHaveBeenCalledWith(['pending'], null, expect.objectContaining({ limit: 1, held: false }), expect.any(Function))
})
