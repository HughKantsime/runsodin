import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { formatDate } from '../../utils/shared'
import SquareInventory from './SquareInventory'
import { square } from '../../api/square'
const identity = vi.hoisted(() => ({ role: 'admin' }))
vi.mock('../../permissions', () => ({ getCurrentUser: () => identity }))
vi.mock('../../api/square', () => ({ square: { status: vi.fn(), configure: vi.fn(), disconnect: vi.fn(), catalog: vi.fn(), locations: vi.fn(), map: vi.fn(), unmap: vi.fn(), stock: vi.fn(), baseline: vi.fn() } }))
const mapping = { product_id: 101, location_id: 'L1', variation_id: 'V1', item_name: 'Square part', variation_name: 'Regular' }
const connected = { connected: true, revision: 'r1', environment: 'sandbox' as const, merchant_id: 'M1', mappings: [mapping] }
const mount = async (status = connected) => { vi.mocked(square.status).mockResolvedValue(status); render(<SquareInventory products={[{ id: 101, name: 'Own part' }]} />); fireEvent.click(screen.getByRole('button', { name: 'Square inventory' })); await screen.findByText(/Identity verified/) }
beforeEach(() => { vi.resetAllMocks(); identity.role = 'admin' })
afterEach(cleanup)
it('closed panel makes no Square request', () => { render(<SquareInventory products={[]} />); expect(square.status).not.toHaveBeenCalled() })
it('configuration clears password and uses explicit environment and revision', async () => {
 await mount(); vi.mocked(square.configure).mockResolvedValue({ ...connected, revision: 'r2' })
 fireEvent.change(screen.getByLabelText('Square access token'), { target: { value: 'synthetic-form-value' } })
 fireEvent.click(screen.getByRole('button', { name: 'Verify and replace connection' }))
 expect(screen.getByLabelText('Square access token')).toHaveValue('')
 await waitFor(() => expect(square.configure).toHaveBeenCalledWith({ access_token: 'synthetic-form-value', environment: 'sandbox', expected_revision: 'r1' }))
})
it('explicit mapping uses chosen product variation and location', async () => {
 await mount()
 vi.mocked(square.locations).mockResolvedValue({ revision: 'r1', locations: [{ id: 'L1', name: 'Shop' }] })
 vi.mocked(square.catalog).mockResolvedValue({ revision: 'r1', cursor: null, items: [{ variation_id: 'V1', item_name: 'Square part', variation_name: 'Regular', sku: 'PART' }] })
 vi.mocked(square.map).mockResolvedValue({ ...connected, revision: 'r2' })
 fireEvent.click(screen.getByRole('button', { name: 'Choose Square item' })); await screen.findByLabelText('Square variation')
 for(const [label,value] of [['ODIN product','101'],['Square location','L1'],['Square variation','V1']]) fireEvent.change(screen.getByLabelText(label),{target:{value}})
 fireEvent.click(screen.getByRole('button', { name: 'Save explicit mapping' }))
 await waitFor(() => expect(square.map).toHaveBeenCalledWith(101,{revision:'r1',location_id:'L1',variation_id:'V1'}))
})
it('count precision preserved and failed refresh clears prior count', async () => {
 await mount(); vi.mocked(square.stock).mockResolvedValue({revision:'r1',quantity:'7.00000',state:'known',retrieved_at:'2026-10-20T12:00:00Z',calculated_at:null})
 fireEvent.click(screen.getByRole('button',{name:'Read current stock'})); await screen.findByText(/Square in stock: 7.00000/)
 vi.mocked(square.stock).mockRejectedValue(new Error('Square denied access'));fireEvent.click(screen.getByRole('button',{name:'Read current stock'}))
 await screen.findByRole('alert');expect(screen.queryByText(/Square in stock/)).not.toBeInTheDocument()
})
it('missing stock stays unknown',async()=>{
 await mount();vi.mocked(square.stock).mockResolvedValue({revision:'r1',quantity:null,state:'unknown',retrieved_at:'2026-10-20T12:00:00Z',calculated_at:null})
 fireEvent.click(screen.getByRole('button',{name:'Read current stock'}));await screen.findByText(/Stock is unknown/)
 expect(screen.queryByText(/Square in stock: 0/)).not.toBeInTheDocument()
})
it('viewer cannot configure or remap',async()=>{
 identity.role='viewer';await mount();expect(screen.getByRole('button',{name:'Read current stock'})).toBeInTheDocument()
 expect(screen.queryByLabelText('Square access token')).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'Remove mapping'})).not.toBeInTheDocument()
})
it('wrong revision stock response is discarded',async()=>{
 await mount();vi.mocked(square.stock).mockResolvedValue({revision:'old',quantity:'999',state:'known',retrieved_at:'2026-10-20T12:00:00Z',calculated_at:null})
 fireEvent.click(screen.getByRole('button',{name:'Read current stock'}));await waitFor(()=>expect(screen.queryByText('Working…')).not.toBeInTheDocument())
 expect(screen.queryByText(/999/)).not.toBeInTheDocument()
})

const live = { revision: 'r1', quantity: '7.00000', state: 'known' as const, retrieved_at: '2026-10-20T12:00:00Z', calculated_at: null }
const starting = { version: 'v1', quantity: 7, at: live.retrieved_at, attested_by: 3 }
const changed = { ...connected, revision: 'r2', mappings: [{ ...mapping, stock_baseline: starting }] }
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))

it('sets the live starting count once, then uses the new revision and explains replacement', async () => {
  await mount()
  expect(screen.getByText('No starting count yet')).toBeInTheDocument()
  vi.mocked(square.stock).mockResolvedValueOnce(live).mockResolvedValueOnce({ ...live, revision: 'r2', quantity: '9' })
  vi.mocked(square.baseline).mockResolvedValue({ connection: changed, pending_additions: [] })
  click('Set starting count')
  const dialog = await screen.findByRole('dialog', { name: 'Own part' })
  expect(square.stock).toHaveBeenCalledWith(101, 'r1')
  expect(dialog).toHaveTextContent('Square shows 7 in stock at this location.')
  expect(dialog).toHaveTextContent("ODIN will treat 7 as this product's stock from now. Prints that finish after this are sent to Square as usual. For prints that finished earlier ODIN will ask whether they are already in this count.")
  expect(dialog).not.toHaveTextContent('This replaces')
  const confirm = screen.getByRole('button', { name: 'Use 7 as the starting count' })
  fireEvent.click(confirm)
  fireEvent.click(confirm)
  expect(square.baseline).toHaveBeenCalledTimes(1)
  expect(square.baseline).toHaveBeenCalledWith(101, { revision: 'r1', quantity: 7, check_square: true })
  await screen.findByText(`Starting count: 7, set ${formatDate(starting.at)}`)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  click('Change starting count')
  await screen.findByText('Square shows 9 in stock at this location.')
  expect(square.stock).toHaveBeenLastCalledWith(101, 'r2')
  expect(screen.getByRole('dialog')).toHaveTextContent(`This replaces the starting count of 7 set ${formatDate(starting.at)}. It cannot be undone, but you can set it again.`)
  click('Cancel')
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('shows the starting count to a viewer without either setup action', async () => {
  identity.role = 'viewer'
  await mount(changed)
  expect(screen.getByText(/Starting count: 7/)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /starting count/i })).not.toBeInTheDocument()
})

it.each([
  ['unknown', null, 'Square returned no count. Stock is unknown.'],
  ['untracked', null, 'Inventory is no longer tracked at this location.'],
  ['known', '7.5', 'The starting count must be a whole number between 0 and 1,000,000,000.'],
] as const)('withholds confirmation for %s stock that cannot be used', async (state, quantity, message) => {
  await mount()
  vi.mocked(square.stock).mockResolvedValue({ ...live, state, quantity })
  click('Set starting count')
  expect(await screen.findByRole('dialog')).toHaveTextContent(message)
  expect(screen.queryByRole('button', { name: /as the starting count/ })).not.toBeInTheDocument()
})

it.each(['7.50000', '1000000001'])('shows the exact unusable Square count %s before the limit', async quantity => {
  await mount()
  vi.mocked(square.stock).mockResolvedValue({ ...live, quantity })
  click('Set starting count')
  const dialog = await screen.findByRole('dialog')
  expect(dialog).toHaveTextContent(`Square shows ${quantity} in stock at this location.`)
  expect(dialog).toHaveTextContent('The starting count must be a whole number between 0 and 1,000,000,000.')
  expect(screen.queryByRole('button', { name: /as the starting count/ })).not.toBeInTheDocument()
})

it('discards a starting count error if the panel closed before the read failed', async () => {
  await mount()
  vi.mocked(square.stock).mockRejectedValueOnce(new Error('Square denied access'))
  // Close in the same batch, before the busy state disables the toggle.
  await act(async () => {
    click('Set starting count')
    click('Square inventory')
  })
  expect(square.stock).toHaveBeenCalledWith(101, 'r1')
  expect(screen.getByRole('button', { name: 'Square inventory' })).toHaveAttribute('aria-expanded', 'false')
  click('Square inventory')
  await screen.findByText(/Identity verified/)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('keeps the dialog open and offers the new count only after a count conflict', async () => {
  await mount()
  vi.mocked(square.stock).mockResolvedValueOnce(live).mockResolvedValueOnce({ ...live, quantity: '0' })
  const conflict = 'Square shows 0; you stated 7. Nothing was changed.'
  const refused = 'Reconcile unknown additions before setting this baseline'
  vi.mocked(square.baseline).mockRejectedValueOnce(Object.assign(new Error(conflict), { status: 409 }))
    .mockRejectedValueOnce(Object.assign(new Error(refused), { status: 409 }))
  click('Set starting count')
  const dialog = await screen.findByRole('dialog')
  click('Use 7 as the starting count')
  await screen.findByRole('button', { name: 'Use 0 as the starting count' })
  expect(dialog).toHaveTextContent(conflict)
  expect(dialog).toHaveTextContent('Square shows 0 in stock at this location.')
  click('Use 0 as the starting count')
  await screen.findByText(refused)
  expect(dialog).toHaveTextContent(refused)
  expect(square.stock).toHaveBeenCalledTimes(2)
  expect(square.baseline).toHaveBeenLastCalledWith(101, { revision: 'r1', quantity: 0, check_square: true })
})
