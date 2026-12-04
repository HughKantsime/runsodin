import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { OrderDetailModal } from '../orders/OrderModals'
import { serialSequences, type Sequence } from '../../api/serialSequences'
import TraceabilityPanel from './TraceabilityPanel'
import PieceSerials from './PieceSerials'

const access = vi.hoisted(() => ({ licensed: true }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: () => access.licensed }) }))
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'admin', group_id: 1 }) }))
vi.mock('../orders/MeasuredFilamentCost', () => ({ default: () => null }))
vi.mock('../../api/serialSequences', () => ({ serialSequences: { list: vi.fn(), preview: vi.fn(), edit: vi.fn(), create: vi.fn() } }))
const saved: Sequence = { id: 7, org_id: 1, scope_kind: 'all', scope_id: null, name: 'Widgets', prefix: 'W-', date_part: '',
  pad: 4, next_value: 1, reset: 'never', active: true }
afterEach(() => { cleanup(); vi.clearAllMocks(); access.licensed = true })

it('lists, previews, creates, edits and deactivates a sequence', async () => {
  vi.mocked(serialSequences.list).mockResolvedValue([])
  vi.mocked(serialSequences.preview).mockResolvedValue({ serials: ['W-0001', 'W-0002', 'W-0003'] })
  vi.mocked(serialSequences.create).mockResolvedValue(saved)
  vi.mocked(serialSequences.edit).mockImplementation(async (_, changes) => ({ ...saved, ...changes }))
  render(<TraceabilityPanel />, { wrapper: MemoryRouter })
  fireEvent.click(screen.getByText('Part traceability & certificates'))
  fireEvent.click(screen.getByText('Serial numbers'))
  await screen.findByText('No sequences yet.')
  fireEvent.click(screen.getByRole('button', { name: 'Add sequence' }))
  expect(screen.getByText(/WID-202612-0042/)).toBeInTheDocument()
  expect(screen.getByLabelText('Next number')).toHaveAttribute('max', String(Number.MAX_SAFE_INTEGER))
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Widgets' } })
  fireEvent.change(screen.getByLabelText('Prefix'), { target: { value: 'W-' } })
  expect(await screen.findByText('Next: W-0001, W-0002, W-0003')).toBeInTheDocument()
  expect(serialSequences.preview).toHaveBeenCalledWith(expect.objectContaining({ prefix: 'W-', org_id: 1 }), undefined)
  fireEvent.click(screen.getByText('Save sequence'))
  await screen.findByText('Widgets · All prints · Active')
  fireEvent.click(screen.getByText('Edit'))
  fireEvent.change(screen.getByLabelText('Next number'), { target: { value: '42' } })
  fireEvent.click(screen.getByText('Save sequence'))
  await waitFor(() => expect(serialSequences.edit).toHaveBeenCalledWith(7, expect.objectContaining({ next_value: 42 })))
  fireEvent.click(screen.getByText('Deactivate'))
  expect(await screen.findByText('Widgets · All prints · Inactive')).toBeInTheDocument()
})

it('can rename a sequence after its last counter was issued', async () => {
  const exhausted = { ...saved, next_value: Number.MAX_SAFE_INTEGER + 1 }
  vi.mocked(serialSequences.list).mockResolvedValue([exhausted])
  vi.mocked(serialSequences.edit).mockImplementation(async (_, changes) => ({ ...exhausted, ...changes }))
  render(<TraceabilityPanel />, { wrapper: MemoryRouter })
  fireEvent.click(screen.getByText('Part traceability & certificates'))
  fireEvent.click(screen.getByText('Serial numbers'))
  fireEvent.click(await screen.findByRole('button', { name: 'Edit' }))
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Finished' } })
  fireEvent.click(screen.getByText('Save sequence'))
  expect(await screen.findByText('Finished · All prints · Active')).toBeInTheDocument()
  expect(vi.mocked(serialSequences.edit).mock.calls[0][1]).not.toHaveProperty('next_value')
})

it('hides serial setup without traceability', () => {
  access.licensed = false
  render(<TraceabilityPanel />, { wrapper: MemoryRouter })
  expect(screen.queryByText('Serial numbers')).toBeNull()
  expect(serialSequences.list).not.toHaveBeenCalled()
})

it('shows the first, last and count, expands and copies every piece', async () => {
  const values = Array.from({ length: 13 }, (_, i) => 'W-' + (i + 1))
  const clipboard = { writeText: vi.fn().mockResolvedValue(undefined) }
  vi.stubGlobal('navigator', Object.assign(Object.create(navigator), { clipboard }))
  try {
    render(<PieceSerials values={values} />)
    const summary = screen.getByText('13 serial numbers · W-1 to W-13')
    expect(summary.closest('details')).not.toHaveAttribute('open')
    fireEvent.click(summary)
    expect(screen.getAllByRole('listitem')).toHaveLength(13)
    fireEvent.click(screen.getByText('Copy serial numbers'))
    await screen.findByText('Copied serial numbers.')
    expect(clipboard.writeText).toHaveBeenCalledWith(values.join('\n'))
  } finally { vi.unstubAllGlobals() }
})

it('shows the serials for each order line only with traceability access', () => {
  const order = { id: 9, status: 'pending', items: [
    { id: 1, product_name: 'Bracket', quantity: 2, serials: ['B-01','B-02'] },
    { id: 2, product_name: 'Clip', quantity: 1, serials: ['C-03'] },
  ] }
  const props = { isOpen: true, order, onClose: vi.fn(), onSchedule: vi.fn(), onShip: vi.fn(),
    onCancel: vi.fn(), onDownloadInvoice: vi.fn(), onConfirmProduction: vi.fn(), STATUS_CLASSES: {},
    canDo: (action: string) => action === 'jobs.traceability' }
  const { rerender } = render(<OrderDetailModal {...props} />)
  const lines = screen.getAllByRole('region', { name: 'Piece serial numbers' })
  expect(lines.map(line => line.parentElement?.textContent)).toEqual([
    expect.stringContaining('Bracket'), expect.stringContaining('Clip'),
  ])
  expect(lines[0]).toHaveTextContent('B-01')
  expect(lines[0]).not.toHaveTextContent('C-03')
  expect(lines[1]).toHaveTextContent('C-03')
  access.licensed = false
  rerender(<OrderDetailModal {...props} />)
  expect(screen.queryByText('B-01')).toBeNull()
})
