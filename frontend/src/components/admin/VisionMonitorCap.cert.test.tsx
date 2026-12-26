// Cert C (final review MEDIUM-3) — vision settings show the concurrent-thread cap and save a new limit.
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import VisionSettingsTab from './VisionSettingsTab'

const api = vi.hoisted(() => ({ get: vi.fn(), set: vi.fn(), status: vi.fn(), list: vi.fn() }))
vi.mock('../../api', () => ({ vision: { getSettings: api.get, updateSettings: api.set, monitorStatus: api.status, getPrinterSettings: vi.fn(), updatePrinterSettings: vi.fn() }, printers: { list: api.list } }))
vi.mock('../../permissions', () => ({ getCurrentUser: () => ({ id: 1, role: 'admin', group_id: 2 }) }))
vi.mock('./VisionModelUpload', () => ({ default: () => null }))
afterEach(() => { cleanup(); vi.clearAllMocks() })

it('shows the server time and warns only on the slow printer, then hides both when unreported', async () => {
  api.get.mockResolvedValue({ enabled: true, retention_days: 30 })
  api.list.mockResolvedValue([
    { id: 41, name: 'North', camera_url: 'rtsp://north' },
    { id: 42, name: 'South', camera_url: 'rtsp://south' },
  ])
  api.status.mockResolvedValueOnce({ capped: false, detection_ms: 125, slow_printer_ids: [42] })
  const panel = render(<VisionSettingsTab />)
  const south = await screen.findByText('South')
  expect(screen.getByText('Detection takes about 125 ms per picture on this server.')).toBeInTheDocument()
  const warning = screen.getByRole('alert')
  expect(warning).toHaveTextContent("Detection takes more than half of this printer's capture interval on this server. Raise the interval or watch fewer printers.")
  expect(south.closest('div.rounded-md')).toContainElement(warning)
  panel.unmount()

  api.status.mockResolvedValueOnce({ capped: false, detection_ms: null, slow_printer_ids: [] })
  render(<VisionSettingsTab />)
  await screen.findByText('South')
  expect(screen.queryByText(/Detection takes about/)).toBeNull()
  expect(screen.queryByRole('alert')).toBeNull()
})

it('shows a frozen camera warning only on the affected printer', async () => {
  api.get.mockResolvedValue({ enabled: true, retention_days: 30 })
  api.status.mockResolvedValue({ capped: false, frozen_printer_ids: [42] })
  api.list.mockResolvedValue([
    { id: 41, name: 'North', camera_url: 'rtsp://north' },
    { id: 42, name: 'South', camera_url: 'rtsp://south' },
  ])
  render(<VisionSettingsTab />)
  const warning = 'Camera frozen: Vigil is not watching this printer'
  const south = await screen.findByText('South')
  expect(within(south.closest('div.rounded-md') as HTMLElement).getByText(warning)).toBeInTheDocument()
  expect(screen.getAllByText(warning)).toHaveLength(1)
})

it('shows that the cap is reached and saves a raised limit', async () => {
  api.get.mockResolvedValue({ enabled: true, retention_days: 30 })
  api.status.mockResolvedValue({ max_threads: 16, reported: true, active_threads: 16, capped: true, capped_count: 3, capped_printer_ids: [41, 42] })
  api.list.mockResolvedValue([]); api.set.mockResolvedValue({})
  render(<VisionSettingsTab />)
  expect(await screen.findByRole('alert')).toHaveTextContent('Vision thread cap reached (16 of 16 running): 3 printers waiting (IDs 41, 42)')
  const limit = screen.getByLabelText('Max printers monitored at once:')
  expect(limit).toHaveValue(16)
  fireEvent.change(limit, { target: { value: '24' } })
  fireEvent.click(screen.getByRole('button', { name: /Save/ }))
  await waitFor(() => expect(api.set).toHaveBeenCalledExactlyOnceWith({ enabled: true, retention_days: 30, max_threads: 24 }))
})

it('uses the singular warning when one printer is waiting', async () => {
  api.get.mockResolvedValue({ enabled: true, retention_days: 30 })
  api.status.mockResolvedValue({ max_threads: 16, reported: true, active_threads: 16, capped: true, capped_count: 1, capped_printer_ids: [] })
  api.list.mockResolvedValue([])
  render(<VisionSettingsTab />)
  expect(await screen.findByRole('alert')).toHaveTextContent('1 printer waiting. Raise the limit to monitor it.')
})

it('shows no cap warning while under the limit', async () => {
  api.get.mockResolvedValue({ enabled: true, retention_days: 30 })
  api.status.mockResolvedValue({ max_threads: 16, reported: true, active_threads: 2, capped: false, capped_count: 0, capped_printer_ids: [] })
  api.list.mockResolvedValue([])
  render(<VisionSettingsTab />)
  await waitFor(() => expect(api.status).toHaveBeenCalled())
  expect(screen.queryByRole('alert')).toBeNull()
})
