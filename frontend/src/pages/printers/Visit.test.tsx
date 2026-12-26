import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { type NextVisit } from '../../api/visits'
import Visit from './Visit'

const api = vi.hoisted(() => ({ visit: vi.fn(), clear: vi.fn(), suggestion: vi.fn(), start: vi.fn(), allowed: true }))
vi.mock('../../permissions', () => ({ canDo: () => api.allowed, getCurrentUser: () => ({ role: 'admin' }) }))
vi.mock('../../api', () => ({ printers: { plateCleared: api.clear } }))
vi.mock('../../api/visits', () => ({ nextVisit: api.visit }))
vi.mock('../../api/jobCompletion', () => ({ jobCompletion: { suggestion: api.suggestion, start: api.start } }))

const plate = { needed: true, last_print_ended_at: null, has_waiting_job: false, releases_job: null }
const job = { id: 2, name: 'Lid', reason: 'Scheduler queue order', duration_hours: 1,
  ends_at: '2026-12-14T13:00:00Z', ends_before_following_visit: true }
const press = { id: 4, name: 'Press' }
const visit: NextVisit = {
  generated_at: '2026-12-14T12:00:00Z', following_visit_start: '2026-12-14T15:00:00Z',
  visit: { start: '2026-12-14T12:00:00Z', end: '2026-12-14T12:30:00Z', active: true },
  bring: [{ material: 'PLA_CF', color: 'Blue', slots: 1, printers: ['West'], stock_g: 250 }],
  printers: [
    { printer: { id: 3, name: 'West' }, state: 'ready_now', finishes_at: null, clear_plate: plate, next_job: job,
      filament: 'change_needed', load: [{ material: 'PLA_CF', color: 'Blue', slot: 2 }] },
    { printer: press, state: 'still_printing', finishes_at: null, clear_plate: { ...plate, needed: false },
      next_job: { ...job, id: 3, name: 'Base', ends_at: null }, filament: 'verify_needed', load: [] },
  ],
  unknown: [{ printer: press, reason: 'Check filament at the printer', required: [{ material: 'PETG_CF', color: 'Red' }] }],
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/visit']}><Visit /></MemoryRouter></QueryClientProvider>)
}

beforeEach(() => {
  api.allowed = true
  api.visit.mockResolvedValue(visit)
  api.suggestion.mockResolvedValue({ job_id: 2, fingerprint: 'f'.repeat(64), reason: job.reason, filament: 'change_needed' })
})
afterEach(() => {
  cleanup()
  vi.resetAllMocks()
  vi.unstubAllGlobals()
  delete document.documentElement.dataset.themeFamily
})

it.each(['classic', 'foundry', 'fjord'])('shows the visit, packing list and ordered actions in %s', async family => {
  document.documentElement.dataset.themeFamily = family
  mount()
  const start = await screen.findByRole('button', { name: 'Bed clear, start next' })
  expect(screen.getByRole('heading', { name: 'Current visit' })).toBeVisible()
  expect(screen.getByText('PLA-CF Blue').parentElement).toHaveTextContent('1 slot · 250 g on hand')
  const load = screen.getByText('Load PLA-CF Blue in slot 2')
  expect(screen.getByRole('button', { name: 'Plate cleared' }).compareDocumentPosition(load)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  expect(load.compareDocumentPosition(start)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  expect(screen.getByText(/Before the following visit/)).toBeVisible()
  expect(screen.getByText('PETG-CF · Red')).toBeVisible()
  expect(api.suggestion).toHaveBeenCalledTimes(1)
})

function device(width: number, height: number, coarse = true, viewportWidth = width, viewportHeight = height) {
  vi.stubGlobal('screen', { width, height })
  vi.stubGlobal('innerWidth', viewportWidth)
  vi.stubGlobal('innerHeight', viewportHeight)
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: (query === '(pointer: coarse)' && coarse) ||
      (query === '(max-width: 639px)' && viewportWidth <= 639) ||
      (query === '(max-width: 639px), (pointer: coarse) and (max-height: 639px)' &&
        (viewportWidth <= 639 || (coarse && viewportHeight <= 639))),
  }))
}

const phones = [[390, 844], [844, 390]]

it.each(phones)('keeps local phone ticks without starting jobs or assigning slots at %i by %i', async (width, height) => {
  device(width, height)
  mount()
  await screen.findByText('Next job · Lid')
  const tick = screen.getByRole('checkbox', { name: /Load PLA-CF Blue/ })
  fireEvent.click(tick)
  expect(tick).toBeChecked()
  expect(screen.getByRole('button', { name: 'Plate cleared' })).toBeVisible()
  expect(screen.getByText(/Start and manage prints on an iPad/)).toBeVisible()
  expect(api.clear).not.toHaveBeenCalled()
  expect(api.suggestion).not.toHaveBeenCalled()
  expect(screen.queryByRole('button', { name: /start next|assign/i })).toBeNull()
})

it.each(phones)('describes where to set attended hours without a phone setup link at %i by %i', async (width, height) => {
  device(width, height)
  api.visit.mockResolvedValue({ ...visit, visit: null, reason: 'Attended hours are off.' })
  mount()
  const message = await screen.findByText(/Attended hours are off/)
  expect(screen.queryByRole('link')).toBeNull()
  expect(message).toHaveTextContent(/Settings.*General.*Attended hours/)
})

it.each([
  ['unfolded foldable', 690, 800, true, 690, 800],
  ['portrait iPad Mini', 744, 1133, true, 744, 602],
  ['landscape iPad Mini', 1133, 744, true, 1133, 602],
  ['split view', 744, 1133, true, 390, 844],
  ['narrow desktop window', 1440, 900, false, 390, 844],
  ['fine pointer on a small screen', 390, 844, false, 390, 844],
  ['tablet at the cutoff', 600, 800, true, 600, 800],
] as const)('keeps start and setup controls on a %s', async (_, width, height, coarse, vw, vh) => {
  device(width, height, coarse, vw, vh)
  mount()
  expect(await screen.findByRole('button', { name: 'Bed clear, start next' })).toBeVisible()
  expect(screen.queryByRole('checkbox', { name: /Load PLA-CF Blue/ })).toBeNull()
  api.visit.mockResolvedValue({ ...visit, visit: null, reason: 'Attended hours are off.' })
  fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
  expect(await screen.findByRole('link', { name: 'Open attended hours' })).toBeVisible()
})

it('offers no writes to a viewer and links to attended hours without a window', async () => {
  api.allowed = false
  mount()
  expect(await screen.findByText('Next job · Lid')).toBeVisible()
  expect(screen.getByText('Plate not cleared yet')).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Plate cleared' })).toBeNull()
  expect(api.suggestion).not.toHaveBeenCalled()
  api.visit.mockResolvedValue({ ...visit, visit: null, reason: 'Attended hours are off.' })
  fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
  const hours = await screen.findByRole('link', { name: 'Open attended hours' })
  expect(hours).toHaveAttribute('href', '/settings?tab=general#settings-attended-hours')
  expect(hours).toHaveClass('phone-link')
})

it('keeps the new confirmation visible on a queue change and reloads the visit after success', async () => {
  const message = 'The queue changed since you looked. Check what is waiting and confirm again.'
  api.clear.mockRejectedValueOnce(Object.assign(new Error(message), { status: 409, detail: { message, plate_clear: {
    ...plate, has_waiting_job: true, releases_job: { id: 33, name: 'Bracket' },
  } } })).mockResolvedValueOnce({ message: 'Plate clear recorded' })
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Plate cleared' }))
  const dialog = within(screen.getByRole('dialog'))
  fireEvent.click(dialog.getByRole('button', { name: 'Plate cleared' }))
  expect(await dialog.findByRole('status')).toHaveTextContent(message)
  expect(api.clear).toHaveBeenCalledExactlyOnceWith(3, { expected_release_job_id: null })
  fireEvent.click(dialog.getByRole('button', { name: 'Plate cleared, release job' }))
  await waitFor(() => expect(api.visit).toHaveBeenCalledTimes(2))
  expect(api.clear).toHaveBeenLastCalledWith(3, { expected_release_job_id: 33 })
})

it('does not let a different suggestion start under the displayed job', async () => {
  api.suggestion.mockResolvedValue({ job_id: 44, fingerprint: 'a'.repeat(64) })
  mount()
  expect(await screen.findByText(/The next job changed/)).toBeVisible()
  expect(screen.queryByRole('button', { name: /start next/i })).toBeNull()
})

it('refreshes the visit after a confirmed start through the existing panel', async () => {
  api.start.mockResolvedValue({ success: true, state: 'dispatched' })
  mount()
  const start = await screen.findByRole('button', { name: 'Bed clear, start next' })
  expect(start).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox', { name: /I checked the printer/ }))
  fireEvent.click(start)
  await waitFor(() => expect(api.visit).toHaveBeenCalledTimes(2))
  expect(api.start).toHaveBeenCalledExactlyOnceWith(3, expect.objectContaining({ suggested_job_id: 2, bed_clear_confirmed: true }))
})

it('reloads the visit after a refused start, so the steps shown match the job', async () => {
  api.start.mockRejectedValueOnce(new Error('The suggestion changed.'))
  mount()
  const start = await screen.findByRole('button', { name: 'Bed clear, start next' })
  fireEvent.click(screen.getByRole('checkbox', { name: /I checked the printer/ }))
  fireEvent.click(start)
  expect(await screen.findByText('The suggestion changed.')).toBeVisible()
  await waitFor(() => expect(api.visit).toHaveBeenCalledTimes(2))
})
