import { fireEvent, render, cleanup, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import AmsDryingControls from './AmsDryingControls'
import { fetchAPI } from '../../api/client'
import type { Printer, DryingControl } from '../../types/printer'

const access = vi.hoisted(() => ({ edit: true }))
vi.mock('../../permissions', () => ({ canDo: (action: string) => action === 'printers.edit' && access.edit }))
vi.mock('../../api/client', () => ({ fetchAPI: vi.fn() }))
const api = vi.mocked(fetchAPI)
const ready = { reason: null, temp_c: 65, filament: 'PETG', hours: 12, max_hours: 18 }
const printer = { id: 9, api_type: 'bambu' } as Printer

afterEach(() => { cleanup(); vi.resetAllMocks(); access.edit = true })

function mount(control?: DryingControl, changes = {}, answer = async () => ({ message: 'The printer agreed.' })) {
  const data = { units: [{ unit: 0, drying_control: control }] }
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  client.setQueryData(['ams-current', 9], data)
  api.mockImplementation(async (_, init) => init?.method === 'POST' ? answer() : data)
  render(<QueryClientProvider client={client}><AmsDryingControls printer={{ ...printer, ...changes }} /></QueryClientProvider>)
}

it.each([{ model: 'H3C' }, { machine_type: 'P3C' }, { unidentified_rack: true }, { api_type: 'moonraker' }])(
  'hides rack and non-Bambu controls for %o', changes => {
    mount(ready, changes)
    expect(screen.queryByRole('button')).toBeNull()
  })

it('hides start when the setting is off', () => {
  mount()
  expect(screen.queryByRole('button')).toBeNull()
})

it('hides stop without edit permission', () => {
  access.edit = false
  mount({ stop: true })
  expect(screen.queryByRole('button')).toBeNull()
})

it('shows the reason even when the button cannot be focused', () => {
  const reason = 'Connect the AMS to its own power adapter.'
  mount({ reason })
  const button = screen.getByRole('button', { name: 'Dry filament' })
  expect(button).toBeDisabled()
  expect(button).toHaveAccessibleDescription(reason)
  expect(screen.getByText(reason)).toBeVisible()
})

it('uses the server limits and hours, names the filament, and cancels without sending', () => {
  mount(ready)
  fireEvent.click(screen.getByText('Dry filament'))
  expect(screen.getByText('Experimental')).toBeVisible()
  expect(screen.getByText('PETG sets the limit of 65 °C.')).toBeVisible()
  const temp = screen.getByLabelText(/Temperature/)
  expect(temp).toHaveFocus()
  expect(temp).toHaveValue(65)
  expect(temp).toHaveAttribute('min', '45')
  expect(temp).toHaveAttribute('max', '65')
  const hours = screen.getByLabelText(/Hours/)
  expect(hours).toHaveValue(12)
  expect(hours).toHaveAttribute('min', '1')
  expect(hours).toHaveAttribute('max', '18')
  fireEvent.change(hours, { target: { value: '18.5' } })
  expect(hours).toBeInvalid()
  fireEvent.click(screen.getByText('Cancel'))
  expect(screen.queryByRole('spinbutton')).toBeNull()
  expect(api).not.toHaveBeenCalled()
})

it('submits whole numbers once using the visible AMS number and announces acceptance', async () => {
  mount(ready)
  fireEvent.click(screen.getByText('Dry filament'))
  fireEvent.change(screen.getByLabelText(/Temperature/), { target: { value: '54' } })
  fireEvent.click(screen.getByText('Dry'))
  expect(await screen.findByText('The printer agreed.')).toHaveAttribute('role', 'status')
  expect(api).toHaveBeenCalledWith('/printers/9/ams/1/drying/start', {
    method: 'POST', body: JSON.stringify({ temp_c: 54, hours: 12 }), quiet: true,
  })
  expect(screen.queryByText('Stop drying')).toBeNull()
})

it('stops with one press, without a body or confirmation', async () => {
  mount({ stop: true }, { gcode_state: 'RUNNING' })
  fireEvent.click(screen.getByText('Stop drying'))
  await waitFor(() => expect(api).toHaveBeenCalledWith('/printers/9/ams/1/drying/stop', { method: 'POST', quiet: true }))
  expect(await screen.findByText('The printer agreed.')).toBeVisible()
})

it.each([
  ['start', 'The AMS is updating.'],
  ['start', 'The printer did not answer. It may still have started. Check the AMS.'],
  ['stop', 'The printer did not answer. It may still be heating. Check the AMS.'],
])('announces the %s refusal or missing answer and never retries', async (action, message) => {
  mount(action === 'start' ? ready : { stop: true }, {}, async () => { throw new Error(message) })
  if (action === 'start') fireEvent.click(screen.getByText('Dry filament'))
  fireEvent.click(screen.getByText(action === 'start' ? 'Dry' : 'Stop drying'))
  expect(await screen.findByRole('alert')).toHaveTextContent(message)
  expect(api.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
})

it.each(['checking', 'drying', 'cooling', 'error', 'heat_out_of_control'])(
  'offers stop immediately for %s even if the last form was ready to start', status => {
    mount(ready, { ams_drying: [{ unit: 0, status }] })
    expect(screen.getByRole('button', { name: 'Stop drying' })).toBeEnabled()
    expect(screen.queryByText('Dry filament')).toBeNull()
  })
