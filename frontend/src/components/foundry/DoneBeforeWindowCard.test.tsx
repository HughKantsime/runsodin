import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import DoneBeforeWindowCard from './DoneBeforeWindowCard'
import type { Printer, PrintJob } from '../../types'

const get = vi.hoisted(() => vi.fn())
const hasFeature = vi.hoisted(() => vi.fn())
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature }) }))
vi.mock('../../api', () => ({ config: { get } }))
afterEach(() => { cleanup(); vi.useRealTimers(); get.mockReset() })

it('counts current prints, opens the list, and refreshes at the window boundary and on an interval', async () => {
  hasFeature.mockImplementation(feature => feature === 'visit_list')
  vi.useFakeTimers()
  const now = Date.parse('2099-01-01T12:00:00Z')
  vi.setSystemTime(now)
  const config = (start: number, end: number, active: boolean) => ({
    attended_hours: { enabled: true },
    attended_hours_window: { start: new Date(start).toISOString(), end: new Date(end).toISOString(), active },
  })
  const current = config(now - 60000, now + 1000, true)
  const next = config(now + 60000, now + 120000, false)
  const client = new QueryClient()
  client.setQueryData(['config'], current)
  get.mockResolvedValue(next)
  const printers = [{ id: 1, name: 'Press', gcode_state: 'RUNNING' }] as Printer[]
  const prints = [{ id: 7, printer_id: 1, status: 'running', remaining_minutes: 1, display_name: 'Part' }] as PrintJob[]
  render(<QueryClientProvider client={client}><MemoryRouter>
    <DoneBeforeWindowCard printers={printers} prints={prints} now={now} />
  </MemoryRouter></QueryClientProvider>)
  expect(screen.getByRole('link', { name: 'Next visit list' })).toHaveAttribute('href', '/visit')
  fireEvent.click(screen.getByRole('button', { name: /Current window.*0 printers/ }))
  expect(screen.getByTestId('done-before-window-list')).toHaveTextContent('No current prints')
  await act(async () => { await vi.advanceTimersByTimeAsync(1010) })
  expect(get).toHaveBeenCalledTimes(1)
  expect(screen.getByRole('button', { name: /Next window.*1 printer/ })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Press' })).toHaveAttribute('href', '/printers/1')
  await act(async () => { await vi.advanceTimersByTimeAsync(30010) })
  expect(get).toHaveBeenCalledTimes(2)
})

it('keeps the window count without a visit link when the plan lacks visit_list', () => {
  hasFeature.mockReturnValue(false)
  const client = new QueryClient()
  const now = Date.now()
  client.setQueryData(['config'], { attended_hours: { enabled: true },
    attended_hours_window: { end: new Date(now + 60000).toISOString(), active: true } })
  render(<QueryClientProvider client={client}><MemoryRouter>
    <DoneBeforeWindowCard printers={[]} now={now} />
  </MemoryRouter></QueryClientProvider>)
  expect(screen.getByRole('button', { name: /Current window.*0 printers/ })).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: 'Next visit list' })).toBeNull()
})

it('hides the Floor card when the attended window has no end', () => {
  const client = new QueryClient()
  const now = Date.now()
  client.setQueryData(['config'], { attended_hours: { enabled: true },
    attended_hours_window: { start: new Date(now).toISOString(), end: null, active: true } })
  render(<QueryClientProvider client={client}><DoneBeforeWindowCard printers={[]} now={now} /></QueryClientProvider>)
  expect(screen.queryByTestId('done-before-window-card')).toBeNull()
})
