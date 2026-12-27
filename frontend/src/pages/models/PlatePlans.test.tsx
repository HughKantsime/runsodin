import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import * as client from '../../api/client'
import { platePlans, type Plate, type PlatePlan } from '../../api/platePlans'
import OrgContext from '../../contexts/OrgContext'
import ProGate from '../../components/shared/ProGate'
import Models from './Models'
import PlatePlans from './PlatePlans'

const access = vi.hoisted(() => ({ licensed: true, manage: true }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: (key: string) => access.licensed && key === 'plate_planner' }) }))
vi.mock('../../permissions', () => ({
  canDo: (action: string) => action !== 'plate_plans.manage' || access.manage,
  canAccessPage: () => true, getCurrentUser: () => ({ role: 'operator' }),
}))

const id = '0123abcd9876543210abcdef12345678'
const detail = '/plate-plans/' + id
const tie = detail + '/plates/1/sliced'
const box = { name: 'Clip', object: '1', w: 30, d: 20, h: 12.34 }
const original: PlatePlan = {
  id, revision: 3, name: 'Clips', printer_id: 7, printer_available: true, printer_model: 'XL', bed_x_mm: 250, bed_y_mm: 180,
  spacing_mm: 5, margin_mm: 5, updated_at: '2026-12-19 10:00:00.123456',
  items: [{ ...box, available: true, count: 2, print_file_id: 11 }],
  layout: [{ plate: 1, sliced_print_file_id: null, placements: [
    { key: '11:1', copy: 1, x: 5, y: 5, w: 30, d: 20, rotated: false },
    { key: '11:1', copy: 2, x: 40, y: 15, w: 20, d: 30, rotated: true },
  ] }],
}
const files = [{ id: 11, filename: 'clips.3mf' }, { id: 12, filename: 'return.gcode' }, { id: 13, filename: 'other.3mf' }]
let plan: PlatePlan
let list: PlatePlan[]
let refusal: string
let busy: boolean
let boundPrinter: number | undefined
const writes: { path: string; method: string; body: unknown }[] = []
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status })
const network = vi.fn(async (url: string, options: RequestInit) => {
  const path = url.slice(4).split('?')[0]
  const method = options.method || 'GET'
  const body = options.body && JSON.parse(String(options.body))
  if (method !== 'GET') {
    writes.push({ path, method, body })
    if (refusal) return json({ detail: refusal }, method === 'PUT' ? 409 : 422)
    if (method === 'PUT') plan = { ...plan, name: body.name, revision: plan.revision + 1 }
    if (path === tie) {
      plan = { ...plan, updated_at: '2026-12-20 10:00:00', layout: [{ ...plan.layout[0], sliced_print_file_id: body.print_file_id ?? null }] }
    }
    if (path === detail && method === 'DELETE') { list = []; return new Response(null, { status: 204 }) }
    if (path === '/print-files/12/schedule') return json({ id: 3 })
    return json(plan)
  }
  if (path === '/plate-plans') return json(list)
  if (path === detail) return json(plan)
  if (path === '/printers') {
    const org = new URL(url, 'http://localhost').searchParams.get('org_id')
    return json([
      { id: 7, name: 'West', bed_x_mm: 250, bed_y_mm: 180, is_active: true, api_type: 'moonraker', org_id: 1 },
      { id: 8, name: 'East', is_active: true, api_type: 'moonraker', org_id: 2 },
    ].filter(p => !org || p.org_id === Number(org)))
  }
  if (path === '/print-files') return json(files)
  if (path === '/print-files/12') return json({ ...files[1], target_printer_id: boundPrinter })
  if (path === '/print-files/12/footprints') return json({ footprints: [], reason: 'This file has no model geometry.' })
  if (path === '/print-files/13/footprints') return json({ footprints: [{ ...box, name: 'Bracket' }], reason: null })
  if (path === '/print-files/11/footprints') return busy ? json({ detail: 'Busy' }, 429)
    : json({ footprints: [box, { ...box, name: 'Cap', object: '2' }], reason: null })
  return json([])
})

function mount(path = '/plate-plans', orgId: number | null = null, qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  qc.setQueryDefaults(['auth', 'me'], { queryFn: async () => ({ role: 'operator' }) })
  const planner = <ProGate feature="plate_planner"><PlatePlans /></ProGate>
  const app = <QueryClientProvider client={qc}><MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/" element={<p>Home</p>} />
      <Route path="/models" element={<Models />} />
      <Route path="/plate-plans" element={planner} />
      <Route path="/plate-plans/:id" element={planner} />
    </Routes>
  </MemoryRouter></QueryClientProvider>
  const inOrg = (id: number | null) => <OrgContext.Provider value={{ orgId: id, orgName: null, isAdmin: true, orgs: [], loading: false, switchOrg: vi.fn() }}>{app}</OrgContext.Provider>
  const view = render(inOrg(orgId))
  return (id: number) => view.rerender(inOrg(id))
}
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const change = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } })
async function pick(file: number) {
  await screen.findByRole('option', { name: /clips.3mf/ })
  change('Choose a print file', String(file))
}

beforeEach(() => {
  access.licensed = access.manage = true
  plan = structuredClone(original)
  list = [plan]
  writes.length = 0
  refusal = ''
  busy = false
  boundPrinter = undefined
  vi.stubGlobal('fetch', network)
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.clearAllMocks() })

it.each(['licensed', 'manage'] as const)('hides the Models action and blocks both routes without %s', async key => {
  access[key] = false
  mount('/models')
  expect(screen.queryByRole('link', { name: 'Plate plans' })).toBeNull()
  cleanup()
  for (const path of [detail, '/plate-plans']) {
    mount(path)
    expect(await screen.findByText(key === 'licensed' ? 'Pro Feature' : 'Home')).toBeVisible()
    cleanup()
  }
  expect(network.mock.calls.some(([url]) => url.includes('plate-plans'))).toBe(false)
})

it('opens the list from Models and confirms deletion before showing the empty state', async () => {
  mount('/models')
  fireEvent.click(screen.getByRole('link', { name: 'Plate plans' }))
  expect(await screen.findByRole('heading', { name: /Plate plans Experimental/ })).toBeVisible()
  expect(await screen.findByText('West')).toBeVisible()
  expect(screen.getByRole('link', { name: 'Clips' })).toHaveClass('phone-link')
  expect(screen.getByText('Plates · 1')).toHaveTextContent('Copies · 2')
  expect(screen.getByText('Sliced 0 of 1 plates')).toBeVisible()
  expect(screen.getByText(/Last changed/)).toBeVisible()
  click('Delete')
  expect(writes).toHaveLength(0)
  fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Delete' }))
  expect(await screen.findByText('No plate plans yet')).toBeVisible()
  expect(writes[0]).toMatchObject({ method: 'DELETE', path: detail })
  expect(screen.getByRole('button', { name: 'New plan' })).toBeVisible()
})

it('keeps a plan editable and downloadable without offering ties or queueing when its printer is unavailable', async () => {
  const message = "This plan's printer is no longer available. Rebuild the plan for another printer."
  plan.printer_available = false
  plan.printer_id = null
  plan.layout[0].sliced_print_file_id = 12
  mount()
  expect(await screen.findByText(message)).toBeVisible()
  expect(screen.queryByText('XL')).toBeNull()
  expect(screen.getByRole('button', { name: 'Delete' })).toBeEnabled()
  fireEvent.click(screen.getByRole('link', { name: 'Clips' }))
  expect(await screen.findByText('return.gcode')).toBeVisible()
  expect(screen.getByText(message, { exact: false })).toHaveTextContent('250 × 180 mm')
  expect(screen.queryByRole('link', { name: 'Queue this file' })).toBeNull()
  expect(screen.getByRole('button', { name: 'Download project (.3mf)' })).toBeEnabled()
  click('Untie')
  await waitFor(() => expect(screen.queryByText('Untie')).toBeNull())
  expect(screen.queryByText('Tie a sliced file')).toBeNull()
  click('Edit plan')
  expect(screen.getByLabelText('Printer')).toHaveValue('')
  await screen.findByRole('option', { name: 'West' })
  change('Printer', '7')
  expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled()
})

it('loads footprints, retries a busy file, skips blanks and sends integer copies after an inline refusal', async () => {
  list = []
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'New plan' }))
  change('Name', 'Clips')
  await screen.findByRole('option', { name: 'East' })
  change('Printer', '8')
  expect(screen.getByText("Set this printer's bed size first")).toBeVisible()
  expect(screen.getByRole('link', { name: 'Edit Printer' })).toHaveAttribute('href', '/printers?edit=8')
  change('Printer', '7')
  await pick(12)
  expect(await screen.findByText('This file has no model geometry.')).toBeVisible()
  busy = true
  await pick(11)
  expect(await screen.findByText('ODIN is checking other files')).toBeVisible()
  busy = false
  click('Retry')
  expect(await screen.findAllByText('30 × 20 × 12.3 mm')).toHaveLength(2)
  change('Copies of Clip', '1.5')
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
  change('Copies of Clip', '2')
  refusal = 'Clip does not fit.'
  click('Save')
  expect(await screen.findByRole('alert')).toHaveTextContent(refusal)
  expect(writes[0]).toEqual({ method: 'POST', path: '/plate-plans', body: {
    name: 'Clips', printer_id: 7, spacing_mm: 5, margin_mm: 5, items: [{ print_file_id: 11, object: '1', count: 2 }],
  } })
  refusal = ''
  click('Save')
  expect(await screen.findByRole('img', { name: 'Plate 1' })).toBeVisible()
})

it('searches the library without submitting a valid plan on Enter', async () => {
  const user = userEvent.setup()
  mount(detail)
  fireEvent.click(await screen.findByRole('button', { name: 'Edit plan' }))
  await screen.findByRole('option', { name: 'West' })
  expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled()
  await user.type(screen.getByLabelText('Search library files'), 'clips')
  await waitFor(() => expect(network).toHaveBeenCalledWith('/api/print-files?limit=100&include_scheduled=true&q=clips', expect.anything()))
  network.mockClear()
  await user.keyboard('{Enter}')
  expect(network).not.toHaveBeenCalled()
  expect(screen.getByLabelText('Search library files')).toHaveValue('clips')
})

it('explains why saving is blocked until the plan printer’s organization is selected', async () => {
  const switchOrg = mount(detail, 2)
  fireEvent.click(await screen.findByRole('button', { name: 'Edit plan' }))
  await screen.findByRole('option', { name: 'East' })
  expect(screen.getByRole('alert')).toHaveTextContent("This plan uses another organization's printer, so select that organization to save changes.")
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
  switchOrg(1)
  await screen.findByRole('option', { name: 'West' })
  expect(screen.queryByRole('alert')).toBeNull()
  expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled()
})

it('sends the original version on edit, keeps the draft on conflict and reloads explicitly', async () => {
  mount(detail)
  fireEvent.click(await screen.findByRole('button', { name: 'Edit plan' }))
  await screen.findByRole('option', { name: 'West' })
  change('Name', 'Draft')
  plan = { ...plan, name: 'Someone else', updated_at: '2026-12-21 01:02:03' }
  refusal = 'This plan changed. Refresh it and try again.'
  click('Save')
  expect(await screen.findByRole('alert')).toHaveTextContent(refusal)
  expect(screen.getByLabelText('Name')).toHaveValue('Draft')
  expect(writes[0]).toMatchObject({ method: 'PUT', path: detail, body: { name: 'Draft', expected_updated_at: original.updated_at, items: [{ count: 2 }] } })
  click('Reload the plan')
  expect(await screen.findByText('Someone else')).toBeVisible()
})

it('edits a linked plan with several sources and keeps selected copies when a file is picked again', async () => {
  plan.layout[0].sliced_print_file_id = 12
  mount(detail)
  fireEvent.click(await screen.findByRole('button', { name: 'Edit plan' }))
  expect(screen.getByText(/unties all sliced files/)).toBeVisible()
  change('Name', 'Updated clips')
  change('Spacing (mm)', '0')
  change('Margin (mm)', '3.5')
  await pick(11)
  await screen.findByLabelText('Copies of Cap')
  expect(screen.getByLabelText('Copies of Clip')).toHaveValue(2)
  change('Search library files', 'other & more')
  await waitFor(() => expect(network).toHaveBeenCalledWith('/api/print-files?limit=100&include_scheduled=true&q=other%20%26%20more', expect.anything()))
  await pick(13)
  await screen.findByLabelText('Copies of Bracket')
  change('Copies of Bracket', '3')
  click('Save')
  expect(await screen.findByText('Updated clips')).toBeVisible()
  expect(writes[0].body).toEqual({
    name: 'Updated clips', printer_id: 7, spacing_mm: 0, margin_mm: 3.5, expected_updated_at: original.updated_at,
    items: [{ print_file_id: 11, object: '1', count: 2 }, { print_file_id: 13, object: '1', count: 3 }],
  })
})

it('numbers shallow and narrow parts to match the table without shrinking their labels', async () => {
  plan.items.push({ ...box, object: '2', name: 'Enclosure', w: 80, d: 120, available: true, count: 1, print_file_id: 11 })
  plan.layout[0].placements.unshift({ key: '11:2', copy: 1, x: 5, y: 50, w: 120, d: 80, rotated: true })
  mount(detail)
  const svg = await screen.findByRole('img', { name: 'Plate 1' })
  const labels = [...svg.querySelectorAll('text')]
  expect(labels.slice(1).map(label => label.textContent)).toEqual(['2', '3'])
  expect([...labels[0].querySelectorAll('tspan')].map(line => line.textContent)).toEqual(['Enclosure', '#1 ↻'])
  for (const label of labels) expect(Number(label.getAttribute('font-size'))).toBe(plan.bed_x_mm / 24)
  for (const label of labels.slice(1)) {
    expect(label).toHaveAttribute('paint-order', 'stroke')
    expect(label).toHaveAttribute('stroke', 'var(--brand-surface)')
  }
  expect([...svg.querySelectorAll('g > title')].map(title => title.textContent)).toEqual([
    '1. Enclosure #1 ↻', '2. Clip #1', '3. Clip #2 ↻',
  ])
  const cells = screen.getByRole('table').querySelectorAll('tbody td:first-child')
  expect([...cells].map(cell => cell.textContent)).toEqual(['1. Enclosure', '2. Clip', '3. Clip'])
})

function drawPlate(placements: Partial<Plate['placements'][number]>[]) {
  plan.bed_x_mm = 240 // Font size 10, character width 6, two-line depth 26.
  plan.layout[0].placements = placements.map((part, index) => ({
    key: '11:1', copy: index + 1, x: 20, y: 20, w: 2, d: 2, rotated: false, ...part,
  }))
  mount(detail)
  return screen.findByRole('img', { name: 'Plate 1' })
}

it('shows a name at exactly four characters wide and 2.6 lines deep, and numbers just below either limit', async () => {
  const svg = await drawPlate([{ w: 24, d: 26 }, { x: 60, w: 23.99, d: 26 }, { x: 100, w: 24, d: 25.99 }])
  const labels = [...svg.querySelectorAll('text')]
  expect([...labels[0].querySelectorAll('tspan')].map(line => line.textContent)).toEqual(['Clip', '#1'])
  expect(labels.slice(1).map(label => label.textContent)).toEqual(['2', '3'])
})

it('includes the ellipsis within the name character limit', async () => {
  plan.items[0].name = 'Enclosure'
  const svg = await drawPlate([{ w: 30, d: 26 }])
  expect(svg.querySelector('tspan')?.textContent).toBe('Encl…')
})

it('requires room for all five characters of the rotated copy 10 line', async () => {
  const svg = await drawPlate([{ w: 24, d: 26, copy: 10, rotated: true }])
  expect(svg.querySelector('text')?.textContent).toBe('1')
  expect(svg.querySelector('title')).toHaveTextContent('1. Clip #10 ↻')
})

it('keeps three-digit numbers inside opposite corners of the bed, including the stroke', async () => {
  const parts = Array.from({ length: 99 }, (_, i) => ({ x: 20 + i % 11 * 18, y: 20 + Math.floor(i / 11) * 16 }))
  const svg = await drawPlate([...parts, { x: 0, y: 178 }, { x: 238, y: 0 }])
  const labels = [...svg.querySelectorAll('text')]
  const halfWidth = 9 + 10 / 6
  const halfHeight = 5 + 10 / 6
  for (const [number, x, y] of [[100, halfWidth, halfHeight], [101, 240 - halfWidth, 180 - halfHeight]]) {
    const label = labels.find(node => node.textContent === String(number))!
    expect(Number(label.getAttribute('x'))).toBeCloseTo(x)
    expect(Number(label.getAttribute('y'))).toBeCloseTo(y)
  }
})

it('omits an overlapping number but keeps both rectangles, tooltips and numbered table rows', async () => {
  const svg = await drawPlate([{ x: 20 }, { x: 23 }])
  expect([...svg.querySelectorAll('text')].map(label => label.textContent)).toEqual(['1'])
  expect(svg.querySelectorAll('rect')).toHaveLength(2)
  expect([...svg.querySelectorAll('g > title')].map(title => title.textContent)).toEqual(['1. Clip #1', '2. Clip #2'])
  const table = within(screen.getByRole('table'))
  expect(table.getByRole('row', { name: '1. Clip 1 No' })).toBeVisible()
  expect(table.getByRole('row', { name: '2. Clip 2 No' })).toBeVisible()
})

it('skips numbers that reach an earlier named part but always draws later names', async () => {
  const svg = await drawPlate([{ w: 24, d: 26 }, { x: 45 }, { x: 77 }, { x: 80, w: 24, d: 26 }])
  expect([...svg.querySelectorAll('text')].map(label => label.textContent)).toEqual(['Clip#1', '3', 'Clip#4'])
})

it('paints all part rectangles before any name or number label', async () => {
  const svg = await drawPlate([{ w: 24, d: 26 }, { x: 60 }])
  expect([...svg.querySelectorAll('rect, text')].map(node => node.localName)).toEqual(['rect', 'rect', 'text', 'text'])
})

it('plots bed units from the lower left, lists each copy and downloads the revision through the helper', async () => {
  const download = vi.spyOn(client, 'downloadBlob').mockResolvedValue(undefined)
  mount(detail)
  const svg = await screen.findByRole('img', { name: 'Plate 1' })
  expect(svg).toHaveAttribute('viewBox', '0 0 250 180')
  expect([...svg.querySelectorAll('rect')].map(r => ['x', 'y', 'width', 'height'].map(k => Number(r.getAttribute(k))))).toEqual([[5, 155, 30, 20], [40, 135, 20, 30]])
  expect(svg.querySelectorAll('title')[1]).toHaveTextContent('2. Clip #2 ↻')
  const table = screen.getByRole('table')
  expect(within(table).getAllByRole('columnheader').every(h => h.getAttribute('scope') === 'col')).toBe(true)
  expect(within(table).getByRole('row', { name: '2. Clip 2 Yes' })).toBeVisible()
  click('Download project (.3mf)')
  await waitFor(() => expect(download).toHaveBeenCalledWith(detail + '/plates/1/project.3mf', 'odin-plan-0123abcd-r3-plate-1.3mf'))
  expect(screen.getByText(/Keep the start.*odin-plan-0123abcd-r3-plate-1/)).toBeVisible()
})

it('shows a rejected tie and versions both tie and untie', async () => {
  mount(detail)
  fireEvent.click(await screen.findByText('Tie a sliced file'))
  refusal = 'This file has not been sliced.'
  await pick(11)
  expect(await screen.findByRole('alert')).toHaveTextContent(refusal)
  refusal = ''
  await pick(12)
  expect(await screen.findByText('return.gcode')).toBeVisible()
  expect(writes[1]).toEqual({ method: 'POST', path: tie, body: { print_file_id: 12, expected_updated_at: original.updated_at } })
  const version = plan.updated_at
  click('Untie')
  expect(await screen.findByText('Tie a sliced file')).toBeVisible()
  expect(writes[2]).toEqual({ method: 'DELETE', path: tie, body: { expected_updated_at: version } })
})

it.each(['tie', 'untie'])('disables editing while a %s is pending and refreshes the plan afterward', async action => {
  if (action === 'untie') plan.layout[0].sliced_print_file_id = 12
  let finish: (updated: PlatePlan) => void
  vi.spyOn(platePlans, 'tie').mockReturnValue(new Promise(resolve => { finish = resolve }))
  mount(detail)
  const edit = await screen.findByRole('button', { name: 'Edit plan' })
  if (action === 'tie') {
    click('Tie a sliced file')
    await pick(12)
  } else click('Untie')
  await waitFor(() => expect(edit).toBeDisabled())
  const updated = structuredClone(plan)
  updated.layout[0].sliced_print_file_id = action === 'tie' ? 12 : null
  finish(updated)
  await screen.findByText(action === 'tie' ? 'Untie' : 'Tie a sliced file')
  expect(edit).toBeEnabled()
})

it('keeps a draft opened before the pending untie reached the edit button', async () => {
  plan.layout[0].sliced_print_file_id = 12
  mount(detail)
  fireEvent.click(await screen.findByRole('button', { name: 'Untie' }))
  click('Edit plan')
  change('Name', 'Draft')
  await screen.findByRole('option', { name: 'West' })
  expect(writes[0]).toMatchObject({ method: 'DELETE', path: tie })
  expect(screen.getByLabelText('Name')).toHaveValue('Draft')
  click('Cancel')
  expect(screen.getByText('Tie a sliced file')).toBeVisible()
})

it('queues the exact tied file in the library dialog only after confirmation, with the plan printer selected', async () => {
  plan.layout[0].sliced_print_file_id = 12
  mount(detail)
  fireEvent.click(await screen.findByRole('link', { name: 'Queue this file' }))
  const dialog = within(await screen.findByRole('dialog', { name: 'Schedule Print' }))
  expect(dialog.getByText('return.gcode')).toBeVisible()
  expect(await dialog.findByRole('button', { name: 'West' })).toHaveClass('text-[var(--brand-primary)]')
  expect(dialog.queryByText(/This plan was made for/)).toBeNull()
  fireEvent.click(dialog.getByRole('button', { name: 'Auto-assign' }))
  expect(dialog.getByText('This plan was made for West, but Auto-assign is selected.')).toBeVisible()
  fireEvent.click(dialog.getByRole('button', { name: 'West' }))
  expect(dialog.queryByText(/This plan was made for/)).toBeNull()
  expect(writes).toHaveLength(0)
  fireEvent.click(dialog.getByRole('button', { name: 'Create Job' }))
  await waitFor(() => expect(network).toHaveBeenCalledWith('/api/print-files/12/schedule?printer_id=7', expect.objectContaining({ method: 'POST', body: '{"hold":false}' })))
})

it('names the plan printer and the different printer required by the tied file before confirmation', async () => {
  plan.layout[0].sliced_print_file_id = 12
  boundPrinter = 8
  mount(detail)
  fireEvent.click(await screen.findByRole('link', { name: 'Queue this file' }))
  const dialog = within(await screen.findByRole('dialog', { name: 'Schedule Print' }))
  expect(await dialog.findByText('This plan was made for West, but East is selected.')).toBeVisible()
  expect(dialog.getByRole('button', { name: 'East' })).toHaveClass('text-[var(--brand-primary)]')
  expect(writes).toHaveLength(0)
  fireEvent.click(dialog.getByRole('button', { name: 'Create Job' }))
  await waitFor(() => expect(network).toHaveBeenCalledWith('/api/print-files/12/schedule?printer_id=8', expect.objectContaining({ method: 'POST' })))
})

it('rechecks a cached plan printer missing from the active list and waits for a new choice', async () => {
  plan.layout[0].sliced_print_file_id = 12
  plan.printer_id = 9
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30000 } } })
  qc.setQueryData(['printers', 'active'], [{ id: 9, name: 'North', is_active: true }])
  mount(detail, null, qc)
  fireEvent.click(await screen.findByRole('link', { name: 'Queue this file' }))
  const dialog = within(await screen.findByRole('dialog', { name: 'Schedule Print' }))
  expect(await dialog.findByText('This plan was made for printer #9, which is unavailable.')).toBeVisible()
  expect(dialog.getByRole('button', { name: 'Create Job' })).toBeDisabled()
  fireEvent.click(dialog.getByRole('button', { name: 'West' }))
  expect(dialog.getByRole('button', { name: 'Create Job' })).toBeEnabled()
  expect(writes).toHaveLength(0)
})

it('replaces downloads with a rebuild action and omits deleted items from the new draft', async () => {
  plan.items[0].available = false
  mount(detail)
  expect(await screen.findAllByText('File deleted')).toHaveLength(2)
  expect(screen.queryByText('Download project (.3mf)')).toBeNull()
  click('Rebuild the plan')
  expect(screen.queryByLabelText('Copies of Clip')).toBeNull()
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
})
