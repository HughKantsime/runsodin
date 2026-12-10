import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import Dashboard from './Dashboard'
const permissions = vi.hoisted(() => ({ role: 'operator', edit: true }))
vi.mock('../../permissions', async original => ({ ...await original<typeof import('../../permissions')>(), getCurrentUser: () => ({ role: permissions.role }), canDo: (action: string) => action === 'jobs.cancel' || (action === 'printers.edit' && permissions.edit) }))
afterEach(cleanup)
it('associates only running jobs with the matching printer in the actual dashboard page', () => {
 const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
 const base = { last_seen: new Date().toISOString(), gcode_state: 'RUNNING', filament_slots: [] }
 client.setQueryData(['stats'], { jobs: {} })
 client.setQueryData(['printers', 'active', null, null], [{ ...base, id: 199, name: 'Printer Alpha' }, { ...base, id: 200, name: 'Printer Beta' }])
 client.setQueryData(['jobs', 'active'], [])
 client.setQueryData(['print-jobs'], [
  { id: 1, printer_id: 199, status: 'completed', job_name: 'Old completed', progress_percent: 100, started_at: '2026-10-11T10:00:00Z' },
  { id: 2, printer_id: 200, status: 'running', job_name: 'Beta current', progress_percent: 72, remaining_minutes: 125 },
  { id: 3, printer_id: 199, status: 'running', job_name: 'Alpha current', progress_percent: 0, remaining_minutes: 0 },
 ])
 render(<QueryClientProvider client={client}><MemoryRouter><Dashboard /></MemoryRouter></QueryClientProvider>)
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
] as const)('shows the queue Stop link only with control permission (%s, edit=%s)', (role, edit) => {
 permissions.role = role
 permissions.edit = edit
 const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
 client.setQueryData(['stats'], { jobs: {} })
 client.setQueryData(['printers', 'active', null, null], [
  { id: 199, name: 'Printer Alpha', gcode_state: 'RUNNING', last_seen: new Date().toISOString(), filament_slots: [] },
  { id: 200, name: 'Printer Beta', gcode_state: 'IDLE', filament_slots: [] },
 ])
 client.setQueryData(['jobs', 'active'], [
  { id: 1, status: 'printing', printer_id: 199, item_name: 'Assigned print' },
  { id: 2, status: 'printing', printer_id: null, item_name: 'Unassigned print' },
  { id: 3, status: 'pending', printer_id: 200, item_name: 'Queued job' },
 ])
 const clicked = vi.fn()
 function Path() { return <output>{useLocation().pathname}</output> }
 render(<QueryClientProvider client={client}><MemoryRouter><Path /><div onClick={clicked}><Dashboard /></div></MemoryRouter></QueryClientProvider>)
 const alpha = within(screen.getByRole('heading', { name: 'Printer Alpha' }).closest<HTMLElement>('.dashboard-printer-card')!)
 expect(alpha.queryByRole('link', { name: /Stop print/ })).toBeNull()
 const queueItem = (name: string) => within(screen.getByRole('heading', { name }).closest<HTMLElement>('.border-l-4')!)
 const printing = queueItem('Assigned print')
 expect(printing.queryByRole('button', { name: 'Cancel job' })).toBeNull()
 expect(queueItem('Unassigned print').queryByRole('link', { name: /Stop print/ })).toBeNull()
 expect(queueItem('Queued job').getByRole('button', { name: 'Cancel job' })).toBeVisible()
 if (role === 'operator' && edit) {
  const link = printing.getByRole('link', { name: 'Stop print on printer 199' })
  expect(link).toHaveAttribute('href', '/printers/199')
  fireEvent.click(link)
  expect(screen.getByText('/printers/199')).toBeVisible()
  expect(clicked).not.toHaveBeenCalled()
 } else {
  expect(printing.queryByRole('link', { name: /Stop print/ })).toBeNull()
 }
})
