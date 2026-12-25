import { cleanup, fireEvent, render, screen } from '@testing-library/react'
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
  expect(screen.getByLabelText(/Not before \(/)).toHaveValue('2026-11-01T01:30')
  expect(submit).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit).toHaveBeenCalledWith(21, expect.objectContaining({ not_before: '2026-11-01T06:30:00.000Z' }))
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
