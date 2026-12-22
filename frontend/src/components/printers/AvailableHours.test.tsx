import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import toast from 'react-hot-toast'
import { I18nProvider } from '../../contexts/I18nContext'
import { loadLocale } from '../../i18n/translate'
import { emptyAttendedHours } from '../../utils/attendedHours'
import AvailableHours from './AvailableHours'

const hasFeature = vi.hoisted(() => vi.fn())
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature }) }))
vi.mock('react-hot-toast', () => ({ default: { success: vi.fn() } }))
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.unstubAllGlobals() })

function mount({ role = 'admin', licensed = true, enabled = false, phone = false } = {}) {
  const weekly = emptyAttendedHours().weekly
  if (enabled) {
    for (const day of ['mon', 'tue', 'wed', 'thu', 'fri'] as const) weekly[day] = [['08:00', '18:00']]
    weekly.sun = [['08:00', '18:00']]
  }
  hasFeature.mockImplementation(feature => licensed && feature === 'printer_availability')
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: phone && query === '(max-width: 639px)' }))
  const data = { weekly, enabled, runs_past_end: enabled, timezone: 'America/New_York', licensed }
  const send = vi.fn(async () => Response.json(data))
  vi.stubGlobal('fetch', send)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['auth', 'me'], { role })
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const view = render(<QueryClientProvider client={client}><I18nProvider localOnly><AvailableHours printerId={4} /></I18nProvider></QueryClientProvider>)
  return { send, invalidate, view }
}

it('does not show or request hours without the feature', () => {
  const { view, send } = mount({ licensed: false })
  expect(view.container).toBeEmptyDOMElement()
  expect(send).not.toHaveBeenCalled()
})

it('saves only editable fields in farm time and refreshes the detail, list and Timeline', async () => {
  const { send, invalidate } = mount()
  const toggle = await screen.findByRole('switch', { name: 'Limit this printer to available hours' })
  expect(send).toHaveBeenCalledWith('/api/printers/4/availability', expect.anything())
  expect(screen.getByText("Times are in the farm's time zone (America/New_York).")).toBeVisible()
  const overrun = screen.getByLabelText('Prints may run past the end of the hours')
  expect(overrun).toBeDisabled()
  expect(screen.queryByText('Copy to weekdays')).toBeNull()
  fireEvent.click(toggle)
  fireEvent.click(overrun)
  fireEvent.click(screen.getByLabelText('Add window for Monday'))
  fireEvent.click(screen.getByLabelText('Until midnight'))
  const body = { enabled: true, runs_past_end: true, weekly: { ...emptyAttendedHours().weekly, mon: [['09:00', '24:00']] } }
  send.mockResolvedValueOnce(Response.json({ ...body, licensed: true, timezone: 'America/New_York' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Saved!'))
  expect(send).toHaveBeenLastCalledWith('/api/printers/4/availability', expect.objectContaining({ method: 'PUT', body: JSON.stringify(body) }))
  for (const queryKey of [['printer', '4'], ['printers'], ['timeline']]) expect(invalidate).toHaveBeenCalledWith({ queryKey })
  expect(screen.getByLabelText('Until midnight')).toBeChecked()
})

it('sends an empty enabled schedule and keeps the draft with the server’s 422 sentence', async () => {
  const { send } = mount()
  const toggle = await screen.findByRole('switch')
  fireEvent.click(toggle)
  const detail = 'Add at least one time, or switch available hours off.'
  send.mockResolvedValueOnce(Response.json({ detail }, { status: 422 }))
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(detail)
  expect(send).toHaveBeenCalledTimes(2)
  expect(toggle).toBeChecked()
  expect(toast.success).not.toHaveBeenCalled()
})

it('groups only consecutive matching days for a non-admin', async () => {
  mount({ role: 'operator', enabled: true })
  expect(await screen.findByText('Mon-Fri 08:00-18:00')).toBeVisible()
  expect(screen.getByText('Sun 08:00-18:00')).toBeVisible()
  expect(screen.getByText('Prints may run past the end')).toBeVisible()
  expect(screen.queryByRole('switch')).toBeNull()
  expect(screen.queryByRole('button')).toBeNull()
  expect(screen.queryByText('Set available hours on a computer.')).toBeNull()
})

it('shows only the saved summary and computer hint to an admin on a phone', async () => {
  mount({ phone: true })
  expect(await screen.findByText('Always available')).toBeVisible()
  expect(screen.getByText('Set available hours on a computer.')).toBeVisible()
  expect(screen.queryByRole('switch')).toBeNull()
  expect(screen.queryByRole('button')).toBeNull()
})

it('uses the selected language for weekdays and the read-only summary', async () => {
  await loadLocale('ja')
  localStorage.setItem('odin-locale', 'ja')
  try {
    mount({ role: 'viewer', enabled: true })
    expect(await screen.findByText('月-金 08:00-18:00')).toBeVisible()
    expect(screen.getByText('時間外まで印刷を続けられます')).toBeVisible()
  } finally {
    localStorage.removeItem('odin-locale')
  }
})
