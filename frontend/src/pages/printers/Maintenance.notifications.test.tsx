// Maintenance page: back-dated service date, implicit default task, failure rate.
import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import Maintenance from './Maintenance'

vi.mock('../../api', async () => {
  const real = await vi.importActual<typeof import('../../api/printers')>('../../api/printers')
  return { maintenance: real.maintenance, fetchAPI: vi.fn().mockResolvedValue({}) }
})
vi.mock('../../permissions', () => ({ canDo: () => true, clearSensitiveBrowserState: vi.fn() }))
vi.mock('react-hot-toast', () => ({ default: { success: vi.fn(), error: vi.fn() } }))

const ymd = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const daysFromToday = (n: number) => { const d = new Date(); d.setDate(d.getDate() + n); return ymd(d) }

const status = [{
  printer_id: 9, printer_name: 'P1S-09', printer_model: 'Bambu Lab P1S',
  total_print_hours: 2100, total_print_count: 80, prints_since_maintenance: 3, hours_since_maintenance: 12,
  overall_status: 'overdue',
  failure_rate: {
    last_30_days: { completed: 3, failed: 1, stopped: 2, did_not_complete: 3, rate_percent: 50 },
    last_90_days: { completed: 3, failed: 3, stopped: 3, did_not_complete: 6, rate_percent: 66.7 },
  },
  tasks: [{
    task_id: null, task_name: 'General service', is_default: true, description: null,
    interval_print_hours: 2000, display_interval_print_hours: 2000, interval_days: null, hours_since_service: 2100, days_since_service: 400,
    last_serviced: null, last_by: null, status: 'overdue', progress_percent: 105,
    next_due_print_hours: 2000, hours_until_due: -100, next_due_date: null,
  }],
}]

const transport = vi.fn()
const clients: QueryClient[] = []
const posted: any[] = []
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })

beforeEach(() => {
  vi.clearAllMocks(); posted.length = 0
  vi.stubGlobal('fetch', transport)
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
  transport.mockImplementation(async (url: string, init?: RequestInit) => {
    if (url === '/api/maintenance/status') return json(status)
    if (url === '/api/maintenance/logs' && init?.method === 'POST') { posted.push(JSON.parse(String(init.body))); return json({ id: 1, message: 'Maintenance logged', print_hours_at_service: 2100 }) }
    if (url.startsWith('/api/maintenance/logs')) return json([])
    if (url === '/api/maintenance/tasks') return json([])
    throw new Error('unexpected ' + url)
  })
})
afterEach(() => { delete document.documentElement.dataset.themeFamily; cleanup(); clients.forEach(c => c.clear()); clients.length = 0; vi.unstubAllGlobals() })

function renderPage() {
  const c = new QueryClient({ defaultOptions: { queries: { retry: false } } }); clients.push(c)
  render(<QueryClientProvider client={c}><MemoryRouter><Maintenance /></MemoryRouter></QueryClientProvider>)
}

async function openLogModal() {
  fireEvent.click(await screen.findByRole('button', { name: 'Log Service' }))
  const heading = await screen.findByRole('heading', { name: 'Log Maintenance' })
  return heading.closest('div.bg-\\[var\\(--brand-card-bg\\)\\]') as HTMLElement
}

describe('implicit default task and failure rate', () => {
  it('shows the default task with a "default" badge and the 30/90 day failure rate', async () => {
    renderPage()
    expect(await screen.findByText('General service')).toBeInTheDocument()
    expect(screen.getByText('default')).toBeInTheDocument()
    expect(screen.getByText('Last 90 days: 6 of 9 did not complete (66.7%) (3 failed, 3 stopped)')).toBeInTheDocument()
  })

  it('says "no prints" for a window without completed or failed prints', async () => {
    const empty = { completed: 0, failed: 0, stopped: 0, did_not_complete: 0, rate_percent: null }
    transport.mockImplementation(async (url: string) => {
      if (url === '/api/maintenance/status') return json([{ ...status[0], failure_rate: { last_30_days: empty, last_90_days: empty } }])
      return json([])
    })
    renderPage()
    expect(await screen.findByText('Last 30 days: no finished prints')).toBeVisible()
    expect(screen.getByText('Last 90 days: no finished prints')).toBeVisible()
  })
})

describe('log form date', () => {
  it('defaults to today and then sends no performed_at (the server stamps now)', async () => {
    renderPage()
    const modal = await openLogModal()
    const date = within(modal).getByLabelText('Date performed') as HTMLInputElement
    expect(date.value).toBe(ymd(new Date()))
    fireEvent.click(within(modal).getByRole('button', { name: 'Log Service' }))
    await waitFor(() => expect(posted).toEqual([
      { printer_id: 9, task_id: null, task_name: 'General service', performed_by: null, cost: 0, downtime_minutes: 0, notes: null },
    ]))
  })

  it('sends a past date as performed_at', async () => {
    renderPage()
    const modal = await openLogModal()
    const past = daysFromToday(-3)
    fireEvent.change(within(modal).getByLabelText('Date performed'), { target: { value: past } })
    fireEvent.click(within(modal).getByRole('button', { name: 'Log Service' }))
    await waitFor(() => expect(posted).toHaveLength(1))
    // Noon local time on that day, sent with its offset (never a bare date read as UTC midnight).
    const [y, m, d] = past.split('-').map(Number)
    expect(posted[0].performed_at).toBe(new Date(y, m - 1, d, 12, 0, 0).toISOString())
  })

  it('refuses a future date and a date before 2020', async () => {
    renderPage()
    const modal = await openLogModal()
    const date = within(modal).getByLabelText('Date performed')
    const submit = within(modal).getByRole('button', { name: 'Log Service' })
    fireEvent.change(date, { target: { value: daysFromToday(1) } })
    expect(submit).toBeDisabled()
    fireEvent.change(date, { target: { value: '2019-12-31' } })
    expect(submit).toBeDisabled()
    fireEvent.change(date, { target: { value: '2020-01-01' } })
    expect(submit).not.toBeDisabled()
    expect(posted).toEqual([])
  })
})

it.each(['classic', 'foundry'])('keeps the combined count and split visible at phone width in %s', async family => {
  document.documentElement.dataset.themeFamily = family
  vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
  renderPage()
  const summary = await screen.findByText(/30 days: 3 of 6 did not complete/)
  expect(summary.className).not.toMatch(/hidden/)
  expect(summary.closest('[data-layout]')).toHaveAttribute('data-layout', 'stacked')
})

it.each([[4, 1, true], [3, 1, false], [10, 0, false]])('marks a high 30-day rate only with enough prints (%i completed, %i stopped)', async (completed, stopped, high) => {
  const counts = { completed, stopped, failed: 0, did_not_complete: stopped, rate_percent: 100 * Number(stopped) / (Number(completed) + Number(stopped)) }
  transport.mockImplementation(async (url: string) => json(url === '/api/maintenance/status'
    ? [{ ...status[0], failure_rate: { last_30_days: counts, last_90_days: counts } }] : []))
  renderPage()
  await screen.findByText(/Last 30 days:/)
  expect(screen.queryAllByText('High')).toHaveLength(high ? 1 : 0)
  expect(screen.getAllByText(/The rate counts failed and stopped/)).toHaveLength(1)
})

describe('maintenance task targets', () => {
  const printers = [
    { ...status[0], printer_id: 3, printer_name: 'Bay 3', printer_model: ' A1 ' },
    { ...status[0], printer_id: 7, printer_name: 'Bay 7', printer_model: 'a1' },
    { ...status[0], printer_id: 8, printer_name: 'Bay 8', printer_model: 'A1 mini' },
  ]
  async function openTemplates(tasks: object[] = []) {
    transport.mockImplementation(async (url: string, init?: RequestInit) => {
      if (init?.method === 'POST' || init?.method === 'PATCH') {
        posted.push(JSON.parse(String(init.body)))
        return json({ id: 1 })
      }
      return json(url.endsWith('/status') ? printers : url.endsWith('/tasks') ? tasks : [])
    })
    renderPage()
    fireEvent.click(await screen.findByText('Task Templates'))
  }
  it.each(['classic', 'foundry', 'fjord'].flatMap(family => [390, 1280].map(width => ({ family, width }))))(
    'saves print and filament intervals in $family at $width px', async ({ family, width }) => {
      vi.stubGlobal('matchMedia', (q: string) => ({ matches: width < 640 && q === '(max-width: 639px)',
        addEventListener: vi.fn(), removeEventListener: vi.fn() }))
      document.documentElement.dataset.themeFamily = family
      await openTemplates()
      fireEvent.click(await screen.findByRole('button', { name: 'Add Task' }))
      fireEvent.change(screen.getByPlaceholderText('e.g. Nozzle Change'), { target: { value: 'Service' } })
      fireEvent.change(screen.getByLabelText('Every N prints'), { target: { value: '500' } })
      fireEvent.change(screen.getByLabelText('Every N grams of filament'), { target: { value: '750.5' } })
      fireEvent.click(screen.getByRole('button', { name: 'Create Task' }))
      await waitFor(() => expect(posted[0]).toMatchObject({ interval_print_count: 500, interval_filament_g: 750.5 }))
    })
  it.each(['Chosen models', 'Chosen printers'])('requires a selection and saves %s', async choice => {
    await openTemplates()
    fireEvent.click(await screen.findByRole('button', { name: 'Add Task' }))
    fireEvent.change(screen.getByPlaceholderText('e.g. Nozzle Change'), { target: { value: 'Clean rails' } })
    expect(screen.getByRole('radio', { name: 'All printers' })).toBeChecked()
    expect(screen.getAllByRole('radio')).toHaveLength(3)
    fireEvent.click(screen.getByRole('radio', { name: choice }))
    fireEvent.click(screen.getByRole('button', { name: 'Create Task' }))
    expect(screen.getByRole('alert')).toHaveTextContent(/Choose at least one/)
    expect(posted).toEqual([])
    const models = choice === 'Chosen models'
    expect(screen.getAllByRole('checkbox')).toHaveLength(models ? 2 : 3)
    const box = screen.getByRole('checkbox', { name: models ? /^a1$/i : /Bay 3.*A1/ })
    fireEvent.click(box)
    fireEvent.click(screen.getByRole('button', { name: 'Create Task' }))
    await waitFor(() => expect(posted).toHaveLength(1))
    expect(posted[0].applies_to).toBe(models ? 'models' : 'printers')
    expect(posted[0].applies_to_values).toEqual(models ? [expect.stringMatching(/^a1$/i)] : [3])
  })

  it('shows server counts, chosen names, and empty matches in the table', async () => {
    await openTemplates([
      { id: 1, name: 'One', applies_to: 'all', applies_to_summary: { count: 3 } },
      { id: 2, name: 'Two', applies_to: 'models', applies_to_values: ['A1', 'P1S'], applies_to_summary: { count: 0 } },
      { id: 3, name: 'Three', applies_to: 'printers', applies_to_values: [3, 7], applies_to_summary: { count: 2, printer_names: ['Bay 3', 'Bay 7'] } },
    ])
    for (const label of ['All printers · 3 printers', 'Models: A1, P1S · no printers', 'Printers: Bay 3, Bay 7 · 2 printers']) {
      expect((await screen.findAllByText(label)).length).toBeGreaterThan(0)
    }
  })

  it('shows hidden printers and lets the editor remove the last visible selection', async () => {
    await openTemplates([{ id: 1, name: 'Rails', applies_to: 'printers', applies_to_values: [3],
      applies_to_summary: { count: 1, printer_names: ['Bay 3'], hidden_printer_count: 2 } }])
    expect(await screen.findAllByText(/Printers: Bay 3.*\+ 2 not visible to you/)).not.toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: 'Edit task' }))
    const targets = screen.getByRole('group', { name: 'Applies To' })
    expect(within(targets).getByText(/\+ 2 not visible to you/)).toBeVisible()
    for (const radio of within(targets).getAllByRole('radio')) expect(radio).toBeDisabled()
    const box = within(targets).getByRole('checkbox', { name: /Bay 3/ })
    expect(box).toBeEnabled()
    fireEvent.click(box)
    fireEvent.click(screen.getByRole('button', { name: 'Update Task' }))
    await waitFor(() => expect(posted[0]).toMatchObject({ applies_to: 'printers', applies_to_values: [] }))
  })

  it('saves a description edit when the printer selection is already empty', async () => {
    await openTemplates([{ id: 1, name: 'Rails', applies_to: 'printers', applies_to_values: [],
      applies_to_summary: { count: 0, printer_names: [] } }])
    fireEvent.click(await screen.findByRole('button', { name: 'Edit task' }))
    fireEvent.change(screen.getByPlaceholderText('What this maintenance involves'), { target: { value: 'Lubricate' } })
    fireEvent.click(screen.getByRole('button', { name: 'Update Task' }))
    await waitFor(() => expect(posted[0]).toMatchObject({ description: 'Lubricate' }))
    for (const field of ['applies_to', 'applies_to_values', 'printer_model_filter']) {
      expect(posted[0]).not.toHaveProperty(field)
    }
  })

  it('renders and edits an inactive printer target when the summary is missing', async () => {
    await openTemplates([{ id: 1, name: 'Rails', applies_to: 'printers', applies_to_values: [42] }])
    expect(await screen.findAllByText('Printers: no printers')).not.toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: 'Edit task' }))
    expect(screen.getByRole('checkbox', { name: 'Printer 42' })).toBeChecked()
  })

  it('keeps the legacy rule on edit and replaces it only when a choice is made', async () => {
    await openTemplates([{ id: 1, name: 'Legacy', printer_model_filter: 'X1', applies_to: null,
      applies_to_summary: { count: 1, printer_names: ['Bay 9'] } }])
    expect((await screen.findAllByText('Model contains X1 · 1 printer')).length).toBeGreaterThan(0)
    const edit = () => fireEvent.click(screen.getByRole('button', { name: 'Edit task' }))
    edit()
    expect(screen.getByText('Model name contains: X1')).toBeVisible()
    expect(screen.getByText('Bay 9')).toBeVisible()
    expect(screen.getAllByRole('radio').every(r => !(r as HTMLInputElement).checked)).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'Update Task' }))
    await waitFor(() => expect(posted).toHaveLength(1))
    expect(posted[0]).not.toHaveProperty('applies_to')
    expect(posted[0]).not.toHaveProperty('printer_model_filter')
    await screen.findByRole('button', { name: 'Edit task' })
    edit()
    fireEvent.click(screen.getByRole('radio', { name: 'All printers' }))
    fireEvent.click(screen.getByRole('button', { name: 'Update Task' }))
    await waitFor(() => expect(posted[1]).toMatchObject({ applies_to: 'all', applies_to_values: null }))
  })
})

it('shows the interval that made a task overdue and explains a missing service reading', async () => {
  const task = { ...status[0].tasks[0], interval_print_count: 500, prints_since_service: 512,
    interval_filament_g: 1000, display_interval_filament_g: 1000, filament_g_since_service: null, due_detail: '512 of 500 prints' }
  transport.mockImplementation(async (url: string) => json(url.endsWith('/status') ? [{ ...status[0], tasks: [task] }] : []))
  renderPage()
  expect(await screen.findByText('Overdue · 512 of 500 prints')).toBeVisible()
  expect(screen.getByText(/1000 g of filament · counting starts at the next service/)).toBeVisible()
})

it('shows fractional usage in whole grams and hours to one decimal', async () => {
  const task = { ...status[0].tasks[0], interval_print_hours: 10, display_interval_print_hours: 10, hours_since_service: 12.8,
    interval_filament_g: 1, display_interval_filament_g: 1, filament_g_since_service: 0.1 + 0.2, display_filament_g_since_service: 0 }
  transport.mockImplementation(async (url: string) => json(url.endsWith('/status') ? [{ ...status[0], tasks: [task] }] : []))
  renderPage()
  expect(await screen.findByText('0 / 1 g of filament')).toBeVisible()
  expect(screen.getByText('12.8h / 10h')).toBeVisible()
})

it.each([
  { interval: { interval_print_count: 50, prints_since_service: 20 }, label: '20 / 50 prints' },
  { interval: { interval_print_count: 50, prints_since_service: null }, label: 'Unknown · Every 50 prints · counting starts at the next service' },
  { interval: { interval_filament_g: 100, display_interval_filament_g: 100, filament_g_since_service: 40, display_filament_g_since_service: 40 }, label: '40 / 100 g of filament' },
])('shows $label for a task with one interval', async ({ interval, label }) => {
  const task = { ...status[0].tasks[0], interval_print_hours: null, next_due_print_hours: null, ...interval }
  transport.mockImplementation(async (url: string) => json(url.endsWith('/status') ? [{ ...status[0], tasks: [task] }] : []))
  renderPage()
  expect(await screen.findByText(label)).toBeVisible()
  expect(screen.queryByText(/Next due:/)).toBeNull()
})

it('uses the display values from the service in the status and template list', async () => {
  const task = { ...status[0].tasks[0], id: 1, name: 'Plate', interval_print_hours: 0.15,
    display_interval_print_hours: 0.3, hours_since_service: 0.2, interval_filament_g: 1.5,
    display_interval_filament_g: 3, filament_g_since_service: 2.5, display_filament_g_since_service: 4 }
  transport.mockImplementation(async (url: string) => json(url.endsWith('/status') ? [{ ...status[0], tasks: [task] }]
    : url.endsWith('/tasks') ? [task] : []))
  renderPage()
  expect(await screen.findByText('0.2h / 0.3h')).toBeVisible()
  expect(screen.getByText('4 / 3 g of filament')).toBeVisible()
  fireEvent.click(screen.getByText('Task Templates'))
  expect(await screen.findByText(/0.3 print hours.*3 g of filament/)).toBeVisible()
})
