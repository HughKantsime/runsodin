// Cert C (F06) — real Spools page wired to the captured /api/spools producer fixture.
import React from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { customFields } from '../../api/inventory'
import Spools from './Spools'
import { matchingSpools } from '../../components/inventory/SpoolFilters'
import fixture from '../../test-fixtures/cert-C-spools-wire.json'

import { bulkNames, testBulkUpdatePage } from '../../test/bulkUpdateCases'

const notices = vi.hoisted(() => ({ partial: vi.fn(), success: vi.fn(), error: vi.fn() }))
vi.mock('react-hot-toast', () => ({ default: Object.assign(notices.partial, notices) }))
const api = vi.hoisted(() => ({ list: vi.fn(), bulk: vi.fn(), groups: vi.fn(), locations: vi.fn(), update: vi.fn() }))
vi.mock('../../api', () => ({ config: { get: vi.fn().mockResolvedValue({ spoolman_url: null }) }, spools: { list: api.list, groups: api.groups, locations: api.locations, update: api.update }, printers: { list: vi.fn().mockResolvedValue([]) }, filaments: { list: vi.fn().mockResolvedValue([]) }, bulkOps: { spools: api.bulk } }))
vi.mock('../../permissions', () => ({ canDo: () => true }))
vi.mock('../../contexts/OrgContext', () => ({ useOrg: () => ({ orgId: 1 }) }))

const rows = fixture.spools as any[]
beforeEach(() => { api.list.mockImplementation(async ({ status }: any) => status ? rows.filter(s => s.status === status) : rows) })
afterEach(() => { cleanup(); vi.clearAllMocks() })
function card(label: string) { return screen.getByText(label, { exact: true }).parentElement!.parentElement! }
async function mount(entry = '/spools') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[entry]}><Spools /></MemoryRouter></QueryClientProvider>)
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
  expect(card('Low on filament')).toHaveTextContent('1')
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

it('filters a small list locally and uses the group counts for the selection', async () => {
  api.groups.mockResolvedValue([{ key: rows[0].filament_material, count: 1 }])
  await mount()
  const calls = api.list.mock.calls.length
  fireEvent.change(screen.getByLabelText('Low stock'), { target: { value: 'true' } })
  expect(screen.getByText('SPL-CERT0001')).toBeVisible()
  expect(screen.queryByText('SPL-CERT0002')).toBeNull()
  expect(api.list).toHaveBeenCalledTimes(calls)
  fireEvent.change(screen.getByLabelText('Group by'), { target: { value: 'material' } })
  await waitFor(() => expect(api.groups).toHaveBeenCalledWith('material', expect.objectContaining({ low_stock: 'true', org_id: 1 })))
  expect(screen.getByRole('heading', { name: 'PETG (1)' })).toBeVisible()
})

it('uses the list API for filters, search and sort above 500 visible spools', async () => {
  const large = Array.from({ length: 501 }, (_, i) => ({ ...rows[0], id: i + 1 }))
  api.list.mockImplementation(async filters => filters.status ? [rows[0]] : large)
  await mount()
  chooseOption('Brand', rows[0].filament_brand)
  fireEvent.change(screen.getByPlaceholderText('Search by brand, name, or material...'), { target: { value: 'red spool' } })
  fireEvent.change(screen.getByLabelText('Sort spools'), { target: { value: 'remaining' } })
  await waitFor(() => expect(api.list).toHaveBeenCalledWith(expect.objectContaining({
    brand: rows[0].filament_brand, q: 'red spool', sort: 'percent_remaining:asc', org_id: 1,
  })))
})

it('shows saved shelf order and moves a writable spool by menu or drop', async () => {
  const data = [{ ...rows[0], storage_location: 'A' }, { ...rows[1], location_printer_id: 9, storage_location: 'B' }]
  api.list.mockResolvedValue(data)
  api.locations.mockResolvedValue([{ name: 'B', count: 1 }, { name: 'A', count: 1 }])
  api.update.mockResolvedValue({})
  await mount()
  fireEvent.click(screen.getByRole('button', { name: 'By location' }))
  await screen.findByRole('heading', { name: 'B (0)' })
  const names = screen.getAllByRole('heading', { level: 3 }).map(h => h.textContent)
  expect(names.indexOf('B (0)')).toBeLessThan(names.indexOf('A (1)'))
  expect(names).toContain('Printer 9 (1)')
  expect(screen.queryByRole('combobox', { name: 'Move SPL-CERT0002 to' })).toBeNull()
  fireEvent.change(screen.getByRole('combobox', { name: 'Move SPL-CERT0001 to' }), { target: { value: 'B' } })
  expect(api.update).toHaveBeenCalledWith({ id: 1, storage_location: 'B', if_unloaded: true })
  const target = screen.getByRole('heading', { name: 'B (0)' }).closest('section')!
  fireEvent.drop(target, { dataTransfer: { getData: () => '2' } })
  expect(api.update).toHaveBeenCalledTimes(1)
  fireEvent.drop(target, { dataTransfer: { getData: () => '1' } })
  expect(api.update).toHaveBeenCalledTimes(2)
})

it('applies colour distance in the browser below the server threshold', async () => {
  api.list.mockResolvedValue([{ ...rows[0], color_hex: 'FF0000' }, { ...rows[1], color_hex: 'F80000' }])
  await mount()
  const calls = api.list.mock.calls.length
  fireEvent.click(screen.getByLabelText('Filter by colour'))
  fireEvent.change(screen.getByLabelText('Choose colour'), { target: { value: '#ff0000' } })
  expect(screen.getByText('SPL-CERT0001')).toBeVisible()
  expect(screen.queryByText('SPL-CERT0002')).toBeNull()
  fireEvent.change(screen.getByLabelText('Colour distance'), { target: { value: '10' } })
  expect(screen.getByText('SPL-CERT0002')).toBeVisible()
  expect(api.list).toHaveBeenCalledTimes(calls)
})

it('matches exact URL alternatives including literal commas and an unset lot', async () => {
  api.list.mockResolvedValue([
    { ...rows[0], storage_location: 'Cabinet, top', filament_brand: 'Maker, Inc', lot_number: null },
    { ...rows[1], storage_location: 'Shelf', filament_brand: 'Other', lot_number: 'Batch' },
    { ...rows[0], id: 55, qr_code: 'Wrong shelf', storage_location: 'Cabinet', filament_brand: 'Maker, Inc' },
    { ...rows[0], id: 56, qr_code: 'Wrong lot', storage_location: 'Shelf', filament_brand: 'Other', lot_number: 'Extra' },
  ])
  await mount('/spools?storage_location=Cabinet%2C+top&storage_location=Shelf&brand=Maker%2C+Inc&brand=Other&lot_number=&lot_number=Batch')
  expect(screen.getByText(rows[1].qr_code)).toBeVisible()
  expect(screen.queryByText('Wrong shelf')).toBeNull()
  expect(screen.queryByText('Wrong lot')).toBeNull()
  cleanup()
  await mount('/spools?storage_location=Cabinet%2C+top&storage_location=Shelf&brand=Maker%2C+Inc&brand=Other')
  expect(screen.getByText('Wrong lot')).toBeVisible()
  expect(screen.queryByText('Wrong shelf')).toBeNull()
})

function chooseOption(label: string, name: string) {
  const select = screen.getByRole('combobox', { name: label })
  const option = within(select).getByRole('option', { name, exact: true }) as HTMLOptionElement
  fireEvent.change(select, { target: { value: option.value } })
}

it.each(['local', 'remote'])('selects exact locations and replaces shared material alternatives on a %s roster', async mode => {
  const stock = [
    { ...rows[0], filament_material: 'PETG', storage_location: 'Cabinet, top' },
    { ...rows[1], filament_material: 'PLA', storage_location: null },
    { ...rows[0], id: 55, qr_code: 'Third spool', filament_material: 'ABS', storage_location: 'Cabinet' },
  ]
  const roster = mode === 'remote' ? stock.concat(Array.from({ length: 498 }, (_, i) =>
    ({ ...stock[2], id: 100 + i, status: 'archived' }))) : stock
  api.list.mockImplementation(async ({ status, material, storage_location }) => {
    if (!status) return roster
    return stock.filter(s => (!material || [material].flat().includes(s.filament_material))
      && (storage_location === undefined || (s.storage_location ?? '') === storage_location))
  })
  await mount('/spools?material=PETG&material=PLA')
  for (const label of ['Material', 'Brand', 'Location']) {
    const select = screen.getByLabelText(label) as HTMLSelectElement
    expect(select.tagName).toBe('SELECT')
    expect(select.multiple).toBe(false)
    expect(Array.from(select.options).slice(0, 2).map(option => option.text)).toEqual(['All', 'Not set'])
  }
  expect(screen.queryByLabelText('Lot number')).toBeNull()
  expect(screen.queryByRole('button', { name: /Clear Material/ })).toBeNull()
  const materialSelect = screen.getByLabelText('Material')
  expect(materialSelect).toHaveDisplayValue('Several (2)')
  await waitFor(() => expect(screen.queryByText('Third spool')).toBeNull())
  expect(screen.getByText(rows[0].qr_code)).toBeVisible()
  expect(screen.getByText(rows[1].qr_code)).toBeVisible()
  const calls = api.list.mock.calls.length
  chooseOption('Location', 'Cabinet, top')
  expect(await screen.findByText(rows[0].qr_code)).toBeVisible()
  await waitFor(() => expect(screen.queryByText(rows[1].qr_code)).toBeNull())
  chooseOption('Location', 'Not set')
  expect(await screen.findByText(rows[1].qr_code)).toBeVisible()
  expect(screen.queryByText(rows[0].qr_code)).toBeNull()
  chooseOption('Location', 'All')
  expect(await screen.findByText(rows[0].qr_code)).toBeVisible()
  chooseOption('Material', 'PETG')
  expect(materialSelect).toHaveDisplayValue('PETG')
  expect(within(materialSelect).queryByRole('option', { name: 'Several (2)' })).toBeNull()
  expect(await screen.findByText(rows[0].qr_code)).toBeVisible()
  await waitFor(() => expect(screen.queryByText(rows[1].qr_code)).toBeNull())
  chooseOption('Material', 'PLA')
  expect(await screen.findByText(rows[1].qr_code)).toBeVisible()
  await waitFor(() => expect(screen.queryByText(rows[0].qr_code)).toBeNull())
  if (mode === 'local') expect(api.list).toHaveBeenCalledTimes(calls)
  else {
    for (const location of ['Cabinet, top', '']) {
      expect(api.list).toHaveBeenCalledWith(expect.objectContaining({ material: ['PETG', 'PLA'], storage_location: location }))
    }
    const last = api.list.mock.lastCall![0]
    expect(last.material).toBe('PLA')
    expect(last).not.toHaveProperty('storage_location')
  }
})

it('uses plain lowercase for both search terms and exact matches', () => {
  const data = ['Straße', 'STRASSE'].map(filament_brand => ({ ...rows[0], filament_brand }))
  for (const key of ['q', 'brand']) {
    expect(matchingSpools(data, { [key]: 'strasse' }, [])).toEqual([data[1]])
  }
})

it('uses a valid spool hex or the library hex for a named spool', () => {
  const library = [{ id: 'lib_990', color_hex: 'FF0000' }] as any
  const data = [null, 'badhex', '00FF00'].map(color_hex => ({
    ...rows[0], color_name: 'Cherry', color_hex, filament_color_hex: color_hex, filament_id: 990,
  }))
  expect(matchingSpools(data, { color: 'ff0000' }, library)).toEqual(data.slice(0, 2))
})

it('leaves timed polling off for each inventory query', async () => {
  const client = await mount()
  for (const key of [['spools', 'all'], ['spools', 'active'], ['spools', 'groups'], ['spools', 'locations'], ['filaments']]) {
    const queries = client.getQueryCache().findAll({ queryKey: key })
    expect(queries.length).toBeGreaterThan(0)
    for (const query of queries) {
      for (const observer of query.observers) expect(observer.options.refetchInterval).toBeFalsy()
    }
  }
})

it('uses a flat list for a non-printer sort until printer grouping is explicitly selected', async () => {
  await mount()
  const groups = () => screen.queryByRole('heading', { name: /^Unassigned \(/ })
  expect(groups()).toBeVisible()
  fireEvent.change(screen.getByLabelText('Sort spools'), { target: { value: 'name' } })
  expect(groups()).toBeNull()
  fireEvent.change(screen.getByLabelText('Group by'), { target: { value: 'printer' } })
  expect(groups()).toBeVisible()
})

it('opens the exact archived spool from its printed page code', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/spools?highlight=3']}>
    <Spools />
  </MemoryRouter></QueryClientProvider>)
  expect(await screen.findByText('SPL-CERT0003')).toBeVisible()
  expect(screen.queryByText('SPL-CERT0001')).toBeNull()
  expect(screen.getByRole('link', { name: 'Show all spools' })).toHaveAttribute('href', '/spools')
})

it('does not count a spool at its threshold as low even at 5 percent remaining', async () => {
  api.list.mockResolvedValue([{ ...rows[0], initial_weight_g: 1000, remaining_weight_g: 50, percent_remaining: 5, is_low_stock: false }])
  await mount()
  expect(screen.queryByText(/running low on filament/)).toBeNull()
  expect(document.querySelector('circle[stroke="var(--status-warning)"]')).toBeNull()
  expect(card('Low on filament')).toHaveTextContent('0')
})
