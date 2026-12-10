import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import Dashboard from './Dashboard'
import { fetchAPI } from '../../api'
import { PrintControlsProvider } from '../../components/printers/PrintControls'
vi.mock('../../api', async original => ({ ...await original<typeof import('../../api')>(), fetchAPI: vi.fn() }))
const permissions = vi.hoisted(() => ({ role: 'operator', edit: true }))
vi.mock('../../permissions', async original => ({ ...await original<typeof import('../../permissions')>(), getCurrentUser: () => ({ role: permissions.role }), canDo: (action: string) => action === 'jobs.cancel' || (action === 'printers.edit' && permissions.edit) }))
afterEach(cleanup)
it('associates only running jobs with the matching printer in the actual dashboard page', () => {
 const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
 const base = { last_seen: new Date().toISOString(), gcode_state: 'RUNNING', filament_slots: [] }
 client.setQueryData(['stats'], { jobs: {} })
 client.setQueryData(['printers', 'active', null, null], [{ ...base, id: 199, name: 'Printer Alpha' }, { ...base, id: 200, name: 'Printer Beta' }])
 client.setQueryData(['jobs', 'active'], [{ id: 4, status: 'printing', printer_id: 199, item_name: 'Printing job' }])
 client.setQueryData(['print-jobs'], [
  { id: 1, printer_id: 199, status: 'completed', job_name: 'Old completed', progress_percent: 100, started_at: '2026-10-11T10:00:00Z' },
  { id: 2, printer_id: 200, status: 'running', job_name: 'Beta current', progress_percent: 72, remaining_minutes: 125 },
  { id: 3, printer_id: 199, status: 'running', job_name: 'Alpha current', progress_percent: 0, remaining_minutes: 0 },
 ])
 render(<QueryClientProvider client={client}><MemoryRouter><Dashboard /></MemoryRouter></QueryClientProvider>)
 expect(screen.getByText('No scheduled jobs')).toBeVisible()
 const alpha = screen.getByRole('heading', { name: 'Printer Alpha' }).parentElement!.parentElement!
 const beta = screen.getByRole('heading', { name: 'Printer Beta' }).parentElement!.parentElement!
 expect(within(alpha).getByText('Alpha current')).toBeInTheDocument()
 expect(within(alpha).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '0')
 expect(within(alpha).getByText('0m left')).toBeInTheDocument()
 expect(within(alpha).queryByText('Beta current')).not.toBeInTheDocument()
 expect(within(alpha).queryByText('Old completed')).not.toBeInTheDocument()
 expect(within(beta).getByText('Beta current')).toBeInTheDocument()
 expect(within(beta).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '72')
 expect(within(beta).getByText('2h 5m left')).toBeInTheDocument()
})

it.each([
 ['operator', true], ['viewer', true], ['admin', false],
] as const)('keeps printing jobs off the scheduled list and controls on the printer card (%s, edit=%s)', async (role, edit) => {
 permissions.role = role
 permissions.edit = edit
 const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
 const printer = { id: 199, name: 'Printer Alpha', gcode_state: 'RUNNING', last_seen: new Date().toISOString(), filament_slots: [] }
 vi.mocked(fetchAPI).mockResolvedValue([printer])
 client.setQueryData(['stats'], { jobs: {} })
 client.setQueryData(['printers', 'active', null, null], [printer])
 client.setQueryData(['jobs', 'active'], [
  { id: 1, status: 'printing', printer_id: 199, item_name: 'Assigned print' },
  { id: 2, status: 'printing', printer_id: null, item_name: 'Unassigned print' },
  { id: 3, status: 'pending', item_name: 'Pending job' },
  { id: 4, status: 'scheduled', item_name: 'Scheduled job' },
 ])
 render(<QueryClientProvider client={client}><MemoryRouter><PrintControlsProvider><Dashboard /></PrintControlsProvider></MemoryRouter></QueryClientProvider>)
 const list = within(screen.getByRole('heading', { name: 'Scheduled Jobs' }).parentElement!.parentElement!)
 expect(list.queryByText('Assigned print')).toBeNull()
 expect(list.queryByText('Unassigned print')).toBeNull()
 expect(list.getByRole('heading', { name: 'Pending job' })).toBeVisible()
 expect(list.getByRole('heading', { name: 'Scheduled job' })).toBeVisible()
 expect(list.getAllByRole('button', { name: 'Cancel job' })).toHaveLength(2)
 const card = within(screen.getByRole('heading', { name: 'Printer Alpha' }).closest<HTMLElement>('.dashboard-printer-card')!)
 if (role === 'operator' && edit) {
  expect(await card.findByRole('button', { name: 'Pause' })).toBeEnabled()
  fireEvent.click(card.getByRole('button', { name: 'Stop' }))
  expect(card.getByRole('button', { name: 'Confirm Stop' })).toBeVisible()
 } else {
  expect(await card.findByText(role === 'viewer' ? /need the operator role/ : /not allowed to control prints/)).toBeVisible()
  expect(card.queryByRole('button', { name: 'Stop' })).toBeNull()
 }
 expect(card.queryByRole('link', { name: /stop print/i })).toBeNull()
})

it.each([12, 13])('shows up to twelve rows when %i jobs are scheduled or pending', count => {
 const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
 const queued = Array.from({ length: count }, (_, i) => ({
  id: i + 1, status: i % 2 ? 'pending' : 'scheduled', item_name: `Job ${i + 1}`,
 }))
 client.setQueryData(['stats'], { jobs: {} })
 client.setQueryData(['jobs', 'active'], [{ id: 0, status: 'printing', item_name: 'In progress' }, ...queued])
 render(<QueryClientProvider client={client}><MemoryRouter><Dashboard /></MemoryRouter></QueryClientProvider>)
 const list = within(screen.getByRole('heading', { name: 'Scheduled Jobs' }).parentElement!.parentElement!)
 expect(list.getAllByRole('heading', { level: 4 }).map(row => row.textContent)).toEqual(queued.slice(0, 12).map(job => job.item_name))
 if (count > 12) expect(list.getByRole('link', { name: /View all/ })).toHaveAttribute('href', '/jobs')
 else expect(list.queryByRole('link', { name: /View all/ })).toBeNull()
})
