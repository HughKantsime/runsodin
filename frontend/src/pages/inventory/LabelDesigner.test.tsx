import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import LabelDesigner from './LabelDesigner'
import PrintLabelSheets from '../../components/inventory/PrintLabelSheets'
import * as permissions from '../../permissions'
import { labelDesigns, type Design, type Designs, type Layout } from '../../api/labelDesigns'

const blank: Layout = { page: { width: 50, height: 25 }, elements: [] }
const builtin: Design = { id: 'small', name: 'Small', spec: blank, editable: false, builtin: true, org_id: null }
let catalogue: Designs
let client: QueryClient
beforeEach(() => {
  catalogue = { org_id: 1, can_share: true, designs: [builtin], fields: ['spool.id'], shared_fields: ['spool.id'] }
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(labelDesigns, 'list').mockImplementation(async () => ({ ...catalogue }))
  vi.spyOn(labelDesigns, 'preview').mockResolvedValue(new Blob(['png']))
  vi.stubGlobal('URL', class extends URL { static createObjectURL() { return 'blob:preview' }; static revokeObjectURL() {} })
})
afterEach(() => { cleanup(); client.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

function show(content: React.ReactNode) {
  render(<QueryClientProvider client={client}><MemoryRouter>{content}</MemoryRouter></QueryClientProvider>)
}
const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))

it('creates a layout in millimetres, previews unsaved changes, updates and deletes it', async () => {
  catalogue.org_id = 2
  const save = vi.spyOn(labelDesigns, 'create').mockImplementation(async (name, spec) => {
    const row = { id: '7', name, spec, editable: true, builtin: false, org_id: 2 }
    catalogue.designs = [builtin, row]
    return row
  })
  const update = vi.spyOn(labelDesigns, 'update').mockImplementation(async (id, name, spec) => ({ ...catalogue.designs[1], name, spec }))
  const remove = vi.spyOn(labelDesigns, 'remove').mockResolvedValue()
  show(<LabelDesigner audience="one" orgId={2} spools={[{ id: 2 }, { id: 3 }]} />)
  await screen.findByRole('option', { name: 'Small (built-in)' })
  expect(labelDesigns.list).toHaveBeenCalledWith(2)
  change('Design name', 'Shelf')
  click('Add text')
  change('Label text', 'Roll ')
  change('Insert field', 'spool.id')
  change('Width (mm)', '24')
  change('Left (mm)', '3')
  change('Top (mm)', '2')
  change('Alignment', 'right')
  fireEvent.click(screen.getByLabelText('Bold'))
  change('Font size (points)', '8')
  click('Add QR code')
  change('QR code opens', 'page')
  click('Add color swatch')
  click('Add line')
  change('Element', '0')
  fireEvent.click(screen.getByLabelText('Arrange labels on a sheet'))
  change('Paper size', 'a4')
  change('Rows', '3')
  change('Preview spool', '3')
  const wanted = expect.objectContaining({
    page: expect.objectContaining({ sheet: expect.objectContaining({ paper: 'a4', rows: 3 }) }),
    elements: [expect.objectContaining({ template: 'Roll {spool.id}', align: 'right', bold: true, font_size: 8, width: 24, x: 3, y: 2 }),
      expect.objectContaining({ type: 'qr', payload: 'page' }), expect.objectContaining({ type: 'swatch' }), expect.objectContaining({ type: 'line' })],
  })
  await waitFor(() => expect(labelDesigns.preview).toHaveBeenCalledWith(wanted, 3, { orgId: 2, shared: false }, expect.any(AbortSignal)))
  expect(await screen.findByAltText('Printed label preview')).toHaveAttribute('src', 'blob:preview')
  click('Save design')
  await waitFor(() => expect(save).toHaveBeenCalledWith('Shelf', wanted, 2))
  await screen.findByRole('option', { name: 'Shelf' })
  change('Design name', 'Renamed')
  click('Remove element')
  click('Save design')
  await waitFor(() => expect(update).toHaveBeenCalledWith('7', 'Renamed', expect.objectContaining({ elements: expect.any(Array) })))
  click('Delete design'); click('Confirm delete')
  await waitFor(() => expect(remove).toHaveBeenCalledWith('7'))
})

it.each([true, false])('offers shared ownership according to can_share=%s', async canShare => {
  catalogue.can_share = canShare
  show(<LabelDesigner audience="one" orgId={1} spools={[]} />)
  await screen.findByRole('option', { name: 'Small (built-in)' })
  expect(!!screen.queryByRole('checkbox', { name: 'Share with all organizations' })).toBe(canShare)
})

it('shows a built-in preview and keeps its layout read-only', async () => {
  show(<LabelDesigner audience="one" spools={[{ id: 2 }]} />)
  await screen.findByRole('option', { name: 'Small (built-in)' })
  change('Design', 'small')
  expect(screen.getByLabelText('Label width (mm)')).toBeDisabled()
  expect(screen.queryByRole('button', { name: 'Save design' })).toBeNull()
  expect(screen.getByAltText('Printed label preview')).toHaveAttribute('src', expect.stringContaining('design_id=small&spool_ids=2'))
})

it('moves and resizes an element by dragging the preview handles', async () => {
  show(<LabelDesigner audience="one" spools={[]} />)
  await screen.findByRole('option', { name: 'Small (built-in)' })
  click('Add QR code')
  const canvas = screen.getByLabelText('Label preview')
  vi.spyOn(canvas, 'getBoundingClientRect').mockReturnValue({ width: 508, height: 254 } as DOMRect)
  function drag(name: string, x: number, y: number) {
    const handle = screen.getByRole('button', { name })
    handle.setPointerCapture = vi.fn()
    fireEvent.pointerDown(handle, { button: 0, pointerId: 1, pointerType: 'mouse', clientX: 0, clientY: 0 })
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: x, clientY: y })
    fireEvent.lostPointerCapture(handle)
  }
  drag('Move element 1', 50, 20)
  expect(screen.getByLabelText('Left (mm)')).toHaveValue(5)
  expect(screen.getByLabelText('Top (mm)')).toHaveValue(2)
  drag('Resize element 1', 40, 10)
  expect(screen.getByLabelText('Width (mm)')).toHaveValue(19)
  expect(screen.getByLabelText('Height (mm)')).toHaveValue(16)
  change('Width (mm)', '15.124')
  change('Height (mm)', '15.124')
  drag('Move element 1', 999, 999)
  expect(screen.getByLabelText('Left (mm)')).toHaveValue(50.8 - 15.124)
  expect(screen.getByLabelText('Top (mm)')).toHaveValue(25.4 - 15.124)
  change('Left (mm)', '15.124')
  change('Top (mm)', '15.124')
  drag('Resize element 1', 999, 999)
  expect(screen.getByLabelText('Width (mm)')).toHaveValue(50.8 - 15.124)
  expect(screen.getByLabelText('Height (mm)')).toHaveValue(25.4 - 15.124)
})

it('prints every selected spool at the saved physical page size', async () => {
  catalogue.designs.push({ ...builtin, id: '7', name: 'Shelf', builtin: false, editable: true })
  show(<PrintLabelSheets audience="one" orgId={2} ids={[51, 52]} />)
  await screen.findByRole('option', { name: 'Shelf' })
  change('Label design', '7')
  expect(screen.getByText('Open label sheet 1 (2 labels)')).toHaveAttribute('href', expect.stringContaining('design_id=7&spool_ids=51,52&format=pdf'))
  const pages = vi.fn(async () => new Response(new Blob(['page'], { type: 'image/png' })))
  vi.stubGlobal('fetch', pages)
  const print = vi.fn()
  const append = document.body.appendChild.bind(document.body)
  vi.spyOn(document.body, 'appendChild').mockImplementation(node => {
    const result = append(node)
    if (node instanceof HTMLIFrameElement) {
      const frame = node.contentWindow as Window & typeof globalThis
      frame.HTMLImageElement.prototype.decode = vi.fn().mockResolvedValue(undefined)
      frame.print = print
      frame.focus = vi.fn()
    }
    return result
  })
  click('Print 1')
  await waitFor(() => expect(print).toHaveBeenCalledOnce())
  const doc = (screen.getByTitle('Printable spool labels') as HTMLIFrameElement).contentDocument!
  expect(doc.head.textContent).toContain('@page {size:50mm 25mm;margin:0}')
  expect(doc.images).toHaveLength(2)
  for (const page of [1, 2]) expect(pages).toHaveBeenCalledWith(
    `/api/spools/labels/render?design_id=7&spool_ids=51,52&format=png&page=${page}&org_id=2`, expect.anything())
})

it('moves and resizes with arrow keys, fine steps and edge limits', async () => {
  show(<LabelDesigner audience="one" spools={[]} />)
  await screen.findByRole('option', { name: 'Small (built-in)' })
  click('Add QR code')
  function arrow(control: string, key: string, shiftKey = false) {
    const handle = screen.getByRole('button', { name: control + ' element 1' })
    handle.focus()
    fireEvent.keyDown(handle, { key, shiftKey })
  }
  arrow('Move', 'ArrowRight')
  arrow('Move', 'ArrowDown', true)
  expect(screen.getByLabelText('Left (mm)')).toHaveValue(1)
  expect(screen.getByLabelText('Top (mm)')).toHaveValue(0.1)
  arrow('Move', 'ArrowUp')
  expect(screen.getByLabelText('Top (mm)')).toHaveValue(0)
  arrow('Resize', 'ArrowLeft', true)
  arrow('Resize', 'ArrowDown')
  expect(screen.getByLabelText('Width (mm)')).toHaveValue(14.9)
  expect(screen.getByLabelText('Height (mm)')).toHaveValue(16)
  change('Width (mm)', '49.8')
  arrow('Resize', 'ArrowRight')
  expect(screen.getByLabelText('Width (mm)')).toHaveValue(49.8)
})

it('uses integer sheet counts from 1 to 30 in the saved layout', async () => {
  const save = vi.spyOn(labelDesigns, 'create').mockResolvedValue(builtin)
  show(<LabelDesigner audience="one" spools={[]} />)
  await screen.findByRole('option', { name: 'Small (built-in)' })
  change('Design name', 'Sheet')
  fireEvent.click(screen.getByLabelText('Arrange labels on a sheet'))
  for (const label of ['Rows', 'Columns']) {
    const input = screen.getByLabelText(label)
    expect(input).toHaveAttribute('min', '1')
    expect(input).toHaveAttribute('max', '30')
    expect(input).toHaveAttribute('step', '1')
  }
  change('Rows', '2.5')
  change('Columns', '0')
  click('Save design')
  await waitFor(() => expect(save).toHaveBeenCalledWith('Sheet', expect.objectContaining({
    page: expect.objectContaining({ sheet: expect.objectContaining({ rows: 2, columns: 1 }) }),
  }), 1))
})

it('allows sheet counts to be cleared and retyped and clamps on blur', async () => {
  const user = userEvent.setup()
  show(<LabelDesigner audience="one" spools={[{ id: 51 }]} />)
  await screen.findByRole('option', { name: 'Small (built-in)' })
  await user.click(screen.getByLabelText('Arrange labels on a sheet'))
  for (const label of ['Rows', 'Columns']) {
    const input = screen.getByLabelText(label)
    await user.clear(input)
    expect(input).toHaveValue(null)
    await user.type(input, '2')
    expect(input).toHaveValue(2)
  }
  await user.clear(screen.getByLabelText('Rows'))
  await user.type(screen.getByLabelText('Rows'), '31')
  expect(screen.getByLabelText('Rows')).toHaveValue(31)
  // While 31 is being edited, the preview keeps the last valid keystroke, 3.
  await waitFor(() => expect(labelDesigns.preview).toHaveBeenLastCalledWith(expect.objectContaining({
    page: expect.objectContaining({ sheet: expect.objectContaining({ rows: 3, columns: 2 }) }),
  }), 51, expect.anything(), expect.any(AbortSignal)))
  await user.tab()
  expect(screen.getByLabelText('Rows')).toHaveValue(30)
})

it.each([true, false])('shows the print dialog designer link according to spools.edit=%s', async canEdit => {
  vi.spyOn(permissions, 'canDo').mockImplementation(action => action === 'spools.edit' && canEdit)
  show(<PrintLabelSheets audience="one" ids={[51]} />)
  await screen.findByRole('option', { name: 'Small (built-in)' })
  const link = screen.queryByRole('link', { name: 'Label designer' })
  if (canEdit) expect(link).toHaveAttribute('href', '/spools?view=label-designer')
  else expect(link).toBeNull()
  expect(screen.queryByRole('alert')).toBeNull()
})

it('shows the maximum for an oversized printable file', async () => {
  catalogue.designs.push({ ...builtin, id: '7', name: 'Large layout', max_labels_per_request: 7 })
  show(<PrintLabelSheets audience="one" ids={Array.from({ length: 8 }, (_, i) => i + 1)} />)
  await screen.findByRole('option', { name: 'Large layout (built-in)' })
  change('Label design', '7')
  expect(screen.getByText('Print fewer labels at a time: this design allows 7 per request.')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: /Open label sheet/ })).toBeNull()
})

it('displays the render refusal returned by the server', async () => {
  const detail = 'Print fewer labels at a time: this design allows 7 per request.'
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ detail }, { status: 422 })))
  show(<PrintLabelSheets audience="one" ids={[51]} />)
  await screen.findByRole('option', { name: 'Small (built-in)' })
  change('Label design', 'small')
  click('Print 1')
  expect(await screen.findByRole('alert')).toHaveTextContent(detail)
})

it('opens an organization design from All Organizations using its fields and sample spools', async () => {
  const spec: Layout = { ...blank, elements: [{ type: 'text', x: 0, y: 0, width: 10, height: 10,
    template: '', align: 'left', font_size: 8, bold: false }] }
  catalogue.org_id = null
  catalogue.designs.push({ ...builtin, spec, id: '8', name: 'Org two', org_id: 2, editable: true, builtin: false })
  vi.mocked(labelDesigns.list).mockImplementation(async org => ({
    ...catalogue, org_id: org, fields: org === 2 ? ['spool.custom.rack'] : [],
  }))
  show(<LabelDesigner audience="all" spools={[{ id: 51, org_id: 1 }, { id: 52, org_id: 2 }]} />)
  await screen.findByRole('option', { name: 'Org two' })
  change('Design', '8')
  await screen.findByRole('option', { name: 'Spool · custom field · rack' })
  expect(screen.getByLabelText('Preview spool')).toHaveValue('52')
  await waitFor(() => expect(labelDesigns.preview).toHaveBeenCalledWith(spec, 52, { orgId: 2, shared: false }, expect.any(AbortSignal)))
})

it('sends the explicit owner on create and the selected organization on list and preview', async () => {
  vi.mocked(labelDesigns.list).mockRestore()
  vi.mocked(labelDesigns.preview).mockRestore()
  const request = vi.fn(async () => Response.json({}))
  vi.stubGlobal('fetch', request)
  for (const owner of [2, null]) {
    await labelDesigns.create('Shelf', blank, owner)
    expect(request).toHaveBeenLastCalledWith('/api/spools/labels/designs', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ name: 'Shelf', spec: blank, org_id: owner }),
    }))
  }
  await labelDesigns.list(2)
  expect(request).toHaveBeenLastCalledWith('/api/spools/labels/designs?org_id=2', expect.anything())
  await labelDesigns.preview(blank, 52, { orgId: 2, shared: false }, new AbortController().signal)
  expect(request).toHaveBeenLastCalledWith('/api/spools/labels/preview?spool_id=52&org_id=2', expect.anything())
})
