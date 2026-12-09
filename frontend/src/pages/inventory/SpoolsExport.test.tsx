// B217 a: the Spools page export sends exactly the search and filters the list is showing.
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import Spools from './Spools'
import fixture from '../../test-fixtures/cert-C-spools-wire.json'

const notices = vi.hoisted(() => ({ plain: vi.fn(), success: vi.fn(), error: vi.fn() }))
vi.mock('react-hot-toast', () => ({ default: Object.assign(notices.plain, notices) }))
const license = vi.hoisted(() => ({ features: new Set<string>() }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: (name: string) => license.features.has(name) }) }))
const api = vi.hoisted(() => ({ list: vi.fn(), exportList: vi.fn(), groups: vi.fn(), locations: vi.fn() }))
vi.mock('../../api', () => ({ config: { get: vi.fn().mockResolvedValue({ spoolman_url: null }) }, spools: { list: api.list, exportList: api.exportList, groups: api.groups, locations: api.locations }, printers: { list: vi.fn().mockResolvedValue([]) }, filaments: { list: vi.fn().mockResolvedValue([]) }, bulkOps: { spools: vi.fn() } }))
vi.mock('../../permissions', () => ({ canDo: () => true }))
vi.mock('../../contexts/OrgContext', () => ({ useOrg: () => ({ orgId: 1 }) }))

const rows = fixture.spools as any[]
let phoneWidth = false
beforeEach(() => {
  phoneWidth = false
  license.features = new Set(['csv_export'])
  api.list.mockImplementation(async ({ status }: any) => status ? rows.filter(s => s.status === status) : rows)
  api.exportList.mockResolvedValue(undefined)
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: phoneWidth && query === '(max-width: 639px)', media: query,
    addEventListener: vi.fn(), removeEventListener: vi.fn(), addListener: vi.fn(), removeListener: vi.fn(),
  }))
})
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.unstubAllGlobals() })

async function mount(entry = '/spools') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[entry]}><Spools /></MemoryRouter></QueryClientProvider>)
  await screen.findByRole('combobox', { name: 'Sort spools' })
}

it('exports the default list: active spools of this organisation in the list order', async () => {
  await mount()
  fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(api.exportList).toHaveBeenCalledTimes(1))
  expect(api.exportList).toHaveBeenCalledWith({ status: 'active', org_id: 1, q: '', sort: 'id:asc' }, 'csv')
})

it('exports with the search, status tab, dropdown filters and sort the page is showing', async () => {
  await mount('/spools?status=all&q=matte&material=PLA&material=PETG&storage_location=&sealed=true&low_stock=false&color=1234ab&color_distance=12&sort=name')
  fireEvent.click(screen.getByRole('button', { name: 'Export JSON' }))
  await waitFor(() => expect(api.exportList).toHaveBeenCalledTimes(1))
  expect(api.exportList).toHaveBeenCalledWith({
    status: undefined, org_id: 1, q: 'matte', sort: 'brand:asc,name:asc', material: ['PLA', 'PETG'], storage_location: '',
    sealed: 'true', low_stock: 'false', color: '1234ab', color_distance: '12',
  }, 'json')
})

it('a change made on the page reaches the next export', async () => {
  await mount()
  fireEvent.change(screen.getByPlaceholderText('Search by brand, name, or material...'), { target: { value: 'orbit' } })
  fireEvent.click(screen.getByRole('button', { name: 'Empty' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(api.exportList).toHaveBeenCalledTimes(1))
  expect(api.exportList).toHaveBeenCalledWith({ status: 'empty', org_id: 1, q: 'orbit', sort: 'id:asc' }, 'csv')
})

it('a failed export shows the reason from the server', async () => {
  api.exportList.mockRejectedValue(new Error('Choose a supported sort field and direction.'))
  await mount()
  fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(notices.error).toHaveBeenCalledWith('Choose a supported sort field and direction.'))
})

it('without the licence feature the buttons are replaced by the plan sentence', async () => {
  license.features = new Set()
  await mount()
  expect(screen.queryByRole('button', { name: /^Export / })).not.toBeInTheDocument()
  expect(screen.getByText('Export is not part of this plan.')).toBeInTheDocument()
})

it('is not offered at phone width', async () => {
  phoneWidth = true
  await mount()
  expect(screen.queryByRole('button', { name: /^Export / })).not.toBeInTheDocument()
  expect(screen.queryByText('Export is not part of this plan.')).not.toBeInTheDocument()
})

it('is not offered while one spool is picked out by a link, which the export cannot express', async () => {
  await mount('/spools?highlight=1')
  expect(screen.queryByRole('button', { name: /^Export / })).not.toBeInTheDocument()
})
