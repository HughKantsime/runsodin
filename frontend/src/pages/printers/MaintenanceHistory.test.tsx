import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Link, MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import Maintenance from './Maintenance'

const { actor, hasFeature, fetchAPI, downloadBlob } = vi.hoisted(() => ({
  actor: { role: 'operator' }, hasFeature: vi.fn(), fetchAPI: vi.fn(), downloadBlob: vi.fn(),
}))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature }) }))
vi.mock('../../permissions', async original => ({ ...await original(), getCurrentUser: () => actor }))
vi.mock('../../api/client', async original => ({ ...await original(), fetchAPI, downloadBlob }))
afterEach(() => { cleanup(); vi.resetAllMocks() })

function mount(address: string, count: number, role = 'operator', licensed = true) {
  actor.role = role
  hasFeature.mockImplementation(feature => licensed && feature === 'csv_export')
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const entries = Array.from({ length: count }, (_, id) => ({
    id, printer_id: 4, task_name: 'Clean rails', performed_at: '2026-03-02T12:00:00', print_hours_at_service: 50,
  }))
  fetchAPI.mockImplementation(async url => {
    if (url === '/maintenance/status') return [{ printer_id: 4, printer_name: 'West', tasks: [], overall_status: 'ok' }]
    if (url === '/maintenance/tasks') return []
    if (url.startsWith('/maintenance/logs')) return entries
    throw new Error(url)
  })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[address]}>
    <Link to="/maintenance">Plain address</Link>
    <Link to="/maintenance?tab=history&printer=4">Printer address</Link>
    <Maintenance />
  </MemoryRouter></QueryClientProvider>)
}

it('opens History for the linked printer and exports the selected printer and dates', async () => {
  mount('/maintenance?tab=history&printer=4', 200)
  await screen.findByRole('option', { name: 'West' })
  expect(screen.getByRole('combobox')).toHaveValue('4')
  expect(fetchAPI).toHaveBeenCalledWith('/maintenance/logs?printer_id=4&limit=200')
  expect(await screen.findByText(/Showing the newest 200 entries\./)).toHaveTextContent('Export the log for the full history.')
  fireEvent.change(screen.getByLabelText('Start Date'), { target: { value: '2026-03-01' } })
  fireEvent.change(screen.getByLabelText('End Date'), { target: { value: '2026-03-02' } })
  fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(downloadBlob).toHaveBeenCalledWith(
    '/export/maintenance-logs?printer_id=4&date_from=2026-03-01&date_to=2026-03-02', 'maintenance_log_export.csv'))
})

it('keeps the default fleet tab and omits unset filters from an admin download', async () => {
  mount('/maintenance', 1, 'admin')
  expect(await screen.findByText('West')).toBeVisible()
  expect(screen.queryByRole('combobox')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'History' }))
  expect(await screen.findByText('Clean rails')).toBeVisible()
  expect(fetchAPI).toHaveBeenCalledWith('/maintenance/logs?limit=200')
  expect(screen.queryByText(/Showing the newest/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(downloadBlob).toHaveBeenCalledWith('/export/maintenance-logs', 'maintenance_log_export.csv'))
})

it.each([['viewer', true], ['operator', false]] as const)(
  'keeps the limit notice without offering export for %s with CSV feature %s', async (role, licensed) => {
    mount('/maintenance?tab=history', 200, role, licensed)
    expect(await screen.findByText('Showing the newest 200 entries.')).toBeVisible()
    expect(screen.queryByText(/Export the log/)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Export CSV' })).toBeNull()
  })

it('follows the address when it changes while the page stays open', async () => {
  mount('/maintenance?tab=history&printer=4', 1)
  await screen.findByRole('option', { name: 'West' })
  expect(screen.getByRole('combobox')).toHaveValue('4')
  fireEvent.click(screen.getByRole('link', { name: 'Plain address' }))
  await waitFor(() => expect(screen.queryByRole('combobox')).toBeNull())
  fireEvent.click(screen.getByRole('link', { name: 'Printer address' }))
  await waitFor(() => expect(screen.getByRole('combobox')).toHaveValue('4'))
})
