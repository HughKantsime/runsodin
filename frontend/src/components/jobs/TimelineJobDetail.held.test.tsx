import { cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import BlockDetail from './TimelineJobDetail'
import { applyTheme } from '../../hooks/themePreferences'

const api = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('../../api', () => ({ jobs: { get: api.get }, printJobs: { get: api.get } }))
vi.mock('../../permissions', () => ({ canDo: (action: string) => action === 'jobs.start' }))
vi.mock('../shared/ControlledPart', () => ({ default: () => null }))
vi.mock('./JobAmsMapping', () => ({ default: () => null }))
vi.mock('./JobTimeline', () => ({ default: () => null }))
vi.mock('./JobCost', () => ({ default: () => null }))
afterEach(() => { cleanup(); applyTheme('dark', 'classic'); vi.clearAllMocks() })

it.each([
  ['foundry', true, 'Waits for you (held)'],
  ['foundry', false, 'scheduled'],
  ['classic', true, 'scheduled'],
] as const)('%s detail describes hold=%s accurately without changing Classic', async (theme, hold, label) => {
  applyTheme('dark', theme)
  api.get.mockResolvedValue({ id: 1, display_name: 'Held part', status: 'scheduled', hold, estimated_cost: 12.5 })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><BlockDetail block={{ job_id: 1, printer_name: 'Press', start: '2026-11-04T12:00:00Z', end: '2026-11-04T14:00:00Z' }} /></QueryClientProvider>)
  expect(await screen.findByText(label)).toBeInTheDocument()
  if (hold) {
    expect(screen.queryByRole('button', { name: 'Start by hand' })).toBeNull()
    expect(screen.getByText('On hold until it is released')).toBeVisible()
  } else expect(screen.getByRole('button', { name: 'Start by hand' })).toBeVisible()
  expect(screen.getByText('12.50')).toBeVisible()
  if (hold && theme === 'foundry') expect(screen.queryByText('scheduled')).toBeNull()
})


it('shows the recorded printer name when a printer is deleted with its timeline detail open', async () => {
  api.get.mockResolvedValue({ id: 1, display_name: 'Part', printer_id: null, printer_name: 'Press (deleted)', status: 'completed' })
  const client = new QueryClient()
  render(<QueryClientProvider client={client}><BlockDetail block={{ mqtt_job_id: 1, printer_name: 'Press' }} /></QueryClientProvider>)
  expect(await screen.findByText('Printer: Press (deleted)')).toBeVisible()
})
