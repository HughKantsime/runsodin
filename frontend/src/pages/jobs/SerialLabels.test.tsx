import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import LabelDesigner from '../inventory/LabelDesigner'
import PieceSerials from '../../components/jobs/PieceSerials'
import SerialLookup from './SerialLookup'
import Jobs from './Jobs'
import TraceabilityPanel from '../../components/jobs/TraceabilityPanel'
import SerialNumberSettings from '../../components/jobs/SerialNumberSettings'
import { pieceLabelDesigns } from '../../api/labelDesigns'
import { serialSequences } from '../../api/serialSequences'

const access = vi.hoisted(() => ({ read: true, licensed: true }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: () => access.licensed }) }))
vi.mock('../../permissions', () => ({ getCurrentUser: () => ({ id: 1, role: 'admin', group_id: 2 }), canDo: () => access.read }))
const fields = ['piece.serial', 'piece.index', 'piece.count', 'job.id', 'job.name', 'job.completed_at',
  'printer.name', 'model.name', 'product.name', 'product.sku', 'order.number']
const groups = [{ job_id: 7, attempt: 1, serials: ['A-17'] }, { job_id: 8, attempt: 2, serials: ['A-18'] }]
const values = groups.flatMap(group => group.serials)
let client: QueryClient
function mount(node: React.ReactNode) {
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/serials/A-17']}>
    <Routes><Route path="/serials/:serial" element={node} /></Routes>
  </MemoryRouter></QueryClientProvider>)
}
beforeEach(() => {
  access.read = access.licensed = true
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(pieceLabelDesigns, 'list').mockResolvedValue({ fields, shared_fields: fields, can_share: false, org_id: 2,
    designs: [{ id: 'serial', name: 'Serial', spec: { elements: [], page: { width: 76, height: 25 } },
      builtin: true, editable: false, org_id: null }] })
})
afterEach(() => { cleanup(); client.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('opens the settings link at its saved organization', async () => {
  vi.spyOn(serialSequences, 'list').mockResolvedValue([])
  mount(<SerialNumberSettings />)
  fireEvent.click(screen.getByText('Serial numbers', { selector: 'summary' }))
  const href = (await screen.findByRole('link', { name: 'Serial label designs' })).getAttribute('href')!
  expect(href).toBe('/jobs?view=serial-label-designer&org_id=2')
  cleanup()
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[href]}><Jobs /></MemoryRouter></QueryClientProvider>)
  expect(await screen.findByRole('heading', { name: 'Serial label designer' })).toBeVisible()
  await waitFor(() => expect(pieceLabelDesigns.list).toHaveBeenCalledWith(2))
})

it.each(['read', 'licensed', 'phone'] as const)('guards direct designer access when restricted by %s', restriction => {
  if (restriction === 'phone') vi.stubGlobal('matchMedia', () => ({ matches: true }))
  else access[restriction] = false
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/jobs?view=serial-label-designer']}><Jobs /></MemoryRouter></QueryClientProvider>)
  expect(screen.queryByRole('heading', { name: 'Serial label designer' })).toBeNull()
  expect(pieceLabelDesigns.list).not.toHaveBeenCalled()
})

it('offers piece fields, serial previews and QR choices in the designer', async () => {
  const preview = vi.spyOn(pieceLabelDesigns, 'preview').mockResolvedValue(new Blob())
  mount(<LabelDesigner subject="piece" audience="admin" orgId={2} />)
  await screen.findByText('Serial (built-in)')
  expect(screen.queryByRole('button', { name: 'Add color swatch' })).toBeNull()
  fireEvent.click(screen.getByText('Add text'))
  const options = (screen.getByLabelText('Insert field') as HTMLSelectElement).options
  expect(Array.from(options).slice(1).map(o => o.value)).toEqual(fields)
  expect(screen.getByLabelText('Label text')).toHaveValue('{piece.serial}')
  fireEvent.change(screen.getByLabelText('Preview serial number'), { target: { value: 'A-17' } })
  fireEvent.click(screen.getByText('Add QR code'))
  expect(screen.getByRole('option', { name: 'Piece record' })).toBeVisible()
  await waitFor(() => expect(preview).toHaveBeenCalledWith(expect.anything(), 'A-17', 2, expect.any(AbortSignal)))
})

it('opens sheets grouped by job and attempt, with the chosen format and a page preview', async () => {
  mount(<PieceSerials values={values} groups={groups} />)
  fireEvent.click(screen.getByRole('button', { name: 'Print labels' }))
  await screen.findByRole('link', { name: 'Open label sheet 1 (1 labels)' })
  fireEvent.change(screen.getByLabelText('File format'), { target: { value: 'png' } })
  const urls = screen.getAllByRole('link').map(link => new URL((link as HTMLAnchorElement).href))
  expect(urls.map(url => url.pathname)).toEqual(groups.map(() => '/api/serials/labels/render'))
  expect(urls.map(url => Object.fromEntries(url.searchParams))).toEqual(groups.map(g => ({
    design_id: 'serial', job_id: String(g.job_id), attempt: String(g.attempt), serials: g.serials.join(','), format: 'png',
  })))
  fireEvent.click(screen.getByText('Preview labels for job 7, attempt 1'))
  expect(screen.getAllByAltText('First sheet of serial labels')[0].getAttribute('src')).toContain('page=1')
  const fetchPage = vi.fn(async () => Response.json({ detail: 'Serial number not found.' }, { status: 404 }))
  vi.stubGlobal('fetch', fetchPage)
  fireEvent.click(screen.getByRole('button', { name: 'Print 2' }))
  await waitFor(() => expect(fetchPage).toHaveBeenCalledWith(
    '/api/serials/labels/render?design_id=serial&job_id=8&attempt=2&serials=A-18&format=png&page=1', expect.anything()))
  expect(await screen.findByRole('alert')).toHaveTextContent('Serial number not found.')
})
it.each([false, true])('withholds printing for missing access or an empty list (%s)', empty => {
  access.read = empty
  mount(<PieceSerials values={empty ? [] : values} groups={groups} />)
  expect(screen.queryByRole('button', { name: 'Print labels' })).toBeNull()
})

it('links the identified print and readable related records', async () => {
  vi.spyOn(serialSequences, 'lookup').mockResolvedValue({ serial: 'A-17', job_id: 7, job_name: 'Bracket print',
    attempt: 1, piece_index: 2, piece_count: 4, product_id: 3, product_name: 'Bracket', model_id: 5,
    model_name: 'Bracket v2', order_id: 10, order_number: 'P-10' })
  mount(<SerialLookup />)
  expect(await screen.findByText('2 of 4')).toBeVisible()
  for (const [label, url] of [['Bracket print', '/jobs?job=7'], ['Bracket', '/products?product=3'],
    ['Bracket v2', '/models?model=5'], ['P-10', '/orders?order=10']]) {
    expect(screen.getByRole('link', { name: label })).toHaveAttribute('href', url)
  }
})
it('shows the missing serial state', async () => {
  vi.spyOn(serialSequences, 'lookup').mockRejectedValue(Object.assign(new Error(), { status: 404 }))
  mount(<SerialLookup />)
  expect(await screen.findByRole('heading', { name: 'Serial not found' })).toBeVisible()
})
it.each(['read', 'licensed'] as const)('requires %s access before fetching', key => {
  access[key] = false
  const lookup = vi.spyOn(serialSequences, 'lookup')
  mount(<SerialLookup />)
  expect(lookup).not.toHaveBeenCalled()
  expect(screen.getByRole('alert')).toBeVisible()
})

it('offers a PNG link for each page in a piece batch', async () => {
  const group = { ...groups[1], serials: ['W-01', 'W-02'] }
  mount(<PieceSerials values={[...groups[0].serials, ...group.serials]} groups={[groups[0], group]} />)
  fireEvent.click(screen.getByRole('button', { name: 'Print labels' }))
  await screen.findByRole('link', { name: 'Open label sheet 2 (2 labels)' })
  fireEvent.change(screen.getByLabelText('File format'), { target: { value: 'png' } })
  expect(screen.getByRole('link', { name: 'Open label sheet 1, page 1' })).toBeVisible()
  for (const page of [1, 2]) {
    const link = screen.getByRole('link', { name: 'Open label sheet 2, page ' + page }) as HTMLAnchorElement
    const params = new URL(link.href).searchParams
    expect([params.get('serials'), params.get('page')]).toEqual(['W-01,W-02', String(page)])
  }
})

it('splits long serial selections within the encoded query budget', async () => {
  const serials = Array.from({ length: 200 }, (_, i) => String(i).padStart(33, 'W'))
  mount(<PieceSerials values={serials} groups={[{ ...groups[0], serials }]} />)
  fireEvent.click(screen.getByRole('button', { name: 'Print labels' }))
  const pdfs = (await screen.findAllByRole('link')).map(a => new URL((a as HTMLAnchorElement).href))
  expect(pdfs.flatMap(url => url.searchParams.get('serials')!.split(','))).toEqual(serials)
  expect(pdfs.every(url => url.search.slice(1).length <= 4000)).toBe(true)
  fireEvent.change(screen.getByLabelText('File format'), { target: { value: 'png' } })
  const pages = screen.getAllByRole('link') as HTMLAnchorElement[]
  expect(pages).toHaveLength(serials.length)
  expect(pages.every(a => new URL(a.href).search.slice(1).length <= 4000)).toBe(true)
})

it('clears the cached record when a refetch returns 404', async () => {
  vi.spyOn(serialSequences, 'lookup').mockResolvedValueOnce({ serial: 'A-17', job_id: 7, job_name: 'Bracket',
    attempt: 1, piece_index: 1, piece_count: 2 }).mockRejectedValue(Object.assign(new Error(), { status: 404 }))
  mount(<SerialLookup />)
  await screen.findByRole('link', { name: 'Bracket' })
  await act(() => client.invalidateQueries({ queryKey: ['serial-record'] }))
  expect(await screen.findByRole('heading', { name: 'Serial not found' })).toBeVisible()
  expect(screen.queryByRole('link')).toBeNull()
  expect(screen.queryByText('1 of 2')).toBeNull()
})

it('previews the selected owner and installation-wide designs from an organization catalogue', async () => {
  const preview = vi.spyOn(pieceLabelDesigns, 'preview').mockResolvedValue(new Blob())
  const catalogue = await pieceLabelDesigns.list(2)
  const spec = catalogue.designs[0].spec
  vi.mocked(pieceLabelDesigns.list).mockResolvedValue({ ...catalogue, can_share: true, designs: [
    { id: '3', name: 'Owned', builtin: false, editable: true, org_id: 3, spec },
    { id: '4', name: 'Shared', builtin: false, editable: true, org_id: null, spec },
  ] })
  mount(<LabelDesigner subject="piece" audience="admin" orgId={2} />)
  await screen.findByRole('option', { name: 'Owned' })
  for (const [id, scope] of [['3', 3], ['4', 0]] as const) {
    fireEvent.change(screen.getByLabelText('Design'), { target: { value: id } })
    await waitFor(() => expect(preview).toHaveBeenLastCalledWith(spec, '', scope, expect.any(AbortSignal)))
  }
})

it('omits the designer entry along with serial settings without traceability', () => {
  access.licensed = false
  mount(<TraceabilityPanel />)
  expect(screen.queryByText('Serial numbers')).toBeNull()
  expect(screen.queryByText('Serial label designs')).toBeNull()
})

it('navigates to the serial designer through the router', async () => {
  vi.spyOn(serialSequences, 'list').mockResolvedValue([])
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/settings']}>
    <Routes><Route path="/settings" element={<SerialNumberSettings />} /><Route path="/jobs" element={<Jobs />} /></Routes>
  </MemoryRouter></QueryClientProvider>)
  fireEvent.click(screen.getByText('Serial numbers'))
  fireEvent.click(await screen.findByRole('link', { name: 'Serial label designs' }))
  expect(await screen.findByRole('heading', { name: 'Serial label designer' })).toBeVisible()
})
