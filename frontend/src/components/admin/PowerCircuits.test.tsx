import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import PowerCircuits, { PrinterCircuit } from './PowerCircuits'

const hasFeature = vi.hoisted(() => vi.fn())
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature }) }))
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const east = { id: 8, name: 'East', limit_watts: 700, load_now_watts: 400,
  printers: [{ printer_id: 1, name: 'One', print_watts: 400, printing_now: true }] }

function mount(licensed = true, canEdit = true) {
  hasFeature.mockImplementation(key => licensed && key === 'power_circuits')
  const send = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method && init.method !== 'GET') return Response.json({})
    return Response.json(url.startsWith('/api/printers') ? [{ id: 1, name: 'One' }, { id: 2, name: 'Two' }] : [east])
  })
  vi.stubGlobal('fetch', send)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = render(<QueryClientProvider client={client}>
    <PowerCircuits canEdit={canEdit} /><PrinterCircuit printerId={1} /><PrinterCircuit printerId={2} />
  </QueryClientProvider>)
  return { send, view }
}

it('does not read or show circuits without the feature', () => {
  const { send, view } = mount(false)
  expect(view.container).toBeEmptyDOMElement()
  expect(send).not.toHaveBeenCalled()
})

it('shows total load and only the assigned printer detail without edit controls', async () => {
  mount(true, false)
  expect(await screen.findByText('400 of 700 W in use now')).toBeVisible()
  expect(screen.getByText('Circuit: East (400 W while printing)')).toBeVisible()
  expect(screen.getByText(/does not measure the circuit/)).toBeVisible()
  expect(screen.queryByRole('button')).toBeNull()
})

it('adds a circuit, disables occupied printers and retains field errors', async () => {
  const { send } = mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Add circuit' }))
  expect(await screen.findByRole('checkbox', { name: /One.*East/ })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'West' } })
  fireEvent.change(screen.getByLabelText('Limit (W)'), { target: { value: '800' } })
  fireEvent.click(screen.getByRole('checkbox', { name: 'Two' }))
  const watts = screen.getByLabelText('Two while printing (W)')
  fireEvent.change(watts, { target: { value: '900' } })
  const message = 'Two alone draws more than this circuit allows.'
  send.mockResolvedValueOnce(Response.json({ detail: { field: 'print_watts', printer_id: 2, printer: 'Two', message } }, { status: 422 }))
  fireEvent.click(screen.getByText('Save'))
  await waitFor(() => expect(watts).toHaveAccessibleDescription(message))
  fireEvent.change(watts, { target: { value: '500' } })
  fireEvent.click(screen.getByText('Save'))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(send).toHaveBeenCalledWith('/api/power-circuits', expect.objectContaining({ method: 'POST',
    body: JSON.stringify({ name: 'West', limit_watts: 800, printers: [{ printer_id: 2, print_watts: 500 }] }) }))
})

it('replaces membership and asks before deleting', async () => {
  const { send } = mount()
  fireEvent.click(await screen.findByRole('button', { name: /Edit/ }))
  fireEvent.click(await screen.findByRole('checkbox', { name: 'One' }))
  fireEvent.click(screen.getByText('Save'))
  await waitFor(() => expect(send).toHaveBeenCalledWith('/api/power-circuits/8', expect.objectContaining({
    method: 'PUT', body: JSON.stringify({ name: 'East', limit_watts: 700, printers: [] }) })))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  fireEvent.click(screen.getByRole('button', { name: /Delete/ }))
  fireEvent.click(within(screen.getByRole('alertdialog')).getByText('Delete'))
  await waitFor(() => expect(send).toHaveBeenCalledWith('/api/power-circuits/8', expect.objectContaining({ method: 'DELETE' })))
})
