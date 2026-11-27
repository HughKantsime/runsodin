import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import AttendedHoursSetting from './AttendedHoursSetting'
import { emptyAttendedHours } from '../../utils/attendedHours'
import type { AppConfig } from '../../api/system'

const api = vi.hoisted(() => ({ update: vi.fn(async (d: unknown) => d), addException: vi.fn(), removeException: vi.fn() }))
vi.mock('../../api', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  config: api,
}))
vi.mock('../../permissions', () => ({
  getCurrentUser: () => ({ id: 1, role: 'admin', group_id: null }),
}))

beforeEach(() => { api.update.mockClear() })
afterEach(() => { cleanup(); vi.restoreAllMocks() })

function mount(cfg: AppConfig, refetch?: () => Promise<AppConfig>) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['config'], cfg)
  function Settings() {
    const query = useQuery<AppConfig>({ queryKey: ['config'], queryFn: refetch ?? (() => client.getQueryData<AppConfig>(['config'])!), staleTime: Infinity })
    return <AttendedHoursSetting config={query.data} />
  }
  render(
    <QueryClientProvider client={client}>
      <Settings />
    </QueryClientProvider>,
  )
  return client
}

it('round-trips weekly windows, copy to weekdays, bed-clear time, and one-off visits', async () => {
  mount({
    farm_timezone_effective: { zone: 'America/New_York', source: 'setting' },
    attended_hours: {
      enabled: false,
      weekly: { mon: [], tue: [], wed: [], thu: [], fri: [], sat: [], sun: [] },
      visits: [],
      away: [],
      bed_clear_minutes: 5,
    },
  })

  fireEvent.click(screen.getByRole('switch', { name: /Use attended hours/i }))
  fireEvent.change(screen.getByLabelText(/Plate-clear time/i), { target: { value: '10' } })
  fireEvent.click(screen.getByRole('button', { name: 'Add window for Monday' }))
  fireEvent.click(screen.getByRole('button', { name: /Copy to weekdays/i }))
  fireEvent.click(screen.getByRole('button', { name: /Save attended hours/i }))

  await waitFor(() => {
    expect(api.update).toHaveBeenCalledWith({
      attended_hours: expect.objectContaining({
        enabled: true,
        bed_clear_minutes: 10,
        weekly: {
          mon: [['09:00', '17:00']],
          tue: [['09:00', '17:00']],
          fri: [['09:00', '17:00']],
          wed: [['09:00', '17:00']],
          thu: [['09:00', '17:00']],
        },
      }),
    })
  })
})

it('preserves drafts through refetch, validates empty clear time, and displays the merged midnight window', async () => {
  const cfg = { farm_timezone_effective: { zone: 'UTC' } }
  const client = mount(cfg)
  const minutes = screen.getByLabelText(/Plate-clear time/)
  fireEvent.change(minutes, { target: { value: '' } })
  fireEvent.click(screen.getByRole('button', { name: /Save attended hours/ }))
  expect(screen.getByRole('alert')).toHaveTextContent('between 0 and 120')
  expect(api.update).not.toHaveBeenCalled()
  fireEvent.change(minutes, { target: { value: '14' } })
  const add = screen.getByRole('button', { name: 'Add window for Monday' })
  fireEvent.click(add)
  fireEvent.click(screen.getByLabelText('Until midnight'))
  fireEvent.click(add)
  await act(async () => { client.setQueryData(['config'], { ...cfg, currency: 'USD' }) })
  expect(minutes).toHaveValue(14)
  expect(screen.getByLabelText('Monday window 2 end')).toBeInTheDocument()
  api.update.mockResolvedValueOnce({ attended_hours: { enabled: false, bed_clear_minutes: 14,
    weekly: { mon: [['09:00', '24:00']] }, visits: [], away: [] } })
  fireEvent.click(screen.getByRole('button', { name: /Save attended hours/ }))
  await waitFor(() => expect(screen.queryByLabelText('Monday window 2 end')).toBeNull())
  expect(api.update).toHaveBeenCalledWith({ attended_hours: { bed_clear_minutes: 14,
    weekly: expect.objectContaining({ mon: [['09:00', '24:00'], ['18:00', '20:00']] }) } })
  expect(screen.getByLabelText('Until midnight')).toBeChecked()
})

it.each([['visits', 'Visit', 'visit'], ['away', 'Absence', 'absence']])('edits a single %s entry in farm time', async (kind, label, noun) => {
  mount({ farm_timezone_effective: { zone: 'Asia/Tokyo' } })
  const entry = { start: '2099-07-02T00:00:00.000Z', end: '2099-07-02T01:00:00.000Z' }
  api.addException.mockResolvedValueOnce({ [kind]: [entry] })
  api.removeException.mockResolvedValueOnce({ [kind]: [] })
  fireEvent.change(screen.getByLabelText(label + ' start (Asia/Tokyo)'), { target: { value: '2099-07-02T09:00' } })
  fireEvent.change(screen.getByLabelText(label + ' end (Asia/Tokyo)'), { target: { value: '2099-07-02T10:00' } })
  fireEvent.click(screen.getByRole('button', { name: 'Add ' + noun }))
  expect(await screen.findByText(/09:00.*10:00/)).toBeInTheDocument()
  expect(api.addException).toHaveBeenCalledWith(kind, entry)
  fireEvent.click(screen.getByRole('button', { name: 'Remove ' + noun + ' 1' }))
  await waitFor(() => expect(screen.queryByText(/09:00.*10:00/)).toBeNull())
  expect(api.removeException).toHaveBeenCalledWith(kind, entry)
  expect(api.update).not.toHaveBeenCalled()
})

it('keeps an independently edited Friday through a refetch and sends only Monday', async () => {
  const hours = emptyAttendedHours()
  const cfg = { attended_hours: hours }
  const refreshed: AppConfig = { attended_hours: { ...hours, weekly: { ...hours.weekly, fri: [['11:00', '12:00']] } } }
  const client = mount(cfg, async () => refreshed)
  fireEvent.click(screen.getByRole('button', { name: 'Add window for Monday' }))
  await act(async () => { await client.refetchQueries({ queryKey: ['config'] }) })
  expect(await screen.findByLabelText('Friday window 1 start')).toHaveValue('11:00')
  fireEvent.click(screen.getByRole('button', { name: /Save attended hours/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith({
    attended_hours: { weekly: { mon: [['09:00', '17:00']] } },
  }))
})

it('displays UTC visit times and names the unrecognized farm zone', () => {
  const hours = emptyAttendedHours()
  hours.visits.push({ start: '2099-07-02T09:00:00Z', end: '2099-07-02T10:00:00Z' })
  mount({ attended_hours: hours, farm_timezone_effective: { zone: 'New/Zone' } })
  expect(screen.getByText(/09:00.*10:00/)).toHaveTextContent('UTC')
  expect(screen.getByRole('heading', { name: /One-off visits/ })).toHaveTextContent('New/Zone')
})

it('keeps the edited value while a save without settings refetches the config', async () => {
  const hours = emptyAttendedHours()
  let finish!: (cfg: AppConfig) => void
  const refetch = vi.fn(() => new Promise<AppConfig>(resolve => { finish = resolve }))
  mount({ attended_hours: hours }, refetch)
  api.update.mockResolvedValueOnce({ success: true })
  const minutes = screen.getByLabelText(/Plate-clear time/)
  fireEvent.change(minutes, { target: { value: '14' } })
  fireEvent.click(screen.getByRole('button', { name: /Save attended hours/ }))
  await waitFor(() => expect(refetch).toHaveBeenCalled())
  expect(minutes).toHaveValue(14)
  await act(async () => { finish({ attended_hours: { ...hours, bed_clear_minutes: 15 } }) })
  await waitFor(() => expect(minutes).toHaveValue(15))
})
