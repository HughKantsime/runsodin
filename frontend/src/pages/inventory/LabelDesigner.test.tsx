import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import LabelDesigner from './LabelDesigner'
import PrintLabelSheets from '../../components/inventory/PrintLabelSheets'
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
  const save = vi.spyOn(labelDesigns, 'create').mockImplementation(async (name, spec) => {
    const row = { id: '7', name, spec, editable: true, builtin: false, org_id: 1 }
    catalogue.designs = [builtin, row]
    return row
  })
  const update = vi.spyOn(labelDesigns, 'update').mockImplementation(async (id, name, spec) => ({ ...catalogue.designs[1], name, spec }))
  const remove = vi.spyOn(labelDesigns, 'remove').mockResolvedValue()
  show(<LabelDesigner audience="one" spools={[{ id: 2 }, { id: 3 }]} />)
  await screen.findByRole('option', { name: 'Small (built-in)' })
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
  await waitFor(() => expect(labelDesigns.preview).toHaveBeenCalledWith(wanted, 3, false, expect.any(AbortSignal)))
  expect(await screen.findByAltText('Printed label preview')).toHaveAttribute('src', 'blob:preview')
  click('Save design')
  await waitFor(() => expect(save).toHaveBeenCalledWith('Shelf', wanted, false))
  await screen.findByRole('option', { name: 'Shelf' })
  change('Design name', 'Renamed')
  click('Remove element')
  click('Save design')
  await waitFor(() => expect(update).toHaveBeenCalledWith('7', 'Renamed', expect.objectContaining({ elements: expect.any(Array) })))
  click('Delete design'); click('Confirm delete')
  await waitFor(() => expect(remove).toHaveBeenCalledWith('7'))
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
})

it('prints every selected spool at the saved physical page size', async () => {
  catalogue.designs.push({ ...builtin, id: '7', name: 'Shelf', builtin: false, editable: true })
  show(<PrintLabelSheets audience="one" ids={[51, 52]} />)
  await screen.findByRole('option', { name: 'Shelf' })
  change('Label design', '7')
  expect(screen.getByText('Open label sheet 1 (2 labels)')).toHaveAttribute('href', expect.stringContaining('design_id=7&spool_ids=51,52&format=pdf'))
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
  expect([...doc.images].map(i => i.getAttribute('src'))).toEqual([1, 2].map(page => `/api/spools/labels/render?design_id=7&spool_ids=51,52&format=png&page=${page}`))
})
