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
  used_30d_g: 0, daily_use_g: null, rate_days: 0, rate_basis: 'not_enough_history',
  days_left: null, run_out_on: null, roll_g: 1000, buy_rolls: 1,
  first_short_job: { job_id: 8, name: 'Bracket x4', scheduled_start: '2026-12-06T02:30:00Z' },
}

function mount(plan: Partial<DemandPlan>) {
  vi.spyOn(spools, 'demand').mockResolvedValue({
    rows: [], unknown: [], notes: [], rate_window_days: 0, generated_at: '2026-12-01T00:00:00Z',
    farm_timezone: 'America/New_York', includes_orders: true, ...plan,
  })
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}>
    <FilamentDemand orgId={3} audience="viewer" />
  </QueryClientProvider></MemoryRouter>)
}
afterEach(() => { cleanup(); vi.restoreAllMocks() })

function expectedScheduledTime(timeZone?: string) {
  return new Intl.DateTimeFormat(undefined, {
    timeZone, month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
  }).format(new Date('2026-12-06T02:30:00Z')).replace(/\s+/g, ' ')
}

function expectedRunOutDate(date: string) {
  return new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' })
    .format(new Date(date)).replace(/\s+/g, ' ')
}

it('shows amounts, first affected job and missing estimates, and folds sufficient stock', async () => {
  mount({ rows: [short, { ...short, color: 'BLUE', color_name: 'Blue', stock_g: 900, after_g: 560,
    short: false, shortfall_g: 0, below_threshold_after: false, first_short_job: null }],
    unknown: [{ kind: 'job', id: 9, name: 'Gear', reason: 'No filament estimate for this file' }] })
  const table = await screen.findByRole('table', { name: 'Stock needing attention' })
  expect(spools.demand).toHaveBeenCalledWith(3)
  expect(within(table).getByRole('columnheader', { name: 'Owed for orders' })).toHaveAttribute('scope', 'col')
  expect(within(table).getByText(`${short.owed_g.toLocaleString()} g`)).toBeVisible()
  const shortage = `Short by ${short.shortfall_g.toLocaleString()} g. First job affected: Bracket x4`
  expect(screen.getByText(`${shortage}, scheduled ${expectedScheduledTime('America/New_York')}.`)).toBeVisible()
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

it('shows the same scheduled instant on the next calendar day for a UTC farm', async () => {
  mount({ farm_timezone: 'UTC', rows: [short] })
  expect(await screen.findByText(/Bracket x4, scheduled/)).toHaveTextContent(`scheduled ${expectedScheduledTime('UTC')}.`)
})

it('shows the scheduled instant in the browser zone when the farm zone is unknown', async () => {
  mount({ farm_timezone: 'Unknown/Farm', rows: [short] })
  expect(await screen.findByText(/Bracket x4, scheduled/)).toHaveTextContent(`scheduled ${expectedScheduledTime()}.`)
})

it('omits order amounts for a queue-only reader and explains an empty queue', async () => {
  mount({ includes_orders: false, rows: [{ ...short, queued_jobs: 0, queued_g: 0, owed_g: 0,
    owed_plates: 0, demand_g: 0, after_g: 100, short: false, threshold_g: 200, first_short_job: null }] })
  expect(await screen.findByText('Nothing queued')).toBeVisible()
  expect(screen.getByText(`Below the reorder threshold of ${(200).toLocaleString()} g.`)).toBeVisible()
  expect(screen.queryByText('Owed for orders')).toBeNull()
})

it('opens the Demand URL directly without loading the spool list', async () => {
  const list = vi.spyOn(spools, 'list')
  vi.spyOn(spools, 'demand').mockResolvedValue({ rows: [], unknown: [], notes: [],
    generated_at: '2026-12-01T00:00:00Z', farm_timezone: 'UTC', rate_window_days: 0, includes_orders: false })
  render(<MemoryRouter initialEntries={['/spools?view=demand']}><QueryClientProvider client={new QueryClient()}>
    <Spools />
  </QueryClientProvider></MemoryRouter>)
  expect(await screen.findByText('Nothing queued')).toBeVisible()
  expect(screen.getByRole('link', { name: 'Back to spools' })).toHaveAttribute('href', '/spools')
  expect(list).not.toHaveBeenCalled()
})

const historyHint = 'Run-out dates appear after a week of recorded filament use.'

it('shows one history hint below the tables and gives buying advice without a rate', async () => {
  mount({ rows: [short, { ...short, color: 'BLUE', color_name: 'Blue', buy_rolls: 2, roll_g: 750 }] })
  expect(await screen.findByText('Buy 1 x 1 kg roll to stay above the reorder level.')).toBeVisible()
  expect(screen.getByText(`Buy 2 x ${(750).toLocaleString()} g rolls to stay above the reorder level.`)).toBeVisible()
  expect(screen.getAllByText(historyHint)).toHaveLength(1)
  expect(screen.queryByText(/Lasts about/)).toBeNull()
})

it('moves sufficient stock into attention at 14 days and leaves 15 days folded', async () => {
  const row: DemandRow = { ...short, short: false, first_short_job: null, below_threshold_after: false,
    after_g: 1400, buy_rolls: 0, used_30d_g: 3000, daily_use_g: 100, rate_basis: 'last_30_days',
    rate_days: 30, days_left: 14, run_out_on: '2026-12-18' }
  mount({ rows: [row, { ...row, color: 'BLUE', color_name: 'Blue', after_g: 1500, days_left: 15,
    run_out_on: '2026-12-19' }], rate_window_days: 30 })
  const table = await screen.findByRole('table', { name: 'Stock needing attention' })
  expect(within(table).getByText(`Lasts about 14 days at the recent rate (runs out around ${expectedRunOutDate('2026-12-18')}).`)).toBeVisible()
  expect(screen.getByText(/· Blue/)).not.toBeVisible()
  fireEvent.click(screen.getByText('Enough (1)'))
  expect(screen.getByText(/· Blue/)).toBeVisible()
  expect(screen.queryByText(/15 days|Buy |Run-out dates appear/)).toBeNull()
})

it('shows one day and longer forecasts below reorder level and omits the zero-day sentence', async () => {
  const row: DemandRow = { ...short, short: false, threshold_g: 1000, used_30d_g: 300,
    daily_use_g: 10, rate_basis: 'last_30_days', rate_days: 30, after_g: 10, days_left: 1, run_out_on: '2026-12-05' }
  mount({ rows: [row, { ...row, color: 'BLUE', after_g: 600, days_left: 60, run_out_on: '2027-02-02' },
    { ...row, color: 'RED', short: true, after_g: -10, days_left: 0, run_out_on: '2026-12-04' }] })
  expect(await screen.findByText(`Lasts about 1 day at the recent rate (runs out around ${expectedRunOutDate('2026-12-05')}).`)).toBeVisible()
  expect(screen.getByText(`Lasts about 60 days at the recent rate (runs out around ${expectedRunOutDate('2027-02-02')}).`)).toBeVisible()
  expect(screen.queryByText(/Lasts about 0/)).toBeNull()
})

it('explains a zero-day row that is not short', async () => {
  const row: DemandRow = { ...short, short: false, first_short_job: null, below_threshold_after: false,
    threshold_g: 0, buy_rolls: 0, used_30d_g: 300, daily_use_g: 10, rate_basis: 'last_30_days',
    rate_days: 30, after_g: 0, days_left: 0, run_out_on: '2026-12-04' }
  mount({ rows: [row, { ...row, color: 'BLUE', after_g: 5 }], rate_window_days: 30 })
  expect(await screen.findByText('Nothing is left after the queued work.')).toBeVisible()
  expect(screen.getByText('Runs out today at the recent rate.')).toBeVisible()
})
