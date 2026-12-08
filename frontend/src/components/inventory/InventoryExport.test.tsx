// B217 a and b: the inventory export controls and the filament custom-field filter, against the real
// API client with only the network stubbed.
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import FilamentLibraryView from './FilamentLibraryView'
import InventoryExport from './InventoryExport'
import { filaments, spools } from '../../api/inventory'

const notices = vi.hoisted(() => ({ plain: vi.fn(), success: vi.fn(), error: vi.fn() }))
vi.mock('react-hot-toast', () => ({ default: Object.assign(notices.plain, notices) }))
const license = vi.hoisted(() => ({ features: new Set<string>() }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: (name: string) => license.features.has(name) }) }))
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'admin' }), clearSensitiveBrowserState: vi.fn() }))
vi.mock('./OpenCatalogueSearch', () => ({ default: () => null }))

const library = [
  { id: 'lib_1', source: 'library', brand: 'Acme', name: 'Orbit Black', material: 'PLA', color_hex: '000000', cost_per_gram: null, custom_fields: { grade: 'A' } },
  { id: 'lib_2', source: 'library', brand: 'Acme', name: 'Comet Grey', material: 'PETG', color_hex: '777777', cost_per_gram: null, custom_fields: { grade: 'B' } },
  { id: 'lib_3', source: 'library', brand: 'Other', name: 'Nameless Blend', material: null, color_hex: null, cost_per_gram: null, custom_fields: {} },
]
const definitions = [
  { id: 31, entity: 'filament', org_id: null, key: 'grade', label: 'Grade', field_type: 'choice', choices: ['A', 'B'], multi_choice: false, sort_order: 0, created_at: '2026-12-02T00:00:00Z', can_edit: true },
]

const requests: string[] = []
let refusal: { status: number; detail: string } | null = null
let phoneWidth = false
const clicked = vi.fn()

function reply(body: unknown, init: ResponseInit = {}) {
  return new Response(typeof body === 'string' ? body : JSON.stringify(body), {
    status: 200, headers: { 'Content-Type': typeof body === 'string' ? 'text/csv' : 'application/json' }, ...init,
  })
}

beforeEach(() => {
  requests.length = 0
  refusal = null
  phoneWidth = false
  license.features = new Set(['csv_export'])
  vi.clearAllMocks()
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    requests.push(url)
    const { pathname, searchParams } = new URL(url, 'http://odin.test')
    if (pathname.endsWith('/export')) {
      return refusal ? reply({ detail: refusal.detail }, { status: refusal.status }) : reply('id\n1\n')
    }
    if (pathname === '/api/custom-fields') return reply(searchParams.get('entity') === 'filament' ? definitions : [])
    if (pathname === '/api/filaments') {
      const grade = searchParams.get('custom.grade')
      return reply(grade ? library.filter(row => row.custom_fields.grade === grade) : library)
    }
    return reply({})
  }))
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: phoneWidth && query === '(max-width: 639px)', media: query,
    addEventListener: vi.fn(), removeEventListener: vi.fn(), addListener: vi.fn(), removeListener: vi.fn(),
  }))
  URL.createObjectURL = vi.fn(() => 'blob:odin-test')
  URL.revokeObjectURL = vi.fn()
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) { clicked(this.download) })
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

function mountLibrary() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={client}><FilamentLibraryView /></QueryClientProvider>)
}
const exportRequests = () => requests.filter(url => url.includes('/export'))

it('the spool export sends the list filters and the chosen format to the export route', async () => {
  await spools.exportList({ status: 'active', org_id: 4, q: 'matte black', sort: 'brand:asc,name:asc', material: ['PLA', 'PETG'],
    storage_location: '', sealed: 'true', color: '1234ab', color_distance: '12', custom: { grade: 'A' } }, 'json')
  expect(exportRequests()).toHaveLength(1)
  const url = new URL(exportRequests()[0], 'http://odin.test')
  expect(url.pathname).toBe('/api/spools/export')
  expect([...url.searchParams.entries()].sort()).toEqual([
    ['color', '1234ab'], ['color_distance', '12'], ['custom.grade', 'A'], ['format', 'json'], ['material', 'PETG'], ['material', 'PLA'],
    ['org_id', '4'], ['q', 'matte black'], ['sealed', 'true'], ['sort', 'brand:asc,name:asc'], ['status', 'active'], ['storage_location', ''],
  ])
  expect(clicked).toHaveBeenCalledWith('spools_export.json')
})

it('the filament export sends material and custom-field filters; no material set is the empty value', async () => {
  await filaments.exportList({ material: '', custom: { grade: 'B' } }, 'csv')
  const url = new URL(exportRequests()[0], 'http://odin.test')
  expect(url.pathname).toBe('/api/filaments/export')
  expect([...url.searchParams.entries()].sort()).toEqual([['custom.grade', 'B'], ['format', 'csv'], ['material', '']])
  expect(clicked).toHaveBeenCalledWith('filaments_export.csv')
})

it('offers CSV and JSON and runs the chosen one', async () => {
  const run = vi.fn().mockResolvedValue(undefined)
  render(<InventoryExport what="spools" run={run} />)
  fireEvent.click(screen.getByRole('button', { name: 'Export JSON' }))
  await waitFor(() => expect(run).toHaveBeenCalledWith('json'))
  fireEvent.click(await screen.findByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(run).toHaveBeenLastCalledWith('csv'))
  expect(notices.error).not.toHaveBeenCalled()
})

it('a refused export shows the reason the server gave', async () => {
  refusal = { status: 400, detail: 'Choose a supported sort field and direction.' }
  render(<InventoryExport what="spools" run={format => spools.exportList({ sort: 'weight:up' }, format)} />)
  fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(notices.error).toHaveBeenCalledWith('Choose a supported sort field and direction.'))
  expect(clicked).not.toHaveBeenCalled()
  expect(screen.getByRole('button', { name: 'Export CSV' })).toBeEnabled()
})

it('a licence without export hides the controls and says so', () => {
  license.features = new Set()
  render(<InventoryExport what="spools" run={vi.fn()} />)
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
  expect(screen.getByText('Export is not part of this plan.')).toBeInTheDocument()
})

it('is not offered at phone width, with or without the licence feature', () => {
  phoneWidth = true
  const { container, rerender } = render(<InventoryExport what="spools" run={vi.fn()} />)
  expect(container).toBeEmptyDOMElement()
  license.features = new Set()
  rerender(<InventoryExport what="filaments" run={vi.fn()} />)
  expect(container).toBeEmptyDOMElement()
})

it('filament library: the custom-field filter comes from the filament definitions and is sent to the list API', async () => {
  mountLibrary()
  expect(await screen.findByText('Orbit Black')).toBeInTheDocument()
  expect(screen.getByText('Comet Grey')).toBeInTheDocument()
  expect(requests).toContain('/api/custom-fields?entity=filament')
  fireEvent.change(await screen.findByLabelText('Grade'), { target: { value: 'B' } })
  await waitFor(() => expect(requests).toContain('/api/filaments?custom.grade=B'))
  await waitFor(() => expect(screen.queryByText('Orbit Black')).not.toBeInTheDocument())
  expect(screen.getByText('Comet Grey')).toBeInTheDocument()
  // The count and the material choices stay those of the whole library.
  expect(screen.getByText('3 filament types in library')).toBeInTheDocument()
  expect(screen.getByRole('option', { name: 'PLA' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Clear custom filters' }))
  expect(await screen.findByText('Orbit Black')).toBeInTheDocument()
})

it('filament library: the export carries exactly the filters the list shows', async () => {
  mountLibrary()
  await screen.findByText('Orbit Black')
  fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(exportRequests()).toEqual(['/api/filaments/export?format=csv']))

  fireEvent.change(await screen.findByLabelText('Grade'), { target: { value: 'A' } })
  await waitFor(() => expect(screen.queryByText('Comet Grey')).not.toBeInTheDocument())
  fireEvent.change(screen.getByRole('combobox', { name: 'Material' }), { target: { value: '=pla' } })
  fireEvent.click(screen.getByRole('button', { name: 'Export JSON' }))
  await waitFor(() => expect(exportRequests()).toHaveLength(2))
  expect(exportRequests()[1]).toBe('/api/filaments/export?material=pla&custom.grade=A&format=json')
  expect(clicked).toHaveBeenLastCalledWith('filaments_export.json')

  fireEvent.click(screen.getByRole('button', { name: 'Clear custom filters' }))
  fireEvent.change(screen.getByRole('combobox', { name: 'Material' }), { target: { value: '=' } })
  expect(await screen.findByText('Nameless Blend')).toBeInTheDocument()
  fireEvent.click(await screen.findByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(exportRequests()).toHaveLength(3))
  expect(exportRequests()[2]).toBe('/api/filaments/export?material=&format=csv')
})

it('filament library: a refused export shows the server reason and the list stays', async () => {
  refusal = { status: 403, detail: "Feature 'csv_export' requires a Pro licence." }
  mountLibrary()
  await screen.findByText('Orbit Black')
  fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(notices.error).toHaveBeenCalledWith("Feature 'csv_export' requires a Pro licence."))
  expect(screen.getByText('Orbit Black')).toBeInTheDocument()
})

it('filament library: a material literally named like the no-material label, or "all", stays its own choice', async () => {
  library.push(
    { id: 'lib_4', source: 'library', brand: 'Odd', name: 'Literal Label', material: 'Unrecognised material', color_hex: null, cost_per_gram: null, custom_fields: {} } as any,
    { id: 'lib_5', source: 'library', brand: 'Odd', name: 'Named All', material: 'all', color_hex: null, cost_per_gram: null, custom_fields: {} } as any,
    { id: 'lib_6', source: 'library', brand: 'Odd', name: 'Lower Case', material: 'pla', color_hex: null, cost_per_gram: null, custom_fields: {} } as any,
  )
  try {
    mountLibrary()
    await screen.findByText('Literal Label')
    const select = screen.getByRole('combobox', { name: 'Material' }) as HTMLSelectElement
    const values = [...select.options].map(option => option.value)
    expect(values).toEqual(['', '=pla', '=petg', '=', '=unrecognised material', '=all'])
    expect(new Set(values).size).toBe(values.length)

    fireEvent.change(select, { target: { value: '=' } })
    expect(screen.getByText('Nameless Blend')).toBeInTheDocument()
    expect(screen.queryByText('Literal Label')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
    await waitFor(() => expect(exportRequests()).toEqual(['/api/filaments/export?material=&format=csv']))

    fireEvent.change(select, { target: { value: '=unrecognised material' } })
    expect(screen.getByText('Literal Label')).toBeInTheDocument()
    expect(screen.queryByText('Nameless Blend')).not.toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Export CSV' }))
    await waitFor(() => expect(exportRequests()[1]).toBe('/api/filaments/export?material=unrecognised+material&format=csv'))

    fireEvent.change(select, { target: { value: '=all' } })
    expect(screen.getByText('Named All')).toBeInTheDocument()
    expect(screen.queryByText('Orbit Black')).not.toBeInTheDocument()

    // Letter case is ignored, as on the server: PLA and pla are one choice and one list.
    fireEvent.change(select, { target: { value: '=pla' } })
    expect(screen.getByText('Orbit Black')).toBeInTheDocument()
    expect(screen.getByText('Lower Case')).toBeInTheDocument()

    fireEvent.change(select, { target: { value: '' } })
    expect(screen.getByText('Comet Grey')).toBeInTheDocument()
    expect(screen.getByText('Named All')).toBeInTheDocument()
  } finally {
    library.length = 3
  }
})
