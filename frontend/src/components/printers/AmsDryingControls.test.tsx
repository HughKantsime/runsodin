import { act, fireEvent, render, cleanup, screen, waitFor } from '@testing-library/react'
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import AmsDryingControls from './AmsDryingControls'
import { fetchAPI } from '../../api/client'
import type { Printer, DryingControl } from '../../types/printer'

const access = vi.hoisted(() => ({ edit: true }))
vi.mock('../../permissions', () => ({ canDo: (action: string) => action === 'printers.edit' && access.edit }))
vi.mock('../../api/client', () => ({ fetchAPI: vi.fn() }))
const api = vi.mocked(fetchAPI)
const ready = { hardware_id: 128, reason: null, temp_c: 65, filament: 'PETG', hours: 12, max_hours: 18 }
const printer = { id: 9, api_type: 'bambu' } as Printer

afterEach(() => { cleanup(); vi.useRealTimers(); onlineManager.setOnline(true); vi.resetAllMocks(); access.edit = true })

function mount(control?: DryingControl, changes = {}, answer = async () => ({ message: 'The printer agreed.' }),
  canStop: boolean | null = true) {
  const data = { can_stop_drying: canStop ?? undefined, units: [{ unit: 0, drying_control: control }] }
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  client.setQueryData(['ams-current', 9], data)
  api.mockImplementation(async (_, init) => init?.method === 'POST' ? answer() : data)
  render(<QueryClientProvider client={client}><AmsDryingControls printer={{ ...printer, ...changes }} /></QueryClientProvider>)
  return client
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

it.each([false, null])('requires a positive server permission for a card-only stop (%s)', canStop => {
  mount(undefined, { ams_drying: [{ unit: 0, status: 'error' }] }, undefined, canStop)
  expect(screen.queryByRole('button')).toBeNull()
})

it.each(['success', 'failure'])('lets Stop interrupt a pending Start and keeps its message after late %s', async result => {
  let finishStart!: () => void
  let finishStop!: () => void
  const started = new Promise<{ message: string }>((resolve, reject) => {
    finishStart = () => result === 'success' ? resolve({ message: 'Started.' }) : reject(new Error('Start failed.'))
  })
  const stopped = new Promise<{ message: string }>(resolve => { finishStop = () => resolve({ message: 'Stopped.' }) })
  const answer = vi.fn().mockReturnValueOnce(started).mockReturnValueOnce(stopped)
  mount(ready, {}, answer)
  fireEvent.click(screen.getByText('Dry filament'))
  fireEvent.click(screen.getByText('Dry'))
  const stop = await screen.findByRole('button', { name: 'Stop drying' })
  expect(stop).toBeEnabled()
  expect(screen.getByText('Dry')).toBeDisabled()
  fireEvent.click(stop)
  await waitFor(() => expect(api).toHaveBeenCalledWith('/printers/9/ams/1/drying/stop?hardware_id=128', { method: 'POST', quiet: true }))
  expect(stop).toBeDisabled()
  expect(screen.getByText('Dry')).toBeDisabled()
  finishStop()
  expect(await screen.findByText('Stopped.')).toHaveAttribute('role', 'status')
  await act(async () => { finishStart(); await started.catch(() => {}); await new Promise(resolve => setTimeout(resolve, 10)) })
  expect(screen.getByRole('status')).toHaveTextContent('Stopped.')
  expect(screen.queryByRole('alert')).toBeNull()
  expect(answer).toHaveBeenCalledTimes(2)
})

it('shows the reason even when the button cannot be focused', () => {
  const reason = 'Connect the AMS to its own power adapter.'
  mount({ reason, hardware_id: 0 })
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
    method: 'POST', body: JSON.stringify({ temp_c: 54, hours: 12, hardware_id: 128 }), quiet: true,
  })
  expect(screen.queryByText('Dry filament')).toBeNull()
  fireEvent.click(screen.getByText('Stop drying'))
  await waitFor(() => expect(api).toHaveBeenCalledWith('/printers/9/ams/1/drying/stop?hardware_id=128', { method: 'POST', quiet: true }))
})

it('stops with one press, without a body or confirmation', async () => {
  mount({ stop: true }, { gcode_state: 'RUNNING' })
  fireEvent.click(screen.getByText('Stop drying'))
  await waitFor(() => expect(api).toHaveBeenCalledWith('/printers/9/ams/1/drying/stop', { method: 'POST', quiet: true }))
  expect(await screen.findByText('The printer agreed.')).toBeVisible()
})

it.each([
  ['start', 'The AMS is updating.', false],
  ['start', 'The printer did not answer. It may still have started. Check the AMS.', true],
  ['start', 'Network error. Check your connection and try again.', true],
  ['stop', 'The printer did not answer. It may still be heating. Check the AMS.', true],
] as const)('announces the %s refusal or missing answer and never retries', async (action, message, showStop) => {
  mount(action === 'start' ? ready : { stop: true }, {}, async () => { throw new Error(message) })
  if (action === 'start') fireEvent.click(screen.getByText('Dry filament'))
  fireEvent.click(screen.getByText(action === 'start' ? 'Dry' : 'Stop drying'))
  expect(await screen.findByRole('alert')).toHaveTextContent(message)
  expect(!!screen.queryByText('Stop drying')).toBe(showStop)
  expect(api.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
})

it.each(['checking', 'drying', 'cooling', 'error', 'heat_out_of_control'])(
  'offers stop immediately for %s even if the last form was ready to start', status => {
    mount(ready, { ams_drying: [{ unit: 0, status }] })
    expect(screen.getByRole('button', { name: 'Stop drying' })).toBeEnabled()
    expect(screen.queryByText('Dry filament')).toBeNull()
  })

it('closes the form if the displayed unit changes and does not reopen it', async () => {
  const client = mount(ready)
  fireEvent.click(screen.getByText('Dry filament'))
  expect(screen.getByLabelText(/Temperature/)).toBeVisible()
  const change = (id: number) => client.setQueryData(['ams-current', 9], {
    units: [{ unit: 0, drying_control: { ...ready, hardware_id: id } }],
  })
  change(0)
  await waitFor(() => expect(screen.queryByLabelText(/Temperature/)).toBeNull())
  change(128)
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
  expect(screen.queryByLabelText(/Temperature/)).toBeNull()
  expect(api).not.toHaveBeenCalled()
})

it('keeps a server stop and its hardware ID despite cached stopping telemetry', async () => {
  mount({ stop: true, hardware_id: 0 }, { ams_drying: [{ unit: 0, status: 'stopping' }] })
  fireEvent.click(screen.getByText('Stop drying'))
  await waitFor(() => expect(api).toHaveBeenCalledWith('/printers/9/ams/1/drying/stop?hardware_id=0', { method: 'POST', quiet: true }))
})

it.each(['start', 'stop'])('fails an offline %s right away and never sends it on reconnect', async action => {
  mount(action === 'start' ? ready : { stop: true })
  onlineManager.setOnline(false)
  if (action === 'start') fireEvent.click(screen.getByText('Dry filament'))
  fireEvent.click(screen.getByText(action === 'start' ? 'Dry' : 'Stop drying'))
  expect(await screen.findByRole('alert')).toHaveTextContent('offline')
  await act(async () => { onlineManager.setOnline(true) })
  expect(api.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(0)
})

it('offers stop for five minutes while the printer still reports off', async () => {
  vi.useFakeTimers()
  mount(ready)
  fireEvent.click(screen.getByText('Dry filament'))
  fireEvent.click(screen.getByText('Dry'))
  await act(async () => { await vi.advanceTimersByTimeAsync(100) })
  await act(async () => { await vi.advanceTimersByTimeAsync(299000) })
  expect(screen.getByText('Stop drying')).toBeEnabled()
  await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
  expect(screen.queryByText('Stop drying')).toBeNull()
  expect(screen.getByText('Dry filament')).toBeEnabled()
})

it('returns control to telemetry once the AMS has reported a new state', async () => {
  const client = mount(ready)
  fireEvent.click(screen.getByText('Dry filament'))
  fireEvent.click(screen.getByText('Dry'))
  expect(await screen.findByText('Stop drying')).toBeEnabled()
  client.setQueryData(['ams-current', 9], { units: [{ unit: 0, drying: { status: 'drying' },
    drying_control: { stop: true, hardware_id: 128 } }] })
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
  client.setQueryData(['ams-current', 9], { units: [{ unit: 0, drying: { status: 'off' }, drying_control: ready }] })
  expect(await screen.findByText('Dry filament')).toBeEnabled()
  expect(screen.queryByText('Stop drying')).toBeNull()
})
