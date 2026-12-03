// Cert C (F06) — real Spools page wired to the captured /api/spools producer fixture.
import React from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { customFields } from '../../api/inventory'
import Spools from './Spools'
import fixture from '../../test-fixtures/cert-C-spools-wire.json'

import { bulkNames, testBulkUpdatePage } from '../../test/bulkUpdateCases'

const notices = vi.hoisted(() => ({ partial: vi.fn(), success: vi.fn(), error: vi.fn() }))
vi.mock('react-hot-toast', () => ({ default: Object.assign(notices.partial, notices) }))
const api = vi.hoisted(() => ({ list: vi.fn(), bulk: vi.fn() }))
vi.mock('../../api', () => ({ config: { get: vi.fn().mockResolvedValue({ spoolman_url: null }) }, spools: { list: api.list }, printers: { list: vi.fn().mockResolvedValue([]) }, filaments: { list: vi.fn().mockResolvedValue([]) }, bulkOps: { spools: api.bulk } }))
vi.mock('../../permissions', () => ({ canDo: () => true }))
vi.mock('../../contexts/OrgContext', () => ({ useOrg: () => ({ orgId: 1 }) }))

const rows = fixture.spools as any[]
beforeEach(() => { api.list.mockImplementation(async ({ status }: any) => status ? rows.filter(s => s.status === status) : rows) })
afterEach(() => { cleanup(); vi.clearAllMocks() })
function card(label: string) { return screen.getByText(label, { exact: true }).parentElement!.parentElement! }
async function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter><Spools /></MemoryRouter></QueryClientProvider>)
  await screen.findByText('SPL-CERT0001')
  return client
}

it('F06-6.1-02 stat cards count all spools and total active remaining weight from the real response', async () => {
  await mount()
  expect(card('Total Spools')).toHaveTextContent('3')
  expect(card('Active Spools')).toHaveTextContent('2')
  expect(card('Total Filament')).toHaveTextContent('830g')
})

it('F06-6.3-02 stored PA profile from the real response is displayed on the spool card', async () => {
  await mount()
  expect(screen.getByText('K0.042')).toBeInTheDocument()
})

it('F06-6.2-02 selected spools open one batch label sheet for exactly those ids', async () => {
  await mount()
  fireEvent.click(screen.getByRole('checkbox', { name: 'Select all' }))
  fireEvent.click(screen.getByRole('button', { name: 'Print labels' }))
  const link = await screen.findByRole('link', { name: /Open label sheet 1 \(2 labels\)/ })
  expect(link).toHaveAttribute('href', '/api/spools/labels/batch?spool_ids=1,2&size=small')
})

// Fixed (cert-fix-C): Spools.tsx and SpoolCard.tsx formerly derived "low" only from percent_remaining < 20
// and ignored the server is_low_stock flag; the real response flags spool 1 (30 g < 50 g threshold) as low.
it('F06-6.4-03 low-stock card and warning follow the server is_low_stock flag', async () => {
  await mount()
  expect(rows.find(s => s.id === 1).is_low_stock).toBe(true)
  expect(card('Low (<20%)')).toHaveTextContent('1')
  expect(screen.getByText('1 spool running low on filament')).toBeInTheDocument()
})

testBulkUpdatePage({
  item: 'spool', action: 'Archive', notices,
  checkbox: name => screen.getByRole('checkbox', { name: `Select ${name}` }),
  mount: async (affected, skips) => {
    api.list.mockResolvedValue(bulkNames.map((filament_name, i) => ({ ...rows[0], id: 41 + i, filament_name, qr_code: `Label ${i}` })))
    api.bulk.mockResolvedValue({ status: 'ok', affected, skipped: skips.map(({ id, detail }) => ({ spool_id: id, detail })) })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={client}><MemoryRouter><Spools /></MemoryRouter></QueryClientProvider>)
    await screen.findByRole('checkbox', { name: 'Select Birch' })
  },
})

it('reports a count-only skip without attributing it to either spool', async () => {
  api.bulk.mockResolvedValue({ status: 'ok', affected: 1 })
  await mount()
  fireEvent.click(screen.getByRole('checkbox', { name: 'Select all' }))
  const toolbar = screen.getByText('2 selected').parentElement!
  fireEvent.click(within(toolbar).getByRole('button', { name: 'Archive' }))
  await waitFor(() => expect(notices.partial).toHaveBeenCalledExactlyOnceWith(
    '1 spool updated. 1 not changed.\n1: No reason was provided.', expect.anything(),
  ))
  expect(screen.queryByText(/selected$/)).not.toBeInTheDocument()
})


it('uses the Classic unfiltered query and keeps the newest text-filter response', async () => {
  const definition = { id: 71, key: 'shelf', label: 'Shelf', field_type: 'text', org_id: null } as const
  const definitions = vi.spyOn(customFields, 'list').mockResolvedValue([{
    ...definition, entity: 'spool', choices: null, multi_choice: false, sort_order: 0, created_at: '',
  }])
  let finishOlder!: (value: typeof rows) => void
  api.list.mockImplementation(async ({ custom }) => {
    if (custom?.shelf === 'old') return new Promise(resolve => { finishOlder = resolve })
    return custom?.shelf === 'new' ? [rows[1]] : rows
  })
  try {
    const client = await mount()
    expect(client.getQueryData(['spools', 'active', 1])).toEqual(rows)
    expect(api.list).toHaveBeenCalledWith({ status: 'active', org_id: 1 })
    const input = await screen.findByLabelText('Shelf')
    fireEvent.change(input, { target: { value: 'o' } })
    fireEvent.change(input, { target: { value: 'old' } })
    expect(api.list.mock.calls.some(([params]) => params.custom)).toBe(false)
    await waitFor(() => expect(finishOlder).toBeTypeOf('function'))
    fireEvent.change(input, { target: { value: 'new' } })
    await screen.findByText(rows[1].qr_code)
    await act(async () => finishOlder([rows[0]]))
    await waitFor(() => expect(client.isFetching({ queryKey: ['spools'] })).toBe(0))
    expect(screen.queryByText(rows[0].qr_code)).toBeNull()
    expect(screen.getByText(rows[1].qr_code)).toBeInTheDocument()
    expect(api.list.mock.calls.flatMap(([p]) => p.custom ? [p.custom.shelf] : [])).toEqual(['old', 'new'])
    fireEvent.click(screen.getByRole('button', { name: 'Clear custom filters' }))
    await screen.findByText(rows[0].qr_code)
    expect(client.getQueryCache().find({ queryKey: ['spools', 'active', 1, {}], exact: true })).toBeUndefined()
  } finally {
    definitions.mockRestore()
  }
})
