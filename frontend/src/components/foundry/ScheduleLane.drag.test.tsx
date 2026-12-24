import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import toast from 'react-hot-toast'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { Printer } from '../../types'
import { Schedule } from './ScheduleLane'

const api = vi.hoisted(() => ({ timeline: vi.fn(), move: vi.fn(), canDo: vi.fn() }))
vi.mock('../../api', () => ({
  timeline: { get: api.timeline }, jobActions: { move: api.move }, config: { get: async () => ({}) },
}))
vi.mock('../../permissions', () => ({ canDo: api.canDo, getCurrentUser: () => null }))
vi.mock('react-hot-toast', () => ({ default: { error: vi.fn(), success: vi.fn() } }))
vi.mock('../jobs/TimelineJobDetail', () => ({ default: ({ block }) => <p>Details for job {block.job_id}</p> }))

const now = new Date(2026, 10, 4, 9, 37).getTime()
const at = (minutes: number) => new Date(new Date(2026, 10, 4, 9).getTime() + minutes * 60000).toISOString()
const printers = [{ id: 11, name: 'West' }, { id: 22, name: 'East' }] as Printer[]
const job = { job_id: 3, printer_id: 11, display_name: 'Hinge', status: 'scheduled', start: at(60), end: at(180) }
const mouse = { pointerId: 1, pointerType: 'mouse', button: 0, clientX: 250, clientY: 25 }
const destination = { ...mouse, clientX: 539, clientY: 25 }

async function mount({ status = 'scheduled', hours = 12, rangeControl = true } = {}) {
  localStorage.setItem('odin-foundry-timeline-hours', String(hours))
  api.timeline.mockResolvedValue({ slots: [{ ...job, status }, { ...job, job_id: 4, display_name: 'Nut', start: at(300), end: at(360) }] })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const { container } = render(<QueryClientProvider client={client}><MemoryRouter>
    <Schedule printers={printers} now={now} rangeControl={rangeControl} />
  </MemoryRouter></QueryClientProvider>)
  const bar = await screen.findByRole('button', { name: /^Hinge ·/ })
  const lanes = [...container.querySelectorAll<HTMLElement>('.f-lane-timed')]
  lanes.forEach((lane, i) => vi.spyOn(lane, 'getBoundingClientRect').mockReturnValue(new DOMRect(100, i * 60, 1200, 52)))
  Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: (x: number, y: number) =>
    lanes.find(lane => {
      const rect = lane.getBoundingClientRect()
      return x >= rect.left && x < rect.right && y >= rect.top && y < rect.bottom
    }) ?? null })
  return { bar, lanes, preview: () => container.querySelector('.f-lane-preview') }
}

beforeEach(() => {
  api.canDo.mockImplementation(action => action === 'timeline.move')
  api.move.mockResolvedValue({ success: true })
  vi.stubGlobal('ResizeObserver', class {
    constructor(private callback: ResizeObserverCallback) {}
    observe() { this.callback([{ contentRect: { width: 1200 } } as ResizeObserverEntry], this as unknown as ResizeObserver) }
    disconnect() {}
  })
})
afterEach(() => {
  cleanup()
  Reflect.deleteProperty(document, 'elementFromPoint')
  localStorage.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

it.each([[12, 255], [24, 525], [72, 1575], [168, 3675]])('snaps to the containing quarter hour on the %sh axis and refreshes from the server', async (hours, minutes) => {
  const { bar, lanes, preview } = await mount({ hours })
  expect(bar).toHaveAccessibleName(/^Hinge · queued/)
  expect(bar).toHaveAccessibleDescription(/Escape.*Move/)
  expect(screen.getByRole('button', { name: /^Nut ·/ })).toHaveAttribute('aria-describedby', bar.getAttribute('aria-describedby'))
  expect(screen.getAllByText(/Escape.*Move/)).toHaveLength(1)
  const start = at(minutes)
  fireEvent.pointerDown(bar, { ...mouse, clientX: 100 + 1200 * 1.5 / hours })
  fireEvent.pointerMove(bar, destination)
  expect(lanes[0].querySelector('time')).toHaveAttribute('datetime', start)
  expect(preview().textContent).toContain(new Date(start).toLocaleTimeString('en', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }))
  expect(api.move).not.toHaveBeenCalled()
  api.timeline.mockResolvedValue({ slots: [{ ...job, start, end: at(hours * 60), display_name: 'Updated hinge' }] })
  fireEvent.pointerUp(bar, destination)
  fireEvent.click(bar, { detail: 1, clientX: mouse.clientX })
  expect(preview()).toBeNull()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(await screen.findByRole('button', { name: /Updated hinge/ })).toBeVisible()
  expect(api.move).toHaveBeenCalledExactlyOnceWith(3, 11, start)
})

it('moves a pending job by pen to an empty printer, using the release position', async () => {
  const { bar, lanes } = await mount({ status: 'pending' })
  const pen = { ...mouse, pointerType: 'pen' }
  fireEvent.pointerDown(bar, pen)
  fireEvent.pointerMove(bar, { ...pen, clientY: 85 })
  expect(lanes[1].querySelector('time')).toHaveAttribute('datetime', at(90))
  fireEvent.pointerUp(bar, { ...pen, clientY: 85, clientX: 326 })
  await waitFor(() => expect(api.move).toHaveBeenCalledExactlyOnceWith(3, 22, at(135)))
})

it('keeps a movement under five pixels as a click on the job', async () => {
  const { bar, preview } = await mount()
  const point = { ...mouse, clientX: 253, clientY: 28 }
  fireEvent.pointerDown(bar, mouse)
  fireEvent.pointerMove(bar, point)
  expect(preview()).toBeNull()
  fireEvent.pointerUp(bar, point)
  fireEvent.click(bar, { detail: 1, clientX: point.clientX })
  expect(within(screen.getByRole('dialog')).getByText('Details for job 3')).toBeVisible()
  expect(api.move).not.toHaveBeenCalled()
})

it.each(['Escape', 'pointercancel', 'between rows', 'past the end'])('cancels without opening the job on %s', async reason => {
  const { bar, preview } = await mount()
  fireEvent.pointerDown(bar, mouse)
  fireEvent.pointerMove(bar, destination)
  expect(preview()).toBeInTheDocument()
  if (reason === 'Escape') fireEvent.keyDown(window, { key: 'Escape' })
  if (reason === 'pointercancel') fireEvent.pointerCancel(bar, mouse)
  if (reason === 'Escape' || reason === 'pointercancel') expect(preview()).toBeNull()
  fireEvent.pointerUp(bar, { ...destination, clientY: reason === 'between rows' ? 56 : 25, clientX: reason === 'past the end' ? 1301 : 539 })
  fireEvent.click(bar, { detail: 1, clientX: mouse.clientX })
  expect(preview()).toBeNull()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(api.move).not.toHaveBeenCalled()
})

it.each(['permission denied', 'printing', 'paused', 'phone', 'dashboard', 'touch'])('does not drag with %s', async reason => {
  if (reason === 'permission denied') api.canDo.mockReturnValue(false)
  if (reason === 'phone') vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 767px)' }))
  const { bar, preview } = await mount({ status: ['printing', 'paused'].includes(reason) ? reason : 'scheduled', rangeControl: reason !== 'dashboard' })
  if (reason !== 'touch') expect(bar).not.toHaveAttribute('aria-describedby')
  fireEvent.pointerDown(bar, { ...mouse, pointerType: reason === 'touch' ? 'touch' : 'mouse' })
  fireEvent.pointerMove(bar, destination)
  expect(preview()).toBeNull()
  fireEvent.pointerUp(bar, destination)
  expect(api.move).not.toHaveBeenCalled()
})

it('shows the server refusal and keeps the original bar in place', async () => {
  const { bar, lanes, preview } = await mount()
  const left = bar.style.left
  api.move.mockRejectedValueOnce(new Error('Time slot conflicts with another job'))
  fireEvent.pointerDown(bar, mouse)
  fireEvent.pointerMove(bar, { ...destination, clientY: 85 })
  expect(lanes[1].querySelector('time')).toBeVisible()
  fireEvent.pointerUp(bar, { ...destination, clientY: 85 })
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Move failed: Time slot conflicts with another job'))
  expect(preview()).toBeNull()
  expect(lanes[0]).toContainElement(bar)
  expect(bar.style.left).toBe(left)
  expect(bar).toBeVisible()
  expect(lanes[1].querySelector('.f-lane-block')).toBeNull()
})
