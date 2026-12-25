import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { I18nProvider } from '../../contexts/I18nContext'
import { loadLocale } from '../../i18n/translate'
import PowerCircuits, { PrinterCircuit } from './PowerCircuits'

const hasFeature = vi.hoisted(() => vi.fn())
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature }) }))
afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.removeItem('odin-locale') })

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
    <I18nProvider localOnly><PowerCircuits canEdit={canEdit} /><PrinterCircuit printerId={1} /><PrinterCircuit printerId={2} /></I18nProvider>
  </QueryClientProvider>)
  return { send, view, client }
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
  send.mockResolvedValueOnce(Response.json({ detail: { field: 'print_watts', printer_id: 2, printer: 'Two', code: 'exceeds', message: 'Server text' } }, { status: 422 }))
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

it.each([
  ['en', 'name', 'duplicate', 'Name', 'That circuit name is already in use.'],
  ['en', 'limit_watts', 'limit_range', 'Limit (W)', 'Enter a limit from 100 to 100000 watts.'],
  ['en', 'print_watts', 'occupied', 'One while printing (W)', 'One is already on circuit West.'],
  ['de', 'name', 'duplicate', 'Name', 'Dieser Stromkreisname ist bereits vergeben.'],
  ['de', 'print_watts', 'exceeds', 'One beim Drucken (W)', 'One allein überschreitet den Grenzwert dieses Stromkreises.'],
])('shows %s %s errors by code %s', async (locale, field, code, label, message) => {
  if (locale === 'de') {
    await loadLocale('de')
    localStorage.setItem('odin-locale', 'de')
  }
  const { send } = mount()
  fireEvent.click(await screen.findByRole('button', { name: /Edit|bearbeiten/ }))
  await screen.findByRole('checkbox', { name: 'One' })
  const detail = { field, code, message: 'Server text', printer: 'One', ...(field === 'print_watts' &&
    { printer_id: 1, circuit: 'West' }) }
  send.mockResolvedValueOnce(Response.json({ detail }, { status: 422 }))
  fireEvent.click(screen.getByText(/^(Save|Speichern)$/))
  await waitFor(() => expect(screen.getByLabelText(label)).toHaveAccessibleDescription(message))
})

it.each([
  [422, 'printers', 'printer_missing', 'Check the printer list and try again.'],
  [422, 'print_watts', 'draw_range', 'Enter a draw from 10 to 10000 watts.'],
  [422, 'name', 'unrecognized', 'Server text'],
  [503, 'name', 'duplicate', 'Server text'],
] as const)('shows unclaimed %s %s errors in the dialog alert', async (status, field, code, message) => {
  const { send } = mount()
  fireEvent.click(await screen.findByRole('button', { name: /Edit/ }))
  await screen.findByRole('checkbox', { name: 'One' })
  const detail = { code, field, message: 'Server text', ...(field === 'print_watts' && { printer_id: 99 }) }
  send.mockResolvedValueOnce(Response.json({ detail }, { status }))
  fireEvent.click(screen.getByText('Save'))
  expect(await within(screen.getByRole('dialog')).findByRole('alert')).toHaveTextContent(message)
})

it('keeps a checked printer editable after another circuit takes it', async () => {
  const { client } = mount()
  fireEvent.click(await screen.findByRole('button', { name: /Edit/ }))
  await screen.findByRole('checkbox', { name: 'One' })
  client.setQueryData(['power-circuits'], [{ ...east, printers: [] }, { ...east, id: 9, name: 'West' }])
  const check = await screen.findByRole('checkbox', { name: /One.*West/ })
  expect(check).toBeEnabled()
  fireEvent.click(check)
  expect(check).toBeDisabled()
  expect(check).not.toBeChecked()
})

it('warns and omits a printer that disappeared while editing', async () => {
  const { client, send } = mount()
  fireEvent.click(await screen.findByRole('button', { name: /Edit/ }))
  await screen.findByRole('checkbox', { name: 'One' })
  client.setQueryData(['printers', 'power-circuits'], [])
  expect(await screen.findByText(/no longer listed/)).toBeVisible()
  fireEvent.click(screen.getByText('Save'))
  await waitFor(() => expect(send).toHaveBeenCalledWith('/api/power-circuits/8', expect.objectContaining({
    method: 'PUT', body: JSON.stringify({ name: 'East', limit_watts: 700, printers: [] }) })))
})

it('waits for the updated circuit before allowing another edit', async () => {
  const { send } = mount()
  fireEvent.click(await screen.findByRole('button', { name: /Edit/ }))
  await screen.findByRole('checkbox', { name: 'One' })
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'West' } })
  let finish!: (response: Response) => void
  const reload = new Promise<Response>(resolve => { finish = resolve })
  send.mockResolvedValueOnce(Response.json({})).mockReturnValueOnce(reload)
  fireEvent.click(screen.getByText('Save'))
  await waitFor(() => expect(send).toHaveBeenCalledTimes(4))
  expect(screen.getByRole('dialog')).toBeVisible()
  finish(Response.json([{ ...east, name: 'West' }]))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  fireEvent.click(screen.getByRole('button', { name: /Edit/ }))
  expect(screen.getByLabelText('Name')).toHaveValue('West')
})

it('offers retry on a printer load error and shows a save error after recovery', async () => {
  const { send } = mount()
  const edit = await screen.findByRole('button', { name: /Edit/ })
  send.mockResolvedValueOnce(Response.json({ detail: 'Load failed' }, { status: 503 }))
  fireEvent.click(edit)
  fireEvent.click(await screen.findByRole('button', { name: /Retry|Try again/ }))
  expect(await screen.findByRole('checkbox', { name: 'One' })).toBeChecked()
  send.mockResolvedValueOnce(Response.json({ detail: { field: 'printers', code: 'list_changed', message: 'Server text' } }, { status: 422 }))
  fireEvent.click(screen.getByText('Save'))
  expect(await screen.findByRole('alert')).toHaveTextContent('Check the printer list and try again.')
})
