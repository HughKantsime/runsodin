import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { orders } from '../../api/orders'
import { useState } from 'react'
import { serialSequences, type PackResult, type PieceRecord } from '../../api/serialSequences'
import type { Order } from '../../types/order'
import SerialLookup from '../../pages/jobs/SerialLookup'
import { OrderDetailModal } from './OrderModals'

const access = vi.hoisted(() => ({ license: true, denied: '' }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: () => access.license }) }))
vi.mock('../../permissions', () => ({ getCurrentUser: () => ({ id: 1, group_id: 1, role: 'operator' }),
  canDo: (key: string) => access.denied !== key }))
vi.mock('./OrderJobs', () => ({ default: () => null }))
vi.mock('./MeasuredFilamentCost', () => ({ default: () => null }))
vi.mock('./ShowFulfillment', () => ({ default: () => null }))

const order = { id: 12, packing_org_id: 1, order_number: 'ABC-123', status: 'pending',
  items: [{ id: 3, product_id: 7, product_name: 'Gear', quantity: 2, pieces_needed: 6, packed_serials: [], packed_count: 0 }] } as Order
const record = { serial: 'W-01', job_id: 1, job_name: 'Gear plate', attempt: 0, piece_index: 1, piece_count: 2 }
const result: PackResult = { ...record, packed: { order_id: 12, order_number: 'ABC-123', order_item_id: 3, packed_at: '2026-12-04' },
  packed_count: 1, quantity: 2, pieces_needed: 8 }
let client: QueryClient
function mount(page: React.ReactNode) {
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/serials/W-01']}>
    <Routes><Route path="/serials/:serial" element={page} /></Routes></MemoryRouter></QueryClientProvider>)
}
function detailModal(isOpen = true) {
  return <OrderDetailModal isOpen={isOpen} order={order} onClose={vi.fn()} onSchedule={vi.fn()} onShip={vi.fn()} onCancel={vi.fn()}
    onDownloadInvoice={vi.fn()} onConfirmProduction={vi.fn()} canDo={action => access.denied !== action} STATUS_CLASSES={{}} />
}
function detail() { mount(detailModal()) }
async function enter(label: string, value: string, submit: string) {
  fireEvent.change(await screen.findByLabelText(label), { target: { value } })
  fireEvent.click(screen.getByRole('button', { name: submit }))
}
beforeEach(() => {
  access.license = true; access.denied = ''
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(serialSequences, 'lookup').mockResolvedValue(record)
  vi.spyOn(serialSequences, 'pack').mockResolvedValue(result)
  vi.spyOn(orders, 'get').mockResolvedValue({ ...order, items: [{ ...order.items[0], pieces_needed: 8 }] })
  vi.spyOn(serialSequences, 'unpack').mockResolvedValue(undefined)
})
afterEach(() => { cleanup(); client.clear(); vi.restoreAllMocks() })

it('packs a page QR under its line, keeps scanning after a refusal and undoes the assignment', async () => {
  detail()
  expect(screen.getByRole('link', { name: 'Order tag' })).toHaveAttribute('href', '/api/orders/12/tag?format=pdf')
  expect(screen.getByText('Packed 0 of 6 pieces')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'Pack by scan' }))
  expect(screen.getByText('Packed 0 of 6 pieces')).toBeVisible()
  await enter('Piece serial', 'https://example.invalid/farm/serials/W%2D01', 'Pack piece')
  expect(await screen.findByText('Packed 1 of 8 pieces')).toBeVisible()
  expect(screen.getByText('W-01')).toBeVisible()
  expect(serialSequences.pack).toHaveBeenCalledWith('W-01', 12, 1)
  vi.mocked(serialSequences.pack).mockRejectedValueOnce(new Error('This order has no open line for this piece.'))
  await enter('Piece serial', 'Bad', 'Pack piece')
  expect(await screen.findByRole('alert')).toHaveTextContent('This order has no open line for this piece.')
  expect(screen.getByLabelText('Piece serial')).toHaveValue('Bad')
  fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
  expect(await screen.findByText('Packed 0 of 8 pieces')).toBeVisible()
  expect(serialSequences.unpack).toHaveBeenCalledWith('W-01', 1, 12)
})

it.each(['https://example.invalid/orders?order=12', 'ODIN-ORDER-12', 'ABC-123'])('confirms the order before packing from %s', async tag => {
  vi.spyOn(serialSequences, 'orderReference').mockResolvedValue({ id: order.id, order_number: 'ABC-123' })
  mount(<SerialLookup />)
  fireEvent.click(await screen.findByRole('button', { name: 'Pack for an order' }))
  await enter('Order tag or order number', tag, 'Find order')
  const confirm = await screen.findByRole('button', { name: 'Confirm packing for order ABC-123' })
  expect(serialSequences.orderReference).toHaveBeenCalledWith(tag === 'ABC-123' ? tag : 12)
  expect(serialSequences.pack).not.toHaveBeenCalled()
  fireEvent.click(confirm)
  expect(await screen.findByRole('link', { name: 'Packed for order ABC-123' })).toHaveAttribute('href', '/orders?order=12')
  fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
  expect(await screen.findByRole('button', { name: 'Pack for an order' })).toBeVisible()
})

it.each([result.packed, { packed: true }] as PieceRecord['packed'][])('projects only the visible packed destination', async packed => {
  vi.mocked(serialSequences.lookup).mockResolvedValue({ ...record, packed })
  mount(<SerialLookup />)
  await screen.findByText(packed?.order_id ? 'Packed for order ABC-123' : 'Packed')
  expect(screen.queryByRole('button', { name: 'Pack for an order' })).toBeNull()
  if (!packed?.order_id) expect(screen.queryByText('ABC-123')).toBeNull()
})

it.each(['license', 'jobs.traceability', 'orders.ship'])('hides packing on both surfaces without %s', async restriction => {
  access.license = restriction !== 'license'; access.denied = restriction
  detail()
  expect(screen.queryByRole('button', { name: 'Pack by scan' })).toBeNull()
  if (!access.license) expect(screen.queryByRole('link', { name: 'Order tag' })).toBeNull()
  cleanup()
  mount(<SerialLookup />)
  await waitFor(() => expect(screen.queryByRole('alert') || screen.queryByText('1 of 2')).toBeTruthy())
  expect(screen.queryByRole('button', { name: 'Pack for an order' })).toBeNull()
})

it('includes another packer’s piece in the totals after Undo', async () => {
  detail()
  fireEvent.click(screen.getByRole('button', { name: 'Pack by scan' }))
  await enter('Piece serial', 'W-01', 'Pack piece')
  const undo = await screen.findByRole('button', { name: 'Undo' })
  vi.mocked(orders.get).mockResolvedValue({ ...order, items: [
    { ...order.items[0], packed_count: 1, pieces_needed: 8, packed_serials: ['W-02'] },
  ] })
  fireEvent.click(undo)
  expect(await screen.findByText('W-02')).toBeVisible()
  expect(screen.getByText('Packed 1 of 8 pieces')).toBeVisible()
  expect(screen.queryByText('W-01')).toBeNull()
})

it.each(['piece', 'order'])('explains malformed serial page escapes in the %s scanner', async surface => {
  const malformed = 'https://example.invalid/farm/serials/W%XX'
  const reference = vi.spyOn(serialSequences, 'orderReference')
  if (surface === 'piece') {
    detail()
    fireEvent.click(screen.getByRole('button', { name: 'Pack by scan' }))
    await enter('Piece serial', malformed, 'Pack piece')
  } else {
    mount(<SerialLookup />)
    fireEvent.click(await screen.findByRole('button', { name: 'Pack for an order' }))
    await enter('Order tag or order number', malformed, 'Find order')
  }
  expect(await screen.findByRole('alert')).toHaveTextContent('That code is not a serial label.')
  expect(serialSequences.pack).not.toHaveBeenCalled()
  expect(reference).not.toHaveBeenCalled()
})

it('reopens the same order in detail after its pack dialog was closed externally', async () => {
  function Parent() {
    const [open, setOpen] = useState(true)
    return <><button onClick={() => setOpen(!open)}>Toggle order detail</button>{detailModal(open)}</>
  }
  mount(<Parent />)
  fireEvent.click(screen.getByRole('button', { name: 'Pack by scan' }))
  await screen.findByLabelText('Piece serial')
  fireEvent.click(screen.getByRole('button', { name: 'Toggle order detail' }))
  expect(screen.queryByRole('dialog')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Toggle order detail' }))
  expect(screen.getByRole('button', { name: 'Pack by scan' })).toBeVisible()
})
