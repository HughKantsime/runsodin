import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import SettleQueue from './SettleQueue'
import FilamentAccounting from './FilamentSettlement'
import { I18nProvider } from '../../contexts/I18nContext'
import { loadLocale } from '../../i18n/translate'
import type { Archive } from '../../types'
import { printPreview, queuePrint } from '../../test/settlementQueueFixture'

const permissions = vi.hoisted(() => ({ writable: true }))
vi.mock('../../permissions', () => ({ canDo: (key: string) => permissions.writable && key === 'archives.settle_filament', clearSensitiveBrowserState: vi.fn() }))
const fetcher = vi.fn()
const response = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const posts = () => fetcher.mock.calls.filter(([, options]) => options.method === 'POST')
const button = (name: string) => screen.getByRole('button', { name })
let rows: ReturnType<typeof queuePrint>[]
let refusal: boolean
let pageSize: number
let firstPreview: ReturnType<typeof printPreview>

beforeEach(() => {
  permissions.writable = true
  rows = [queuePrint(1), queuePrint(2), queuePrint(3)]
  refusal = false
  pageSize = 25
  firstPreview = printPreview(1)
  fetcher.mockReset().mockImplementation(async (url: string, options: RequestInit) => {
    if (url.startsWith('/api/archives/settlement-queue?')) {
      const after = new URLSearchParams(url.split('?')[1]).get('after')
      const start = after ? rows.findIndex(row => `${row.completed_at},${row.archive_id}` === after) + 1 : 0
      const page = rows.slice(start, start + pageSize)
      const last = page[page.length - 1]
      return response({ rows: page, total: after ? undefined : rows.length,
        next_after: start + pageSize < rows.length ? `${last.completed_at},${last.archive_id}` : null })
    }
    const preview = url.match(/^\/api\/archives\/(\d+)\/filament-settlement\?/)
    if (preview) return response(preview[1] === '1' ? firstPreview : printPreview(Number(preview[1])))
    if (url.startsWith('/api/spools?')) return response([{ id: 17 }, { id: 18 }])
    if (options.method === 'POST') {
      if (refusal) return response({ detail: { code: 'busy', message: 'Refresh and try again.' } }, 409)
      rows = rows.filter(row => url !== `/api/archives/${row.archive_id}/settle-filament`)
      return response({ deductions: [] })
    }
    throw new Error(url)
  })
  vi.stubGlobal('fetch', fetcher)
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); localStorage.removeItem('odin-locale') })

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter><SettleQueue /></MemoryRouter></QueryClientProvider>)
  return client
}

async function ready() {
  await screen.findByRole('heading', { name: 'Bracket 1' })
  await waitFor(() => expect(button('Settle')).toBeEnabled())
}

const causeCases = [
  { text: 'not_finished_no_amount', title: 'Der Druck wurde nicht abgeschlossen und der Drucker hat keinen Verbrauch gemeldet',
    next: 'Geben Sie den Verbrauch in Gramm ein und wählen Sie „Abrechnen“' },
  { text: 'future_cause', title: 'Check the amount', next: 'Review the spool.' },
  { text: undefined, title: 'Check the amount', next: 'Review the spool.' },
]

async function renderGerman(content: React.ReactNode) {
  await loadLocale('de')
  localStorage.setItem('odin-locale', 'de')
  render(<I18nProvider localOnly><QueryClientProvider client={new QueryClient()}>
    <MemoryRouter>{content}</MemoryRouter>
  </QueryClientProvider></I18nProvider>)
}

test.each(causeCases)('German queue list and detail show the cause for $text', async ({ text, title, next }) => {
  rows = [queuePrint(1)]
  rows[0].cause.text = text
  await renderGerman(<SettleQueue />)
  const detail = within(await screen.findByRole('article'))
  expect(within(screen.getByRole('complementary')).getByText(title)).toBeInTheDocument()
  expect(detail.getByText(title)).toBeVisible()
  expect(detail.getByText(next)).toBeVisible()
})

test.each(causeCases)('German archive panel and settlement dialog show the cause for $text', async ({ text, title, next }) => {
  firstPreview.cause.text = text
  const archive = { id: 1, accounting_state: 'unresolved', settleable: true, accounting_cause: firstPreview.cause } as Archive
  await renderGerman(<FilamentAccounting archive={archive} />)
  expect(screen.getByText(title)).toBeVisible()
  expect(screen.getByText(next)).toBeVisible()
  fireEvent.click(button('Filament abrechnen'))
  const dialog = within(await screen.findByRole('dialog'))
  expect(await dialog.findByText(title)).toBeVisible()
  expect(dialog.getByText(next)).toBeVisible()
})

test('one click posts only the chosen print, refreshes the queue and focuses the next heading', async () => {
  const client = mount()
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  await ready()
  expect(screen.getByText('Short by 10 g')).toBeVisible()
  expect(screen.queryByText(/settle all/i)).toBeNull()
  expect(screen.queryByRole('checkbox')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: /Bracket 2/ }))
  await waitFor(() => expect(button('Settle')).toBeEnabled())
  expect(fireEvent.keyDown(button('Settle'), { key: 'Enter', repeat: true })).toBe(false)
  fireEvent.click(button('Settle'))
  await waitFor(() => expect(screen.getByRole('heading', { name: 'Bracket 3' })).toHaveFocus())
  expect(posts()).toHaveLength(1)
  expect(posts()[0][0]).toBe('/api/archives/2/settle-filament')
  expect(JSON.parse(posts()[0][1].body).entries).toEqual([{ spool_id: 17, grams: 40 }])
  for (const key of ['archives', 'archive-accounting-summary', 'settlement-spools', 'settlement-queue'])
    expect(invalidate).toHaveBeenCalledWith({ queryKey: [key] })
  expect(fetcher.mock.calls.filter(([url]) => url.includes('settlement-queue'))).toHaveLength(2)
})

test.each([true, false])('any later balance defaults to no deduction, explicit override %s', async deduct => {
  rows[0].lines.push({ ...rows[0].lines[0], spool_id: 18, slot_number: 2 })
  firstPreview.suggested.push({ ...firstPreview.suggested[0], spool_id: 18, slot_number: 2 })
  firstPreview.balance_set_after_print = [{ spool_id: 17, how: 'edited', at: null }]
  mount()
  await waitFor(() => expect(screen.getByLabelText('Deduction')).toHaveValue('balance_already_updated'))
  expect(screen.queryByRole('checkbox')).toBeNull()
  if (deduct) {
    fireEvent.change(screen.getByLabelText('Deduction'), { target: { value: '' } })
    expect(button('Settle')).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Deduct anyway from spool 17' }))
  }
  const submit = button(deduct ? 'Settle' : 'No deduction')
  await waitFor(() => expect(submit).toBeEnabled())
  fireEvent.click(submit)
  await waitFor(() => expect(screen.getByRole('heading', { name: 'Bracket 2' })).toHaveFocus())
  expect(posts()).toHaveLength(1)
  expect(JSON.parse(posts()[0][1].body)).toMatchObject({
    no_deduction: deduct ? null : 'balance_already_updated', deduct_despite_later_balance: deduct ? [17] : [],
    entries: deduct ? [{ spool_id: 17, grams: 40 }, { spool_id: 18, grams: 40 }] : [],
  })
})

test('reselecting a cached print uses its latest balance check', async () => {
  const client = mount()
  await ready()
  client.setQueryDefaults(['filament-settlement'], { staleTime: 30000 })
  fireEvent.click(screen.getByRole('button', { name: /Bracket 2/ }))
  await waitFor(() => expect(button('Settle')).toBeEnabled())
  firstPreview.balance_set_after_print = [{ spool_id: 17, how: 'edited', at: null }]
  fireEvent.click(screen.getByRole('button', { name: /Bracket 1/ }))
  await waitFor(() => expect(screen.getByLabelText('Deduction')).toHaveValue('balance_already_updated'))
  expect(posts()).toHaveLength(0)
})

test('a failed refresh of a cached print shows the error, then the fresh default after retry', async () => {
  const client = mount()
  await ready()
  client.setQueryDefaults(['filament-settlement'], { staleTime: 30000 })
  fireEvent.click(screen.getByRole('button', { name: /Bracket 2/ }))
  await waitFor(() => expect(button('Settle')).toBeEnabled())
  firstPreview.balance_set_after_print = [{ spool_id: 17, how: 'edited', at: null }]
  const usual = fetcher.getMockImplementation()!
  let failed = false
  fetcher.mockImplementation(async (url: string, options: RequestInit) => {
    if (!failed && /^\/api\/archives\/1\/filament-settlement\?/.test(url)) {
      failed = true
      return response({ detail: 'down' }, 500)
    }
    return usual(url, options)
  })
  fireEvent.click(screen.getByRole('button', { name: /Bracket 1/ }))
  fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
  await waitFor(() => expect(screen.getByLabelText('Deduction')).toHaveValue('balance_already_updated'))
  expect(posts()).toHaveLength(0)
})

test('skip only loads the newly selected form and is forgotten after remount', async () => {
  mount(); await ready()
  fetcher.mockClear()
  fireEvent.click(button('Skip'))
  await waitFor(() => expect(screen.getByRole('heading', { name: 'Bracket 2' })).toHaveFocus())
  expect(screen.queryByText('Bracket 1')).toBeNull()
  await waitFor(() => expect(button('Settle')).toBeEnabled())
  expect(posts()).toHaveLength(0)
  expect(fetcher.mock.calls.every(([url]) => url.startsWith('/api/archives/2/filament-settlement?') || url.startsWith('/api/spools?'))).toBe(true)
  cleanup(); mount(); await ready()
})

test('refusal shows the exact code and message without retry or advance', async () => {
  refusal = true
  vi.spyOn(console, 'error').mockImplementation(() => {})
  mount(); await ready()
  fireEvent.click(button('Settle'))
  expect(await screen.findByRole('alert')).toHaveTextContent('busy · Refresh and try again.')
  expect(screen.getByRole('button', { name: /Bracket 1/ })).toHaveAttribute('aria-pressed', 'true')
  expect(posts()).toHaveLength(1)
})

test('the queue displays unknown slots but only the preview supplies form entries', async () => {
  rows[0].lines.push({ ...rows[0].lines[0], slot_number: 2, spool_id: null, spool_label: null,
    spool_link: 'not_known' })
  mount()
  expect(await screen.findByText(/Spool not known/)).toBeVisible()
  await ready()
  expect(screen.queryByLabelText('Spool 2')).toBeNull()
  expect(screen.getByLabelText('Spool 1')).toHaveValue('17')
  expect(fetcher.mock.calls.some(([url]) => url === '/api/archives/1/filament-settlement?')).toBe(true)
})

test.each(['Yes', 'No'])('manual use must be classified before settling (%s)', async answer => {
  firstPreview.manual_usage = [{ usage_id: 11, spool_id: 17, grams: 3, used_at: '2026-12-01T17:00:00Z', notes: '' }]
  mount()
  const choice = await screen.findByLabelText(answer)
  expect(button('Settle')).toBeDisabled()
  fireEvent.click(choice)
  await waitFor(() => expect(button('Settle')).toBeEnabled())
  fireEvent.click(button('Settle'))
  await waitFor(() => expect(posts()).toHaveLength(1))
  expect(JSON.parse(posts()[0][1].body)).toMatchObject({
    counted_usage_ids: answer === 'Yes' ? [11] : [], separate_usage_ids: answer === 'No' ? [11] : [],
  })
})

test('viewer can inspect a second page without write controls or spool picker requests', async () => {
  permissions.writable = false
  pageSize = 2
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Load more prints' }))
  fireEvent.click(await screen.findByRole('button', { name: /Bracket 3/ }))
  expect(screen.getByRole('heading', { name: 'Prints to review (3)' })).toBeVisible()
  expect(new URLSearchParams(fetcher.mock.calls[1][0].split('?')[1]).get('after')).toBe(`${rows[1].completed_at},2`)
  expect(screen.getByText(/An operator with permission/)).toBeVisible()
  expect(screen.queryByRole('button', { name: /^(Settle|No deduction)$/ })).toBeNull()
  expect(fetcher).toHaveBeenCalledTimes(2)
  expect(posts()).toHaveLength(0)
})

test('empty queue', async () => {
  rows = []
  mount()
  expect(await screen.findByText('Nothing to settle')).toBeVisible()
  expect(fetcher).toHaveBeenCalledTimes(1)
})

test('a hidden spool leaves no settlement controls or spool details', async () => {
  rows[0].hidden_usage = true
  rows[0].lines = []
  mount()
  expect(await screen.findByRole('alert')).toHaveTextContent(/access to all the spools/)
  expect(screen.queryByLabelText('Deduction')).toBeNull()
  expect(screen.queryByRole('button', { name: 'Settle' })).toBeNull()
  expect(fetcher).toHaveBeenCalledTimes(1)
})

test('skips survive a successful settlement and the final heading receives focus', async () => {
  rows = rows.slice(0, 2)
  mount(); await ready()
  fireEvent.click(button('Skip'))
  await waitFor(() => expect(button('Settle')).toBeEnabled())
  fireEvent.click(button('Settle'))
  await waitFor(() => expect(screen.getByRole('heading', { name: /Reload to see skipped prints/ })).toHaveFocus())
  expect(posts()).toHaveLength(1)
  expect(posts()[0][0]).toBe('/api/archives/2/settle-filament')
})

test('settling the last print on page one selects print 26 from the refreshed queue', async () => {
  rows = Array.from({ length: 26 }, (_, index) => queuePrint(index + 1))
  mount(); await ready()
  expect(screen.queryByText('Bracket 26')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: /Bracket 25/ }))
  await waitFor(() => expect(button('Settle')).toBeEnabled())
  fireEvent.click(button('Settle'))
  await waitFor(() => expect(screen.getByRole('heading', { name: 'Bracket 26' })).toHaveFocus())
  expect(posts()).toHaveLength(1)
  expect(posts()[0][0]).toBe('/api/archives/25/settle-filament')
  expect(screen.getByRole('heading', { name: 'Prints to review (25)' })).toBeVisible()
})

test('after settling the only remaining print the queue is empty', async () => {
  rows = rows.slice(0, 1)
  mount(); await ready()
  fireEvent.click(button('Settle'))
  await waitFor(() => expect(screen.getByRole('heading', { name: 'Nothing to settle' })).toHaveFocus())
  expect(posts()).toHaveLength(1)
})

test('no deduction on the last print wraps to the first remaining print', async () => {
  mount(); await ready()
  fireEvent.click(screen.getByRole('button', { name: /Bracket 3/ }))
  await waitFor(() => expect(button('Settle')).toBeEnabled())
  fireEvent.change(screen.getByLabelText('Deduction'), { target: { value: 'nothing_extruded' } })
  fireEvent.click(button('No deduction'))
  await waitFor(() => expect(screen.getByRole('heading', { name: 'Bracket 1' })).toHaveFocus())
  expect(posts()).toHaveLength(1)
})

test('two slots share one balance and the form uses sliced shares even with an AMS reading', async () => {
  const line = { ...rows[0].lines[0], amount_source: 'sliced_estimate' as const }
  rows[0].lines = [{ ...line, grams: 30, ams_reading_g: 65 }, { ...line, slot_number: 2, grams: 40 }]
  rows[0].balances = [{ spool_id: 17, balance_before: 100, deduction_g: 70, balance_after: 30 }]
  const item = { ...firstPreview.suggested[0], amount_source: 'sliced_estimate' as const }
  firstPreview.suggested = [{ ...item, grams: 15, ams_reading_g: 65 }, { ...item, grams: 15, ams_reading_g: 65 },
    { ...item, slot_number: 2, grams: 40 }]
  mount(); await ready()
  expect(screen.getByText(/100 g now − 70 g = 30 g after deduction/)).toBeVisible()
  expect(screen.getByText('AMS reading 65 g')).toBeVisible()
  expect(screen.getByLabelText('Grams 1')).toHaveValue('70.0')
  expect(screen.queryByLabelText('Grams 2')).toBeNull()
})

test('the archive dialog still defaults to deduction for mixed later balances and shows one reading per tray', async () => {
  const item = { ...firstPreview.suggested[0], ams_reading_g: 90, grams: 15, amount_source: 'sliced_estimate' as const }
  firstPreview.suggested = [item, item, { ...firstPreview.suggested[0], spool_id: 18, slot_number: 2 }]
  firstPreview.balance_set_after_print = [{ spool_id: 17, how: 'edited', at: null }]
  const archive = { id: 1, accounting_state: 'unresolved', settleable: true, accounting_cause: firstPreview.cause } as Archive
  render(<QueryClientProvider client={new QueryClient()}><FilamentAccounting archive={archive} /></QueryClientProvider>)
  fireEvent.click(button('Settle filament'))
  await waitFor(() => expect(screen.getByLabelText('Grams 1')).toHaveValue('30.0'))
  expect(screen.getByText(/AMS reading 90 g/)).toBeVisible()
  expect(screen.getByLabelText('Deduction')).toHaveValue('')
  expect(button('Confirm settlement')).toBeDisabled()
})
