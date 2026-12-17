import { MemoryRouter, Route, Routes } from 'react-router-dom'
import source from './ManualRun.tsx?raw'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fetchAPI } from '../../api/client'
import { canDo } from '../../permissions'
import type { Job } from '../../types'
import ManualRun from './ManualRun'
import JobRow from './JobRow'
import OrderJobs from '../orders/OrderJobs'
import Modal from '../ui/Modal'

vi.mock('../../api/client', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/client')>(), fetchAPI: vi.fn(),
}))
vi.mock('../../permissions', () => ({ canDo: vi.fn(() => true), getCurrentUser: () => null }))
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
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter>{element}</MemoryRouter></QueryClientProvider>)
  return client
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


it.each(['reopen', 'focus', 'change back'] as const)('requires a fresh preview on %s before submitting', async trigger => {
  const original = mockFetch.getMockImplementation()!
  let finish: (value: Partial<Job>) => void
  show(<ManualRun job={{ ...job, printer_id: 9 }} />)
  const open = () => fireEvent.click(screen.getByRole('button', { name: 'Start by hand' }))
  open()
  expect(await screen.findByText(/ODIN sees clip.gcode/)).toBeVisible()
  mockFetch.mockImplementation((path, options) => path.includes('manual_printer_id')
    ? new Promise(resolve => { finish = resolve }) : original(path, options))
  if (trigger === 'reopen') {
    fireEvent.click(screen.getByText('Cancel'))
    open()
  } else if (trigger === 'change back') {
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '' } })
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '9' } })
  } else {
    fireEvent.focus(window)
  }
  await waitFor(() => expect(finish).toBeTypeOf('function'))
  const submit = within(screen.getByRole('dialog')).getByRole('button', { name: 'Start by hand' })
  expect(submit).toBeDisabled()
  expect(screen.queryByText(/ODIN sees clip.gcode/)).toBeNull()
  fireEvent.submit(submit.closest('form')!)
  expect(posts()).toHaveLength(0)
  finish!({ manual_print_id: 52, manual_print_name: 'replacement.gcode' })
  expect(await screen.findByText(/ODIN sees replacement.gcode/)).toBeVisible()
  fireEvent.click(submit)
  await waitFor(() => expect(posts()).toEqual([['/jobs/7/start', { method: 'POST', body: '{"printer_id":9,"print_id":52}' }]]))
})

it('refreshes after a stale-print conflict and keeps the refusal visible', async () => {
  const original = mockFetch.getMockImplementation()!
  const message = 'That print has just finished. Check the Jobs list before starting by hand.'
  let refused = false
  mockFetch.mockImplementation(async (path, options) => {
    if (options?.method === 'POST') {
      refused = true
      throw Object.assign(new Error(message), { status: 409 })
    }
    if (refused && path.includes('manual_printer_id')) return { manual_print_id: 52, manual_print_name: 'new.gcode' }
    return original(path, options)
  })
  show(<ManualRun job={{ ...job, printer_id: 9 }} />)
  fireEvent.click(screen.getByText('Start by hand'))
  await screen.findByText(/ODIN sees clip.gcode/)
  fireEvent.click(within(screen.getByRole('dialog')).getByText('Start by hand'))
  expect(await screen.findByText(/ODIN sees new.gcode/)).toBeVisible()
  expect(screen.getByRole('alert')).toHaveTextContent(message)
})

it('allows starting on an offline printer after an empty preview', async () => {
  const original = mockFetch.getMockImplementation()!
  mockFetch.mockImplementation(async (path, options) => path.includes('manual_printer_id')
    ? { manual_print_id: null, manual_print_name: null } : original(path, options))
  show(<ManualRun job={{ ...job, printer_id: 9 }} />)
  fireEvent.click(screen.getByText('Start by hand'))
  const submit = within(screen.getByRole('dialog')).getByText('Start by hand')
  await waitFor(() => expect(submit).toBeEnabled())
  expect(screen.queryByText(/ODIN sees/)).toBeNull()
  fireEvent.click(submit)
  await waitFor(() => expect(posts()).toEqual([['/jobs/7/start', { method: 'POST', body: '{"printer_id":9}' }]]))
})

it.each(['row', 'order'])('keeps portal events inside the dialog in the %s host', async host => {
  const parent = vi.fn()
  const events = { onChange: parent, onSubmit: parent, onClick: parent }
  show(host === 'row' ? <table><tbody><JobRow job={job} onAction={parent} isSelected={false}
    onToggleSelect={parent} dragProps={events} /></tbody></table>
    : <Modal isOpen title="Order 5" onClose={parent}><div {...events}><OrderJobs orderId={5} onUpdated={vi.fn()} /></div></Modal>)
  const open = () => fireEvent.click(screen.getByRole('button', { name: 'Start by hand' }))
  await screen.findByRole('button', { name: 'Start by hand' })
  open()
  const dialog = screen.getByRole('dialog', { name: /Start by hand/ })
  fireEvent.click(dialog)
  expect(parent).not.toHaveBeenCalled()
  open()
  const inner = within(screen.getByRole('dialog', { name: /Start by hand/ }))
  await inner.findByRole('option', { name: 'Workshop' })
  fireEvent.change(inner.getByRole('combobox'), { target: { value: '9' } })
  await inner.findByText(/ODIN sees clip.gcode/)
  fireEvent.click(inner.getByText('Start by hand'))
  await waitFor(() => expect(posts()).toHaveLength(1))
  expect(parent).not.toHaveBeenCalled()
})

it.each(['pending', 'printing'] as const)('refreshes all affected views after a %s job changes', async status => {
  const client = show(<ManualRun job={{ ...job, status, printer_id: 9 }} />)
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  fireEvent.click(screen.getByRole('button'))
  const submit = within(screen.getByRole('dialog')).getByRole('button', { name: status === 'pending' ? 'Start by hand' : 'Mark complete' })
  await waitFor(() => expect(submit).toBeEnabled())
  fireEvent.click(submit)
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  for (const key of ['orders', 'jobs', 'printers', 'timeline']) expect(invalidate).toHaveBeenCalledWith({ queryKey: [key] })
})


it('refreshes the selected print every ten seconds while the dialog is open', async () => {
  vi.useFakeTimers()
  const original = mockFetch.getMockImplementation()!
  let previews = 0
  mockFetch.mockImplementation(async (path, options) => path.includes('manual_printer_id')
    ? { manual_print_id: ++previews, manual_print_name: `part-${previews}` } : original(path, options))
  try {
    show(<ManualRun job={{ ...job, printer_id: 9 }} />)
    fireEvent.click(screen.getByText('Start by hand'))
    await act(() => vi.advanceTimersByTimeAsync(10))
    await act(() => vi.advanceTimersByTimeAsync(10))
    expect(screen.getByText(/ODIN sees part-1/)).toBeVisible()
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(screen.getByText(/ODIN sees part-2/)).toBeVisible()
    fireEvent.click(screen.getByText('Cancel'))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(previews).toBe(2)
  } finally {
    vi.useRealTimers()
  }
})

it.each(['pending', 'scheduled'] as const)('releases a held %s job without starting or sending it', async status => {
  show(<table><tbody><JobRow job={{ ...job, status, hold: true, printer_id: 9, waiting_reason: { code: 'on_hold' } }}
    onAction={vi.fn()} isSelected={false} onToggleSelect={vi.fn()} /></tbody></table>)
  expect(screen.getByText('On hold until it is released')).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Start by hand' })).toBeNull()
  expect(document.querySelector('.job-dispatch')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Release hold' }))
  await waitFor(() => expect(mockFetch).toHaveBeenCalledWith('/jobs/7', { method: 'PATCH', body: '{"hold":false}' }))
  expect(posts()).toHaveLength(0)
})

it('shows a held job to someone who may start but may not edit', () => {
  vi.mocked(canDo).mockImplementation(action => action === 'jobs.start')
  show(<ManualRun job={{ ...job, hold: true }} />)
  expect(screen.getByText('On hold until it is released')).toBeVisible()
  expect(screen.queryByRole('button')).toBeNull()
})
