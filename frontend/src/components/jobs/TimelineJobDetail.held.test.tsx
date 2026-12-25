import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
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

it.each([22, null])('shows an unverified name match until access is lost (model %s)', async model_id => {
  const job = { id: 1, display_name: 'Bracket', status: 'completed' }
  api.get.mockResolvedValue({ ...job, name_match: { file_id: 7, file_name: 'Part.3mf', model_id, model_name: model_id ? 'Part' : null } })
  const client = new QueryClient()
  render(<MemoryRouter><QueryClientProvider client={client}><BlockDetail block={{ job_id: 1 }} /></QueryClientProvider></MemoryRouter>)
  const line = await screen.findByText(/ODIN did not see/)
  expect(line).toHaveTextContent('Matched to Part.3mf by name. ODIN did not see the file that printed.')
  const link = screen.queryByRole('link', { name: 'Part.3mf' })
  if (model_id) expect(link).toHaveAttribute('href', '/models?model=22')
  else expect(link).toBeNull()
  client.setQueryData(['job', 1], { ...job, name_match: null })
  await waitFor(() => expect(line).not.toBeInTheDocument())
  expect(screen.queryByText('Part.3mf')).toBeNull()
})
