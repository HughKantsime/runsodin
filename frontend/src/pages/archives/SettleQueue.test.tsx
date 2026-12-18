import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import SettleQueue from './SettleQueue'
import { queuePrint } from '../../test/settlementQueueFixture'

const permissions = vi.hoisted(() => ({ writable: true }))
vi.mock('../../permissions', () => ({ canDo: (key: string) => permissions.writable && key === 'archives.settle_filament', clearSensitiveBrowserState: vi.fn() }))
const fetcher = vi.fn()
const response = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const posts = () => fetcher.mock.calls.filter(([, options]) => options.method === 'POST')
const button = (name: string) => screen.getByRole('button', { name })
let rows: ReturnType<typeof queuePrint>[]
let refusal: boolean
let next: number | null

beforeEach(() => {
  permissions.writable = true
  rows = [queuePrint(1), queuePrint(2), queuePrint(3)]
  refusal = false
  next = null
  fetcher.mockReset().mockImplementation(async (url: string, options: RequestInit) => {
    if (url.startsWith('/api/archives/settlement-queue?')) {
      if (url.includes('after_id=1')) return response({ rows: rows.slice(1), total: rows.length, next_after: null })
      return response({ rows: next ? rows.slice(0, 1) : rows, total: rows.length, next_after: next })
    }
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
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter><SettleQueue /></MemoryRouter></QueryClientProvider>)
  return client
}

async function ready() {
  await screen.findByRole('heading', { name: 'Bracket 1' })
  await waitFor(() => expect(button('Settle')).toBeEnabled())
}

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
  rows[0].later_balance = true
  rows[0].balance_set_after_print = [{ spool_id: 17, how: 'edited', at: null }]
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

test('skip makes no request and is forgotten after remount', async () => {
  mount(); await ready()
  fetcher.mockClear()
  fireEvent.click(button('Skip'))
  await waitFor(() => expect(screen.getByRole('heading', { name: 'Bracket 2' })).toHaveFocus())
  expect(screen.queryByText('Bracket 1')).toBeNull()
  expect(fetcher).not.toHaveBeenCalled()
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

test('unbound slots stay blank even alongside a suggested spool', async () => {
  rows[0].lines.push({ ...rows[0].lines[0], slot_number: 2, spool_id: null, spool_label: null,
    spool_link: 'not_known', balance_before: null, balance_after: null })
  mount()
  expect(await screen.findByText(/Spool not known/)).toBeVisible()
  expect(await screen.findByLabelText('Spool 2')).toHaveValue('')
  expect(button('Settle')).toBeDisabled()
})

test.each(['Yes', 'No'])('manual use must be classified before settling (%s)', async answer => {
  rows[0].manual_usage = [{ usage_id: 11, spool_id: 17, grams: 3, used_at: '2026-12-01T17:00:00Z', notes: '' }]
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
  next = 1
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Load more prints' }))
  fireEvent.click(await screen.findByRole('button', { name: /Bracket 3/ }))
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
