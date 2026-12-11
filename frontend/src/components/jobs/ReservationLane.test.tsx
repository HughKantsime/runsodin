import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import ReservationLane from './ReservationLane'
import { farmDayBreaks } from '../../utils/farmTime'
import type { PrinterReservation, TimelineResponse } from '../../types'

const { fetchAPI, actor } = vi.hoisted(() => ({
  fetchAPI: vi.fn(), actor: { id: 2, group_id: 3, role: 'operator' },
}))
vi.mock('../../api/client', async original => ({ ...await original(), fetchAPI }))
vi.mock('../../permissions', () => ({ getCurrentUser: () => actor }))
afterEach(() => { cleanup(); fetchAPI.mockReset(); actor.role = 'operator' })

const start = Date.parse('2099-07-02T10:00:00Z')
const booking: PrinterReservation = { id: 21, printer_id: 4, holder: 'School', note: 'Workshop',
  starts_at: '2099-07-02T11:00:00Z', ends_at: '2099-07-02T12:00:00Z', org_id: 3, reserved_for_user_id: null, can_cancel: true }

function show(rows: PrinterReservation[] = [], enabled = true) {
  const data: TimelineResponse = { start_date: '', end_date: '', slots: [], printers: [], slot_duration_minutes: 15,
    reservations: rows, reservations_enabled: enabled, farm_timezone: 'Asia/Tokyo' }
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <ReservationLane data={data} printer={{ id: 4, name: 'West' }} start={start} end={start + 4 * 3600000} />
  </QueryClientProvider>)
}

it('reserves for the selected holder using farm time and keeps the form on a conflict', async () => {
  show()
  fireEvent.click(screen.getByRole('button', { name: 'Reserve West' }))
  expect(screen.getByLabelText('Start')).toHaveValue('2099-07-02T19:00')
  fireEvent.change(screen.getByLabelText('Reserve for'), { target: { value: 'org:3' } })
  fireEvent.change(screen.getByLabelText('Note'), { target: { value: 'Workshop' } })
  fetchAPI.mockRejectedValueOnce(new Error('This printer already has a reservation during that time.')).mockResolvedValueOnce({})
  fireEvent.click(screen.getByRole('button', { name: 'Reserve' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('already has a reservation')
  fireEvent.click(screen.getByRole('button', { name: 'Reserve' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(fetchAPI).toHaveBeenLastCalledWith('/printers/4/reservations', { method: 'POST',
    body: JSON.stringify({ starts_at: '2099-07-02T10:00:00.000Z', ends_at: '2099-07-02T11:00:00.000Z', note: 'Workshop', org_id: 3 }) })
})

it('positions the band and cancels from its drawer', async () => {
  show([booking])
  const band = screen.getByRole('button', { name: /School · Workshop/ })
  expect(band).toHaveStyle({ left: '25%', width: '25%' })
  fireEvent.click(band)
  expect(screen.getByText(/Asia\/Tokyo/, { selector: 'p' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Cancel reservation' }))
  await waitFor(() => expect(fetchAPI).toHaveBeenCalledWith('/printers/reservations/21', { method: 'DELETE' }))
})

it('keeps the full lane clickable beyond the raised text and the first booking', () => {
  show([booking])
  const button = screen.getByRole('button', { name: 'Reserve West' })
  expect(button.firstElementChild).toHaveStyle({ maxWidth: '25%' })
  vi.spyOn(button, 'getBoundingClientRect').mockReturnValue(new DOMRect(120, 0, 400, 20))
  fireEvent.click(button, { clientX: 420, detail: 1 })
  expect(screen.getByLabelText('Start')).toHaveValue('2099-07-02T22:00')
})

it('shows a read-only reservation to another viewer', () => {
  actor.role = 'viewer'
  show([{ ...booking, can_cancel: false }])
  expect(screen.queryByRole('button', { name: 'Reserve West' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: /Workshop/ }))
  expect(screen.queryByRole('button', { name: 'Cancel reservation' })).toBeNull()
})

it('hides the calendar controls when the feature is unavailable', () => {
  show([], false)
  expect(screen.queryByRole('button')).toBeNull()
})


it('keeps day boundaries aligned with the farm clock across a daylight-saving change', () => {
  const days = farmDayBreaks(Date.parse('2027-03-13T12:00:00Z'), Date.parse('2027-03-16T00:00:00Z'), 'America/New_York')
  expect(days.map(t => new Date(t).toISOString())).toEqual(['2027-03-14T05:00:00.000Z', '2027-03-15T04:00:00.000Z'])
})
