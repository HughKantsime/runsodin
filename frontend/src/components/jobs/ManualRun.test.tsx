import { MemoryRouter, Route, Routes } from 'react-router-dom'
import source from './ManualRun.tsx?raw'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fetchAPI } from '../../api/client'
import { canDo } from '../../permissions'
import type { Job } from '../../types'
import ManualRun from './ManualRun'
import OrderJobs from '../orders/OrderJobs'
import Modal from '../ui/Modal'

vi.mock('../../api/client', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/client')>(), fetchAPI: vi.fn(),
}))
vi.mock('../../permissions', () => ({ canDo: vi.fn(() => true) }))
const job = { id: 7, item_name: 'Clip', status: 'pending', printer_id: null } as Job
const mockFetch = vi.mocked(fetchAPI)
const posts = () => mockFetch.mock.calls.filter(([, options]) => options?.method === 'POST')
beforeEach(() => {
  vi.mocked(canDo).mockReturnValue(true)
  mockFetch.mockImplementation(async path => {
    if (path.startsWith('/printers?')) return [{ id: 9, name: 'Workshop', is_active: true }]
    if (path.includes('manual_printer_id')) return { manual_print_id: 51, manual_print_name: 'clip.gcode' }
    if (path.includes('order_id=5')) return [job]
    return job
  })
})
afterEach(() => { cleanup(); vi.clearAllMocks() })
function show(element: React.ReactElement) {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>{element}</MemoryRouter></QueryClientProvider>)
}

it.each(['pending', 'scheduled'] as const)('requires a printer, previews the print and posts once on %s', async status => {
  show(<ManualRun job={{ ...job, status }} />)
  fireEvent.click(screen.getByRole('button', { name: 'Start by hand' }))
  const dialog = within(screen.getByRole('dialog'))
  const submit = dialog.getByRole('button', { name: 'Start by hand' })
  expect(submit).toBeDisabled()
  await dialog.findByRole('option', { name: 'Workshop' })
  fireEvent.change(dialog.getByLabelText('Printer'), { target: { value: '9' } })
  expect(await dialog.findByText(/ODIN sees clip.gcode printing on this printer and will count it as this job/)).toBeVisible()
  fireEvent.click(submit)
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(posts()).toEqual([['/jobs/7/start', { method: 'POST', body: '{"printer_id":9,"print_id":51}' }]])
})

it('preselects the assigned printer and keeps the server refusal visible', async () => {
  const original = mockFetch.getMockImplementation()!
  mockFetch.mockImplementation((path, opts) => opts?.method === 'POST' ?
    Promise.reject(new Error('Workshop already has a job printing: Cover')) : original(path, opts))
  show(<ManualRun job={{ ...job, printer_id: 9 }} />)
  fireEvent.click(screen.getByText('Start by hand'))
  const dialog = within(screen.getByRole('dialog'))
  await waitFor(() => expect(dialog.getByRole('combobox')).toHaveValue('9'))
  await waitFor(() => expect(dialog.getByRole('button', { name: 'Start by hand' })).toBeEnabled())
  fireEvent.click(dialog.getByRole('button', { name: 'Start by hand' }))
  expect(await dialog.findByRole('alert')).toHaveTextContent('Workshop already has a job printing: Cover')
})

it('completes a printing job from the named printer', async () => {
  show(<ManualRun job={{ ...job, status: 'printing', printer_id: 9 }} printerName="Workshop" />)
  fireEvent.click(screen.getByText('Mark complete'))
  const dialog = within(screen.getByRole('dialog'))
  expect(dialog.getByText('Filament is deducted from the spools loaded on Workshop and the order is updated.')).toBeVisible()
  fireEvent.click(dialog.getByRole('button', { name: 'Mark complete' }))
  await waitFor(() => expect(posts()).toEqual([['/jobs/7/complete', { method: 'POST' }]]))
})

it.each(['submitted', 'paused', 'completed', 'failed', 'cancelled', 'rejected'] as const)('has no action on %s', status => {
  show(<ManualRun job={{ ...job, status }} />)
  expect(screen.queryByRole('button')).toBeNull()
})
it.each(['pending', 'printing'] as const)('requires permission for %s', status => {
  vi.mocked(canDo).mockReturnValue(false)
  show(<ManualRun job={{ ...job, status }} />)
  expect(screen.queryByRole('button')).toBeNull()
})
it('hosts the action on the order’s linked job', async () => {
  const closeOrder = vi.fn()
  show(<Modal isOpen title="Order 5" onClose={closeOrder}><OrderJobs orderId={5} onUpdated={vi.fn()} /></Modal>)
  expect(await screen.findByRole('button', { name: 'Start by hand' })).toBeVisible()
  expect(screen.getByRole('link', { name: 'Clip' })).toHaveAttribute('href', '/jobs?job=7')
  fireEvent.click(screen.getByRole('button', { name: 'Start by hand' }))
  expect(screen.getAllByRole('dialog')).toHaveLength(2)
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(screen.getAllByRole('dialog')).toHaveLength(1)
  expect(closeOrder).not.toHaveBeenCalled()
})
it('has no breakpoint gate', () => {
  expect(source).not.toMatch(/\bhidden\b|sm:|md:|useMediaQuery/)
})

it('navigates from an order to its linked job inside the router', async () => {
  show(<Routes><Route path="/" element={<OrderJobs orderId={5} onUpdated={vi.fn()} />} />
    <Route path="/jobs" element={<h1>Jobs queue</h1>} /></Routes>)
  fireEvent.click(await screen.findByRole('link', { name: 'Clip' }))
  expect(await screen.findByRole('heading', { name: 'Jobs queue' })).toBeVisible()
})
