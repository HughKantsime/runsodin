import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import PrinterDetail from './PrinterDetail'

const { actor, hasFeature, canAccessPage, fetchAPI } = vi.hoisted(() => ({
  actor: { id: 3, role: 'admin' }, hasFeature: vi.fn(), canAccessPage: vi.fn(), fetchAPI: vi.fn(),
}))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature }) }))
vi.mock('../../permissions', async original => ({ ...await original(), canAccessPage, getCurrentUser: () => actor }))
vi.mock('../../api/client', async original => ({ ...await original(), fetchAPI }))
afterEach(() => { cleanup(); vi.resetAllMocks(); vi.useRealTimers() })

function mount(role = 'admin', licensed = true, allowed = true, fields: { model?: string; api_host?: string } = {}) {
  canAccessPage.mockImplementation(page => allowed && page === 'maintenance')
  actor.role = role
  hasFeature.mockImplementation(feature => licensed && feature === 'maintenance')
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  client.setQueryData(['auth', 'me'], actor)
  client.setQueryData(['printer', '4'], { id: 4, name: 'West', api_type: 'moonraker', gcode_state: 'IDLE', ...fields })
  client.setQueryData(['printer-maintenance', 4], { state: 'ok' })
  client.setQueryData(['dispatch-recovery', 4], { state: 'no_retained_claim', release_available: false })
  client.setQueryData(['config'], { farm_timezone_effective: { zone: 'Asia/Tokyo' } })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/printers/4']}>
    <Routes><Route path="/printers/:id" element={<PrinterDetail />} /></Routes>
  </MemoryRouter></QueryClientProvider>)
}

it('shows the model and address under the name and the address in the details card', () => {
  fetchAPI.mockResolvedValue([])
  mount('viewer', false, false, { model: 'Voron 2.4', api_host: 'printer.local' })
  expect(screen.getByRole('heading', { name: 'West' }).nextElementSibling).toHaveTextContent(/^Voron 2\.4 @ printer\.local$/)
  expect(screen.getByText('IP Address', { selector: 'dt' }).nextElementSibling).toHaveTextContent(/^printer\.local$/)
})

it('omits the separator and address row when no address is configured', () => {
  fetchAPI.mockResolvedValue([])
  mount('viewer', false, false, { model: 'Voron 2.4' })
  expect(screen.getByRole('heading', { name: 'West' }).nextElementSibling).toHaveTextContent(/^Voron 2\.4$/)
  expect(screen.queryByText('IP Address')).toBeNull()
})

it('falls back to Printer when the model is missing', () => {
  fetchAPI.mockResolvedValue([])
  mount('viewer', false, false, { api_host: 'printer.local' })
  expect(screen.getByRole('heading', { name: 'West' }).nextElementSibling).toHaveTextContent(/^Printer @ printer\.local$/)
})

it.each([
  { print_duration_seconds: 5400, duration_minutes: 95, expected: '• 1h 30m' },
  { print_duration_seconds: null, duration_minutes: 30, expected: '• 30m' },
  { print_duration_seconds: 0, duration_minutes: 30, expected: '• 30m' },
  { print_duration_seconds: null, duration_minutes: null, expected: '' },
])('shows the recent print duration for $print_duration_seconds seconds and $duration_minutes minutes', async ({ expected, ...duration }) => {
  fetchAPI.mockImplementation(async url => url.startsWith('/print-jobs?') ? [
    { id: 1, status: 'completed', display_name: 'Bracket', job_name: 'Part', ...duration },
  ] : [])
  mount('viewer', false, false)
  const name = await screen.findByText('Bracket')
  expect(name.nextElementSibling?.textContent?.trim()).toBe(expected)
})

it('shows the filename when a recent print has no display or job name', async () => {
  fetchAPI.mockImplementation(async url => url.startsWith('/print-jobs?') ? [
    { id: 1, status: 'completed', filename: 'bracket.gcode' },
  ] : [])
  mount('viewer', false, false)
  expect(await screen.findByText('bracket.gcode')).toBeVisible()
})

it('plans maintenance next to the hold, lists every planned window of this printer and cancels one', async () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2099-07-02T10:00:00Z'))
  const row = { id: 21, printer_id: 4, org_id: null, reserved_for_user_id: null, can_cancel: true,
    starts_at: '2099-07-02T11:00:00.000Z', ends_at: '2099-07-02T12:00:00.000Z' }
  let saved = false
  fetchAPI.mockImplementation(async (url, options) => {
    if (url.startsWith('/printers/reservations?')) return [
      { ...row, id: 17, printer_id: 5 }, { ...row, id: 18, org_id: 1 }, { ...row, id: 19, reserved_for_user_id: 3 },
      ...(saved ? [row] : []),
      { ...row, id: 22, can_cancel: false, starts_at: '2099-07-03T11:00:00Z', ends_at: '2099-07-03T12:00:00Z' },
    ]
    if (options?.method === 'POST') saved = true
    if (options?.method === 'DELETE') saved = false
    return []
  })
  mount()
  expect(screen.getByRole('button', { name: 'Set maintenance state' })).toBeVisible()
  expect(screen.getByRole('button', { name: 'Plan maintenance' })).toBeDisabled()
  expect(await screen.findByText(/Maintenance · .* – .* \(Asia\/Tokyo\)/)).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull()
  expect(fetchAPI).toHaveBeenCalledWith('/printers/reservations?from=2099-07-02T10%3A00%3A00.000Z&to=2099-07-16T10%3A00%3A00.000Z')
  fireEvent.click(screen.getByRole('button', { name: 'Plan maintenance' }))
  const drawer = within(screen.getByRole('dialog', { name: 'Plan maintenance on West' }))
  expect(drawer.queryByRole('combobox')).toBeNull()
  fireEvent.change(drawer.getByLabelText('Start'), { target: { value: '2099-07-02T20:00' } })
  fireEvent.change(drawer.getByLabelText('End'), { target: { value: '2099-07-02T21:00' } })
  fireEvent.click(drawer.getByRole('button', { name: 'Plan maintenance' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(fetchAPI).toHaveBeenCalledWith('/printers/4/reservations', { method: 'POST',
    body: JSON.stringify({ starts_at: row.starts_at, ends_at: row.ends_at, note: '' }) })
  // Both windows of this printer are listed; only the one this admin may cancel has the action.
  await waitFor(() => expect(screen.getAllByText(/Maintenance ·/)).toHaveLength(2))
  expect(screen.getAllByRole('button', { name: 'Cancel' })).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull())
  expect(fetchAPI).toHaveBeenCalledWith('/printers/reservations/21', { method: 'DELETE' })
})

it.each([['operator', true], ['admin', false]] as const)('hides planning for role %s and maintenance feature %s', (role, licensed) => {
  fetchAPI.mockResolvedValue([])
  mount(role, licensed)
  expect(screen.queryByRole('button', { name: 'Plan maintenance' })).toBeNull()
  expect(fetchAPI).not.toHaveBeenCalledWith(expect.stringMatching(/^\/printers\/reservations\?/))
})

it('requests the latest five entries only when opened and links to this printer’s history', async () => {
  fetchAPI.mockImplementation(async url => url.startsWith('/maintenance/logs') ? [
    { id: 2, task_name: 'Change nozzle', performed_at: '2026-03-02T12:00:00Z', performed_by: 'Alex', notes: 'Replaced seal' },
    { id: 1, task_name: 'Align bed', performed_at: '2026-03-01T12:00:00Z' },
  ] : [])
  mount('operator')
  const section = screen.getByText('Maintenance history')
  expect(section.closest('details')).not.toHaveAttribute('open')
  expect(fetchAPI).not.toHaveBeenCalledWith(expect.stringMatching(/^\/maintenance\/logs/))
  fireEvent.click(section)
  expect(await screen.findByText('Change nozzle')).toBeVisible()
  expect(fetchAPI).toHaveBeenCalledWith('/maintenance/logs?printer_id=4&limit=5')
  expect(screen.getByText(/Alex/)).toHaveTextContent(new Date('2026-03-02T12:00:00Z').toLocaleDateString())
  expect(screen.getByText('Replaced seal')).toBeVisible()
  expect(screen.getByText('Align bed')).toBeVisible()
  expect(screen.getByRole('link', { name: 'All maintenance history' })).toHaveAttribute('href', '/maintenance?tab=history&printer=4')
})

it('shows an empty history for a viewer given page access', async () => {
  fetchAPI.mockResolvedValue([])
  mount('viewer')
  fireEvent.click(screen.getByText('Maintenance history'))
  expect(await screen.findByText('No maintenance recorded yet.')).toBeVisible()
})

it.each([[true, false], [false, true]])('gates history on maintenance feature %s and page permission %s', (licensed, allowed) => {
  fetchAPI.mockResolvedValue([])
  mount('operator', licensed, allowed)
  expect(screen.queryByText('Maintenance history')).toBeNull()
})
