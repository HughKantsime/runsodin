// Cert-E analytics UI (F10.1-F10.6). Every API response below is a producer wire fixture captured
// from the real backend by tests/test_contracts/test_cert_E_ana_backend.py (fixed clock 2026-10-13T12:00Z).
import React from 'react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithCurrency as render } from '../../test/renderWithCurrency'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Analytics from './Analytics'
import Utilization from './Utilization'
import Calculator from '../orders/Calculator'
import analyticsWire from '../../test-fixtures/cert-E-ana-analytics.json'
import failuresWire from '../../test-fixtures/cert-E-ana-failures.json'
import energyWire from '../../test-fixtures/cert-E-ana-print-jobs-energy.json'
import statsWire from '../../test-fixtures/cert-E-ana-stats-7.json'
import pricingWire from '../../test-fixtures/cert-E-ana-pricing-config.json'
import modelsWire from '../../test-fixtures/cert-E-ana-models.json'

const api = vi.hoisted(() => ({ analytics: vi.fn(), failures: vi.fn(), jobs: vi.fn(), stats: vi.fn(), rate: vi.fn(), config: vi.fn(), save: vi.fn(), models: vi.fn() }))
vi.mock('../../api', () => ({
  analytics: { get: api.analytics, timeAccuracy: vi.fn().mockResolvedValue(null), failures: api.failures },
  stats: { get: api.stats }, printJobs: { list: api.jobs },
  getEnergyRate: api.rate, setEnergyRate: vi.fn(),
  pricingConfig: { get: api.config, update: api.save }, models: { list: api.models },
}))
// Only the browser layout boundary (ResizeObserver sizing) is replaced; charts render real SVG.
vi.mock('recharts', async importOriginal => {
  const actual = await importOriginal<typeof import('recharts')>()
  const R = await import('react')
  return { ...actual, ResponsiveContainer: ({ children, height }: any) => R.cloneElement(children, { width: 800, height: typeof height === 'number' ? height : 300 }) }
})

const clients: QueryClient[] = []
function show(node: React.ReactNode) {
  const c = new QueryClient({ defaultOptions: { queries: { retry: false } } }); clients.push(c)
  return render(<QueryClientProvider client={c}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>)
}
const card = (label: string) => screen.getByText(label, { selector: 'span.uppercase' }).parentElement!.parentElement!
const panel = (title: string) => screen.getByRole('heading', { name: title }).parentElement!.parentElement! as HTMLElement
const ticks = (el: Element) => [...el.querySelectorAll('.recharts-cartesian-axis-tick-value')].map(t => t.textContent)

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(new Date('2026-10-13T12:00:00Z'))
  api.analytics.mockResolvedValue(analyticsWire); api.failures.mockResolvedValue(failuresWire)
  api.jobs.mockResolvedValue(energyWire.rows); api.rate.mockResolvedValue(energyWire.rate)
  api.stats.mockResolvedValue(statsWire); api.config.mockResolvedValue(pricingWire)
  api.save.mockImplementation(async (v: unknown) => v); api.models.mockResolvedValue(modelsWire)
})
afterEach(() => { vi.useRealTimers(); cleanup(); clients.forEach(c => c.clear()); clients.length = 0; vi.clearAllMocks(); vi.restoreAllMocks() })

// ---------- F10.1 Analytics dashboard ----------
test('F10-10.1-01 hero/margin stat cards show producer revenue, cost, margin and completed jobs', async () => {
  show(<Analytics />); await screen.findByRole('heading', { name: 'Fleet Overview' })
  expect(card('Revenue')).toHaveTextContent('EUR 31.00'); expect(card('Revenue')).toHaveTextContent('3 completed jobs')
  expect(card('Total Cost')).toHaveTextContent('EUR 11.00')
  expect(card('Net Margin')).toHaveTextContent('EUR 20.00'); expect(card('Net Margin')).toHaveTextContent('64.5% margin')
})
test('F10-10.1-01 wording: the first (hero) row is Revenue/Pipeline/Average value per hour/Print Hours; cost and margin are a second row', async () => {
  show(<Analytics />); await screen.findByRole('heading', { name: 'Fleet Overview' })
  const rows = [card('Revenue').parentElement!, card('Total Cost').parentElement!]
  expect([...rows[0].querySelectorAll('span.uppercase')].map(s => s.textContent)).toEqual(['Revenue', 'Pipeline', 'Average value per hour', 'Print Hours'])
  expect([...rows[1].querySelectorAll('span.uppercase')].map(s => s.textContent)).toEqual(['Total Cost', 'Net Margin', 'Projected Cost', 'Cost Tracked'])
})
// Fixed (was: reporting.ts analytics.get() dropped the window and /analytics accepted none).
test('F10-10.1-01 the real analytics client forwards the selected range to the backend', async () => {
  const real = await vi.importActual<typeof import('../../api/reporting')>('../../api/reporting')
  const fetchSpy = vi.fn().mockResolvedValue(new Response(JSON.stringify(analyticsWire), { status: 200, headers: { 'Content-Type': 'application/json' } }))
  vi.stubGlobal('fetch', fetchSpy)
  try {
    await (real.analytics.get as (days?: number) => Promise<unknown>)(7)
    expect(String(fetchSpy.mock.calls[0][0])).toContain('days=7')
  } finally { vi.unstubAllGlobals() }
})
// Fixed (was: jobs_by_date carried no revenue/cost, so the chart never rendered bars from real data).
test('F10-10.1-02 cost/revenue time-series renders daily bars from the real producer response', async () => {
  show(<Analytics />); await screen.findByRole('heading', { name: 'Revenue vs Cost' })
  const chart = panel('Revenue vs Cost')
  expect(chart).not.toHaveTextContent('Daily revenue and cost are unavailable.')
  await waitFor(() => expect(chart.querySelectorAll('.recharts-bar-rectangle').length).toBe(4), { timeout: 500 })
})
test('F10-10.1-03 Top Printed Models ranks models by completed job count from the producer', async () => {
  show(<Analytics />); await screen.findByRole('heading', { name: 'Top Printed Models' })
  const ranking = panel('Top Printed Models')
  expect(ranking.textContent).toContain('1Own model2 completed jobs')
  expect(ranking.textContent).toContain('2Shared model1 completed job')
  expect(ranking.textContent!.indexOf('Own model')).toBeLessThan(ranking.textContent!.indexOf('Shared model'))
})
test('F10-10.1-04 Fleet Overview shows producer totals and computed completion rate', async () => {
  show(<Analytics />); await screen.findByRole('heading', { name: 'Fleet Overview' })
  const fleet = panel('Fleet Overview')
  for (const [label, value] of [['Total Jobs', '6'], ['Completed', '3'], ['Pending', '1'], ['Models', '3']]) expect(within(fleet).getByText(label).parentElement).toHaveTextContent(value)
  expect(fleet).toHaveTextContent('50% completion rate')
})

// ---------- F10.5 Failure analytics ----------
test('F10-10.5-01 failure analytics charts success/failure per printer and top failure reasons', async () => {
  show(<Analytics />); await screen.findByRole('heading', { name: 'Completed / Did Not Complete by Printer' })
  const chart = panel('Completed / Did Not Complete by Printer')
  expect(chart).toHaveTextContent('60% fleet success')
  expect(ticks(chart)).toEqual(expect.arrayContaining(['P1S-10', 'P1S-09']))
  const reasons = panel('Top Failure Reasons')
  expect(reasons).toHaveTextContent('spaghetti'); expect(reasons).toHaveTextContent('adhesion')
})
// Claim corrected (2026-10-16): per-model failure rates are shown in the Analytics UI
// (cert-fix-D's "Did Not Complete by Model" table, from the producer's by_model counts).
test('F10-10.5-01 wording: per-model failure rates are rendered on the Analytics page', async () => {
  show(<Analytics />)
  const table = (await screen.findByRole('heading', { name: 'Did Not Complete by Model' })).parentElement!.querySelector('table')!
  const rows = within(table).getAllByRole('row').slice(1).map(row => within(row).getAllByRole('cell').map(cell => cell.textContent))
  // Producer: Shared model 1 completed / 2 failed (success_rate 33.3) -> failure rate 66.7%; Own model 2 / 0 -> 0%.
  expect(rows).toEqual([['Shared model', '1', '22 failed, 0 stopped', '66.7%'], ['Own model', '2', '00 failed, 0 stopped', '0%']])
})

// ---------- F10.4 Energy ----------
test('F10-10.4-02 EnergyWidget counts measured jobs with no outcome answer and totals their stored cost', async () => {
  for (const row of energyWire.rows) {
    expect(row).toMatchObject({ outcome_answer: null, outcome_answer_allowed: false })
  }
  show(<Analytics />); const widget = (await screen.findByRole('heading', { name: 'Energy Consumption' })).parentElement!.parentElement!.parentElement!
  await within(widget).findByRole('button', { name: /EUR 0\.20\/kWh/ })
  expect(within(widget).getByText('Total kWh').previousSibling).toHaveTextContent('0.8')
  expect(within(widget).getByText('Total Cost').previousSibling).toHaveTextContent('EUR 0.15')
  expect(within(widget).getByText('Jobs Tracked').previousSibling).toHaveTextContent('2')
})
// Fixed (was: EnergyWidget grouped by completed_at, a field /print-jobs never returns; it now uses ended_at).
test('F10-10.4-02 EnergyWidget shows a per-day consumption trend from producer rows', async () => {
  show(<Analytics />); const widget = (await screen.findByRole('heading', { name: 'Energy Consumption' })).parentElement!.parentElement!.parentElement!
  await waitFor(() => expect(ticks(widget).filter(t => /^(Oct|Unknown)/.test(t ?? ''))).toEqual(['Oct 11', 'Oct 12']), { timeout: 500 })
})

// ---------- F10.3 Utilization ----------
test('F10-10.3-01 fleet summary: average utilization, total print hours, busiest printer', async () => {
  show(<Utilization />); await screen.findByRole('cell', { name: 'P1S-09' })
  expect(screen.getByText('Avg Utilization').previousSibling).toHaveTextContent('1.8%')
  expect(screen.getByText('Total Print Hours').previousSibling).toHaveTextContent('6h')
  expect(screen.getByText('Jobs Completed').previousSibling).toHaveTextContent('3')
  const busiest = screen.getByText('Busiest Printer').parentElement!
  expect(busiest).toHaveTextContent('P1S-09'); expect(busiest).toHaveTextContent('2.4% utilization in the selected window')
})
test('F10-10.3-02/03 per-printer table and utilization chart from the producer response', async () => {
  show(<Utilization />); await screen.findByRole('cell', { name: 'P1S-09' })
  const cells = (name: string) => within(screen.getByRole('cell', { name }).closest('tr')!).getAllByRole('cell').map(c => c.textContent)
  expect(cells('P1S-09')).toEqual(['P1S-09', '2', '4h', '2.4%', '100%', '2h'])
  expect(cells('P1S-10')).toEqual(['P1S-10', '1', '2h', '1.2%', '50%', '2h'])
  const util = screen.getByRole('heading', { name: 'Utilization by Printer' }).parentElement!
  await waitFor(() => expect(util.querySelectorAll('.recharts-bar-rectangle').length).toBe(2))
  const daily = screen.getByRole('heading', { name: 'Completed and Failed Prints per Day' }).parentElement!
  await waitFor(() => expect(ticks(daily)).toEqual(expect.arrayContaining(['10-11', '10-12'])))
  fireEvent.change(screen.getByRole('combobox'), { target: { value: '7' } })
  await waitFor(() => expect(api.stats).toHaveBeenLastCalledWith(7)); expect(api.jobs).toHaveBeenLastCalledWith({ limit: 500, ended_after: '2026-10-06T12:00:00.000Z' })
})
test('F10-10.3-04 CSV export downloads the per-printer rows', async () => {
  const blobs: Blob[] = []
  vi.spyOn(URL, 'createObjectURL').mockImplementation(b => { blobs.push(b as Blob); return 'blob:cert' })
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  show(<Utilization />); await screen.findByRole('cell', { name: 'P1S-09' })
  fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
  expect(click.mock.instances[0]).toHaveProperty('download', 'utilization-report-2026-10-13.csv')
  expect(blobs[0].type).toBe('text/csv')
  const textOf = await new Promise<string>((ok, bad) => { const r = new FileReader(); r.onload = () => ok(String(r.result)); r.onerror = bad; r.readAsText(blobs[0]) })
  expect(textOf).toBe('Printer,Jobs,Hours,Utilization %,Success Rate %,Failed,Avg Job (hrs),did_not_complete,stopped\nP1S-09,2,4,2.4,100,0,2,0,0\nP1S-10,1,2,1.2,50,1,2,1,0')
})

// ---------- F10.2 Cost calculator ----------
const label = (l: string) => screen.getByText(l, { selector: 'label', exact: true }).parentElement!.querySelector('input')!
const money = (l: string) => screen.getByText(l, { exact: true }).parentElement!
async function calculator() {
  show(<Calculator />); await screen.findByRole('heading', { name: 'Pricing Calculator' })
  await screen.findByRole('option', { name: 'Own model' })
  fireEvent.change(screen.getByRole('combobox'), { target: { value: '101' } })
  await waitFor(() => expect(label('Filament Used')).toHaveValue(100))
}
test('F10-10.2-04 dedicated Calculator page loads saved config and model inputs', async () => {
  await calculator()
  expect(label('Print Time')).toHaveValue(2); expect(label('Quantity')).toHaveValue(2)
  expect(screen.getByRole('heading', { name: 'Final Pricing' })).toBeInTheDocument()
})
// Per-item arithmetic for the 2-up model (100 g and 2 h per bed; config: $200/1000 g, $12/h labour for
// 10+10+10 min, 500 W at $1/kWh, $1000 printer over 1000 h, $3 packaging, $4 other, $500 rent / 100 parts):
//   per-bed quantities divide by 2 units: material 100 g x $0.20 / 2 = $10.00, electricity 0.5 kW x 2 h x $1 / 2 = $0.50,
//   depreciation $1/h x 2 h / 2 = $1.00; per-item costs do not: labour 0.5 h x $12 = $6.00, packaging $3.00, other $4.00,
//   overhead $500 / 100 = $5.00. Base 10 + 6 + 0.5 + 1 + 3 + 4 = $24.50; failure buffer 10% = $2.45; subtotal $31.95.
test('F10-10.2-01 per-model breakdown matches backend /models/{id}/cost components', async () => {
  await calculator()
  for (const [l, v] of [['Material Cost:', 'EUR 10.00'], ['Labor Cost:', 'EUR 6.00'], ['Electricity:', 'EUR 0.50'], ['Printer Depreciation:', 'EUR 1.00'], ['Packaging:', 'EUR 3.00'], ['Failure Buffer (10%):', 'EUR 2.45'], ['Overhead:', 'EUR 5.00'], ['Other Costs:', 'EUR 4.00'], ['Subtotal:', 'EUR 31.95']]) expect(money(l)).toHaveTextContent(v)
})
test('F10-10.2-02 margin from saved config prices the unit and an edited margin is saved', async () => {
  await calculator()
  // Per item: $31.95 x 1.25 = $39.94; at 30%: $31.95 x 1.30 = $41.535 -> $41.54.
  expect(money('Recommended Price (per unit)')).toHaveTextContent('EUR 39.94')
  fireEvent.change(label('Markup'), { target: { value: '30' } })
  expect(money('Recommended Price (per unit)')).toHaveTextContent('EUR 41.54')
  fireEvent.click(screen.getByRole('button', { name: 'Save Config' }))
  await waitFor(() => expect(api.save).toHaveBeenCalledWith(expect.objectContaining({ default_margin: 30 }), expect.anything()))
})
test('F10-10.2-03 bulk quantity multiplies the per-unit price', async () => {
  await calculator(); fireEvent.change(label('Quantity'), { target: { value: '3' } })
  // 3 x $39.9375 = $119.8125 -> $119.81
  expect(money('Total for 3 units')).toHaveTextContent('EUR 119.81')
})
// Fixed (was: Calculator priced a whole 2-up bed as one unit, so 'Total for 2 units' double-counted 111.50 vs 55.75).
test('F10-10.2-03 per-unit price of a multi-unit bed divides only the per-bed costs', async () => {
  await calculator()
  expect(label('Units per Bed')).toHaveValue(2)
  // 2 x $39.9375 = $79.875 -> $79.88 (not the old double-count $111.50, nor the bed price halved $55.75 / 2).
  expect(money('Total for 2 units')).toHaveTextContent('EUR 79.88')
  // A single-unit bed: material $20, electricity $1, depreciation $2; base $36, failure $3.60, subtotal $44.60 x 1.25.
  fireEvent.change(label('Units per Bed'), { target: { value: '1' } })
  expect(money('Recommended Price (per unit)')).toHaveTextContent('EUR 55.75')
})

// Review L3: unpriced/uncosted jobs make totals Unknown (never $0.00); the pipeline is the current queue.
test('F10-10.1-01 unpriced and uncosted jobs show Unknown with their counts', async () => {
  const s = (analyticsWire as any).summary
  api.analytics.mockResolvedValue({ ...analyticsWire, summary: { ...s, total_revenue: null, total_cost: null, total_margin: null,
    margin_percent: null, projected_cost: null, jobs_unpriced: 1, jobs_uncosted: 2, pending_unpriced: 0, pending_uncosted: 1 } })
  show(<Analytics />); await screen.findByRole('heading', { name: 'Fleet Overview' })
  expect(card('Revenue')).toHaveTextContent('Unknown'); expect(card('Revenue')).toHaveTextContent('1 unpriced')
  expect(card('Total Cost')).toHaveTextContent('Unknown'); expect(card('Total Cost')).toHaveTextContent('2 jobs without a cost estimate')
  expect(card('Net Margin')).toHaveTextContent('margin unknown')
  expect(card('Pipeline')).toHaveTextContent('1 pending jobs in the current queue')
  for (const label of ['Revenue', 'Total Cost', 'Net Margin']) expect(card(label)).not.toHaveTextContent('EUR 0.00')
})

test('fleet totals include a deleted printer without adding it to the printer table', async () => {
  api.stats.mockResolvedValue({ ...statsWire, printer_stats: [] })
  show(<Utilization />)
  expect((await screen.findByText('Jobs Completed')).previousSibling).toHaveTextContent('3')
  expect(screen.getByText('Total Print Hours').previousSibling).toHaveTextContent('6h')
  expect(screen.getByText('Success Rate').previousSibling).toHaveTextContent('75.0%')
  for (const printer of statsWire.printer_stats) {
    expect(screen.queryByRole('cell', { name: printer.name })).not.toBeInTheDocument()
  }
})
