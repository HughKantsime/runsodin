import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import AddVisitControl from './AddVisitControl'
import AttendedHoursSetting from '../admin/AttendedHoursSetting'
import { config as configApi } from '../../api'
import { emptyAttendedHours } from '../../utils/attendedHours'

const { fetchAPI } = vi.hoisted(() => ({ fetchAPI: vi.fn() }))
vi.mock('../../api/client', async original => ({ ...await original(), fetchAPI }))
vi.mock('../../permissions', () => ({ getCurrentUser: () => ({ role: 'admin', group_id: null }) }))
afterEach(() => { cleanup(); fetchAPI.mockReset() })

it('waits for the farm zone after load failure and submits one visit to its endpoint', async () => {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone === 'Asia/Tokyo' ? 'UTC' : 'Asia/Tokyo'
  const hours = emptyAttendedHours()
  const config = { farm_timezone_effective: { zone }, attended_hours: hours }
  fetchAPI.mockRejectedValueOnce(new Error('offline')).mockImplementation(async (path, options) => {
    if (path === '/config/attended-hours/visits') {
      hours.visits = [JSON.parse(options.body)]
      return hours
    }
    return { ...config, attended_hours: { ...hours } }
  })
  function SavedHours() {
    const { data } = useQuery({ queryKey: ['config'], queryFn: configApi.get })
    return <AttendedHoursSetting config={data} />
  }
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <AddVisitControl /><SavedHours />
  </QueryClientProvider>)
  fireEvent.click(screen.getByRole('button', { name: 'Add a visit' }))
  await screen.findByRole('alert')
  expect(screen.getByRole('button', { name: 'Save visit' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  fireEvent.change(await screen.findByLabelText('Start (' + zone + ')'), { target: { value: '2099-07-02T09:00' } })
  fireEvent.change(screen.getByLabelText('End (' + zone + ')'), { target: { value: '2099-07-02T10:00' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save visit' }))
  const times = zone === 'Asia/Tokyo' ? ['00', '01'] : ['09', '10']
  await waitFor(() => expect(fetchAPI).toHaveBeenCalledWith('/config/attended-hours/visits', {
    method: 'POST', body: JSON.stringify({ start: '2099-07-02T' + times[0] + ':00:00.000Z', end: '2099-07-02T' + times[1] + ':00:00.000Z' }),
  }))
  expect(await screen.findByText(/09:00.*10:00/)).toBeInTheDocument()
  await waitFor(() => expect(screen.getByRole('button', { name: 'Add a visit' })).toHaveAttribute('aria-expanded', 'false'))
  expect(screen.queryByRole('button', { name: 'Save visit' })).toBeNull()
})

it.each([['visits', 'visits'], ['away', 'absences']] as const)('posts the %s removal with both instants', async (kind, path) => {
  const entry = { start: '2099-07-02T09:00:00Z', end: '2099-07-02T10:00:00Z' }
  fetchAPI.mockResolvedValueOnce(emptyAttendedHours())
  await configApi.removeException(kind, entry)
  expect(fetchAPI).toHaveBeenCalledWith('/config/attended-hours/' + path + '/remove',
    { method: 'POST', body: JSON.stringify(entry) })
})
