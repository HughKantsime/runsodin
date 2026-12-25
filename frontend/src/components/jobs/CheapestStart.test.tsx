import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { DisplayCurrency } from '../../contexts/DisplayCurrency'
import { CreateJobModal, EditJobModal } from './JobModals'

const api = vi.hoisted(() => ({ cheapestStart: vi.fn(), licensed: true }))
vi.mock('../../api', () => ({ jobs: { cheapestStart: api.cheapestStart } }))
vi.mock('../../LicenseContext', () => ({
  useLicense: () => ({ hasFeature: (feature: string) => api.licensed && feature === 'auto_planning' }),
}))

const find = 'Find the cheapest start'
const saveFirst = 'Save your changes to the quantity, print time or due date first.'
const suggestion = { reason: null, start: '2026-11-01T06:30:00Z', price_at_start: .125, price_now: .27, saving: .147 }
beforeEach(() => {
  api.licensed = true
  api.cheapestStart.mockReset().mockResolvedValue(suggestion)
})
afterEach(cleanup)

function mount(create = false, fields = {}) {
  const client = new QueryClient()
  client.setQueryData(['config'], { farm_timezone_effective: { zone: 'America/New_York' } })
  const submit = vi.fn()
  const job = { id: 21, item_name: 'Part', quantity: 1, status: 'pending', ...fields }
  render(<QueryClientProvider client={client}><DisplayCurrency.Provider value="USD">
    {create ? <CreateJobModal isOpen onClose={vi.fn()} onSubmit={submit} /> :
      <EditJobModal isOpen job={job} onClose={vi.fn()} onSubmit={submit} />}
  </DisplayCurrency.Provider></QueryClientProvider>)
  return submit
}

it.each(['create', 'unlicensed'])('hides the suggestion button on %s', scenario => {
  api.licensed = scenario !== 'unlicensed'
  mount(scenario === 'create')
  expect(screen.queryByRole('button', { name: find })).toBeNull()
  expect(api.cheapestStart).not.toHaveBeenCalled()
})

it('prices only on click and saves the second occurrence of a repeated farm time only on Save', async () => {
  const submit = mount()
  expect(api.cheapestStart).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: find }))
  expect(await screen.findByText(/Cheapest start:/)).toHaveTextContent(/1:30.*EST.*Electricity USD 0.125 per kWh instead of USD 0.27 now\./)
  expect(api.cheapestStart).toHaveBeenCalledWith(21)
  expect(screen.getByText(/About USD 0.15 less for this print\./)).toBeInTheDocument()
  expect(screen.getByText('This sets the earliest start. The planner may start the job later.')).toBeInTheDocument()
  const mode = screen.getByLabelText('Start preference')
  expect(mode).toHaveValue('soon')
  fireEvent.click(screen.getByRole('button', { name: 'Use this time' }))
  expect(mode).toHaveValue('after')
  expect(screen.getByText(find)).toBeEnabled()
  expect(screen.queryByText(saveFirst)).toBeNull()
  expect(screen.getByLabelText(/Not before \(/)).toHaveValue('2026-11-01T01:30')
  expect(submit).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit).toHaveBeenCalledWith(21, expect.objectContaining({ not_before: '2026-11-01T06:30:00.000Z' }))
})

it.each([
  ['quantity', () => screen.getByLabelText('Quantity'), '2', '1'],
  ['print time', () => screen.getByText('Duration (hours)').parentElement!.querySelector('input')!, '4', '3.0'],
  ['due date', () => screen.getByLabelText('Due Date'), '2026-11-04', '2026-11-03'],
  ['finish time', () => screen.getByLabelText(/Finish by \(/), '2026-11-02T19:30', '2026-11-02T20:00'],
] as const)('requires a new search after changing the %s and changing it back', async (name, input, changed, saved) => {
  mount(false, { duration_hours: 3, due_date: '2026-11-03T01:00:00' })
  if (name === 'finish time') fireEvent.change(screen.getByLabelText('Start preference'), { target: { value: 'finish' } })
  fireEvent.click(screen.getByText(find))
  expect(await screen.findByText('Use this time')).toBeInTheDocument()
  fireEvent.change(input(), { target: { value: changed } })
  expect(screen.getByText(find)).toBeDisabled()
  expect(screen.getByText(saveFirst)).toBeInTheDocument()
  expect(screen.queryByText(/Cheapest start:/)).toBeNull()
  expect(screen.queryByText('Use this time')).toBeNull()
  fireEvent.change(input(), { target: { value: saved } })
  expect(screen.getByText(find)).toBeEnabled()
  expect(screen.queryByText(saveFirst)).toBeNull()
  expect(screen.queryByText('Use this time')).toBeNull()
  expect(api.cheapestStart).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText(find))
  expect(await screen.findByText('Use this time')).toBeInTheDocument()
  expect(api.cheapestStart).toHaveBeenCalledTimes(2)
})

it('discards a pending result even if the saved quantity is restored before it arrives', async () => {
  let resolve!: (value: typeof suggestion) => void
  const pending = new Promise<typeof suggestion>(done => { resolve = done })
  api.cheapestStart.mockReturnValueOnce(pending)
  mount()
  fireEvent.click(screen.getByText(find))
  await vi.waitFor(() => expect(api.cheapestStart).toHaveBeenCalledOnce())
  fireEvent.change(screen.getByLabelText('Quantity'), { target: { value: '' } })
  expect(screen.getByText(saveFirst)).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Quantity'), { target: { value: '1' } })
  expect(screen.getByText(find)).toBeEnabled()
  await act(async () => { resolve(suggestion); await pending })
  expect(screen.queryByText('Use this time')).toBeNull()
})

it('checks the selected occurrence of a repeated finish time and resets it on leaving Finish by', () => {
  mount(false, { due_date: '2026-11-01T06:30:00Z' })
  const mode = screen.getByLabelText('Start preference')
  fireEvent.change(mode, { target: { value: 'finish' } })
  expect(screen.getByText(find)).toBeEnabled()
  fireEvent.change(screen.getByLabelText('Which occurrence?'), { target: { value: '2026-11-01T05:30:00.000Z' } })
  expect(screen.getByText(find)).toBeDisabled()
  fireEvent.change(mode, { target: { value: 'soon' } })
  expect(screen.getByText(find)).toBeEnabled()
})

it.each([null, .009])('omits savings of %s and replaces an edited Not before value', async saving => {
  api.cheapestStart.mockResolvedValue({ ...suggestion, saving })
  mount(false, { status: 'scheduled', not_before: '2026-10-30T12:00:00Z' })
  fireEvent.change(screen.getByLabelText(/Not before \(/), { target: { value: '2026-10-31T12:00' } })
  fireEvent.click(screen.getByText(find))
  fireEvent.click(await screen.findByText('Use this time'))
  expect(screen.queryByText(/less for this print/)).toBeNull()
  expect(screen.getByLabelText(/Not before \(/)).toHaveValue('2026-11-01T01:30')
})

it.each([
  ['no_tariff', 'No time-of-day electricity prices are set.'],
  ['duration_unknown', 'This job has no print time, so a cheapest start cannot be worked out.'],
  ['now_is_cheapest', 'Starting now is already the cheapest.'],
  ['no_slack', 'The due date leaves no room to wait.'],
  ['too_long', 'This print is too long to work out a cheapest start.'],
  ['not_editable', 'This job’s start time cannot be changed here.'],
  ['not_waiting', 'This job is no longer waiting.', 'printing'],
])('explains %s', async (reason, message, status = 'pending') => {
  api.cheapestStart.mockResolvedValue({ reason, start: null })
  mount(false, { status })
  fireEvent.click(screen.getByRole('button', { name: find }))
  expect(await screen.findByText(message)).toBeInTheDocument()
  expect(screen.queryByText('Use this time')).toBeNull()
})

it('shows a request error and allows another attempt', async () => {
  api.cheapestStart.mockRejectedValueOnce(new Error('Job not found'))
  mount()
  fireEvent.click(screen.getByText(find))
  expect(await screen.findByRole('alert')).toHaveTextContent('Job not found')
  fireEvent.click(screen.getByText(find))
  expect(await screen.findByText('Use this time')).toBeInTheDocument()
  expect(screen.queryByRole('alert')).toBeNull()
})
