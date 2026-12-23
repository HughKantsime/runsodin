import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import PrinterDetail from './PrinterDetail'

const { actor, hasFeature, fetchAPI } = vi.hoisted(() => ({
  actor: { id: 3, role: 'admin' }, hasFeature: vi.fn(), fetchAPI: vi.fn(),
}))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature }) }))
vi.mock('../../permissions', async original => ({ ...await original(), getCurrentUser: () => actor }))
vi.mock('../../api/client', async original => ({ ...await original(), fetchAPI }))
afterEach(() => { cleanup(); vi.resetAllMocks(); vi.useRealTimers() })

function mount(role = 'admin', licensed = true) {
  actor.role = role
  hasFeature.mockImplementation(feature => licensed && feature === 'maintenance')
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  client.setQueryData(['auth', 'me'], actor)
  client.setQueryData(['printer', '4'], { id: 4, name: 'West', api_type: 'moonraker', gcode_state: 'IDLE' })
  client.setQueryData(['printer-maintenance', 4], { state: 'ok' })
  client.setQueryData(['dispatch-recovery', 4], { state: 'no_retained_claim', release_available: false })
  client.setQueryData(['config'], { farm_timezone_effective: { zone: 'Asia/Tokyo' } })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/printers/4']}>
    <Routes><Route path="/printers/:id" element={<PrinterDetail />} /></Routes>
  </MemoryRouter></QueryClientProvider>)
}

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
