import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { spools, type DemandPlan, type DemandRow } from '../../api/inventory'
import FilamentDemand from './FilamentDemand'
import Spools from '../../pages/inventory/Spools'

const short: DemandRow = {
  material: 'PLA_CF', color: 'BLACK', color_name: 'Black', stock_g: 100, queued_g: 300, queued_jobs: 1,
  owed_g: 40, owed_plates: 1, demand_g: 340, after_g: -240, short: true, shortfall_g: 240,
  threshold_g: 0, below_threshold_after: true,
  first_short_job: { job_id: 8, name: 'Bracket x4', scheduled_start: '2026-12-06T12:00:00Z' },
}

function mount(plan: Partial<DemandPlan>) {
  vi.spyOn(spools, 'demand').mockResolvedValue({
    rows: [], unknown: [], notes: [], generated_at: '2026-12-01T00:00:00Z', includes_orders: true, ...plan,
  })
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}>
    <FilamentDemand orgId={3} audience="viewer" />
  </QueryClientProvider></MemoryRouter>)
}
afterEach(() => { cleanup(); vi.restoreAllMocks() })

it('shows amounts, first affected job and missing estimates, and folds sufficient stock', async () => {
  mount({ rows: [short, { ...short, color: 'BLUE', color_name: 'Blue', stock_g: 900, after_g: 560,
    short: false, shortfall_g: 0, below_threshold_after: false, first_short_job: null }],
    unknown: [{ kind: 'job', id: 9, name: 'Gear', reason: 'No filament estimate for this file' }] })
  const table = await screen.findByRole('table', { name: 'Stock needing attention' })
  expect(spools.demand).toHaveBeenCalledWith(3)
  expect(within(table).getByRole('columnheader', { name: 'Owed for orders' })).toHaveAttribute('scope', 'col')
  expect(within(table).getByText('40 g')).toBeVisible()
  expect(screen.getByText('Short by 240 g. First job affected: Bracket x4, scheduled Dec 6.')).toBeVisible()
  expect(screen.getByText('Gear — No filament estimate for this file')).toBeVisible()
  expect(screen.queryByText('Nothing queued')).toBeNull()
  expect(screen.getByText(/· Blue/)).not.toBeVisible()
  fireEvent.click(screen.getByText('Enough (1)'))
  expect(screen.getByText(/· Blue/)).toBeVisible()
})

it('shows the order number and reason when the order cannot be estimated', async () => {
  mount({ unknown: [{ kind: 'order', id: 12, name: 'Order #B12', reason: 'A required model is missing or you cannot view it.' }] })
  expect(await screen.findByText('Order #B12 — A required model is missing or you cannot view it.')).toBeVisible()
})

it('omits order amounts for a queue-only reader and explains an empty queue', async () => {
  mount({ includes_orders: false, rows: [{ ...short, queued_jobs: 0, queued_g: 0, owed_g: 0,
    owed_plates: 0, demand_g: 0, after_g: 100, short: false, threshold_g: 200, first_short_job: null }] })
  expect(await screen.findByText('Nothing queued')).toBeVisible()
  expect(screen.getByText('Below the reorder threshold of 200 g.')).toBeVisible()
  expect(screen.queryByText('Owed for orders')).toBeNull()
})

it('opens the Demand URL directly without loading the spool list', async () => {
  const list = vi.spyOn(spools, 'list')
  vi.spyOn(spools, 'demand').mockResolvedValue({ rows: [], unknown: [], notes: [],
    generated_at: '2026-12-01T00:00:00Z', includes_orders: false })
  render(<MemoryRouter initialEntries={['/spools?view=demand']}><QueryClientProvider client={new QueryClient()}>
    <Spools />
  </QueryClientProvider></MemoryRouter>)
  expect(await screen.findByText('Nothing queued')).toBeVisible()
  expect(screen.getByRole('link', { name: 'Back to spools' })).toHaveAttribute('href', '/spools')
  expect(list).not.toHaveBeenCalled()
})
