import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { shopify } from '../../api/shopify'
import ShopifyOrders from './ShopifyOrders'

const user = vi.hoisted(() => ({ role: 'admin', group_id: 1 }))
vi.mock('../../permissions', () => ({
  getCurrentUser: () => user,
  canDo: (action: string) => user.role === 'admin' || (action === 'orders.create' && user.role === 'operator'),
}))
vi.mock('../../api/shopify', async importOriginal => ({ ...await importOriginal<typeof import('../../api/shopify')>(), shopify: {
  status: vi.fn(), configure: vi.fn(), lines: vi.fn(), map: vi.fn(), unmap: vi.fn(), disconnect: vi.fn(), importNow: vi.fn(),
} }))
const connected = { connected: true, shop: 'test.myshopify.com', revision: 'r1', mappings: {}, product_ids: [1], enabled: true, poll_minutes: 15 }
const variant_id = 'gid://shopify/ProductVariant/1'
const line = { order_name: '#1', line_id: 'gid://shopify/LineItem/1', variant_id, sku: 'ABC', title: 'Bracket', quantity: 3 }
const imported = vi.fn()
const mount = () => render(<ShopifyOrders products={[{ id: 1, name: 'Local' }, { id: 2, name: 'Other' }]} onImported={imported} />)
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const open = () => { mount(); click('Shopify orders (Experimental)') }
beforeEach(() => {
  user.role = 'admin'
  vi.resetAllMocks()
  vi.mocked(shopify.status).mockResolvedValue(connected)
  vi.mocked(shopify.lines).mockResolvedValue({ revision: 'r1', lines: [line] })
})
afterEach(cleanup)

it('makes no request until opened', () => {
  mount()
  expect(shopify.status).not.toHaveBeenCalled()
})
it('explains the scope and window, then clears both credentials even on failure', async () => {
  vi.mocked(shopify.status).mockResolvedValue({ connected: false, revision: null, mappings: {} })
  vi.mocked(shopify.configure).mockRejectedValue(new Error('Check the app permissions.'))
  open()
  await screen.findByText(/Dev Dashboard.*read_orders.*Level 1/)
  screen.getByText(/ODIN reads paid, unfulfilled orders that are still open\. Shopify shows most apps only the last 60 days of orders\./)
  expect(shopify.lines).not.toHaveBeenCalled()
  for (const [label, value] of [['Shop domain', connected.shop], ['Client ID', 'demo-id'], ['Client secret', 'demo-value']]) {
    fireEvent.change(screen.getByLabelText(label), { target: { value } })
  }
  click('Verify and connect')
  expect(shopify.configure).toHaveBeenCalledWith({ shop: connected.shop, client_id: 'demo-id', client_secret: 'demo-value', expected_revision: null, enabled: true, poll_minutes: 15 })
  expect(screen.getByLabelText('Client secret')).toHaveValue('')
  expect(screen.getByLabelText('Client ID')).toHaveValue('')
  expect(await screen.findByRole('alert')).toHaveTextContent('Check the app permissions.')
})
it.each([1, 'ignored'] as const)('saves the explicit choice %s without importing', async product_id => {
  vi.mocked(shopify.map).mockResolvedValue({ ...connected, revision: 'r2', mappings: { [variant_id]: product_id } })
  vi.mocked(shopify.lines).mockResolvedValueOnce({ revision: 'r1', lines: [line] }).mockResolvedValue({ revision: 'r2', lines: [line] })
  open()
  const picker = await screen.findByLabelText('Product for Bracket on #1')
  expect(screen.queryByText('Other')).toBeNull()
  fireEvent.change(picker, { target: { value: String(product_id) } })
  click('Save')
  await screen.findByText('Saved choices')
  expect(shopify.map).toHaveBeenCalledWith({ revision: 'r1', variant_id, product_id })
  expect(shopify.importNow).not.toHaveBeenCalled()
})
it('lets an operator import and refreshes Orders', async () => {
  user.role = 'operator'
  vi.mocked(shopify.importNow).mockResolvedValue({ imported: 1 })
  open()
  await screen.findByText(/Bracket/)
  expect(screen.queryByRole('combobox')).toBeNull()
  click('Import now')
  await waitFor(() => expect(imported).toHaveBeenCalledOnce())
  await screen.findByText('1 order imported.')
})
it('shows errors but hides all writes for viewers', async () => {
  user.role = 'viewer'
  vi.mocked(shopify.status).mockResolvedValue({ ...connected, error: 'Shopify is limiting requests.' })
  open()
  await screen.findByText(/Bracket/)
  expect(screen.getByRole('alert')).toHaveTextContent('Shopify is limiting requests.')
  expect(screen.queryByText(/Import now|Disconnect Shopify|Client secret|Save/)).toBeNull()
})
it('refuses waiting items from another revision', async () => {
  vi.mocked(shopify.lines).mockResolvedValue({ revision: 'old', lines: [line] })
  open()
  await screen.findByRole('alert')
  expect(screen.queryByText(/Bracket/)).toBeNull()
})

it('lets an admin ignore just one custom line without showing its title or a product picker', async () => {
  const line_id = 'gid://shopify/LineItem/10'
  const custom = { ...line, variant_id: null, line_id, title: 'Private title' }
  const lines = [custom, { ...custom, line_id: 'gid://shopify/LineItem/11', sku: 'DEF', quantity: 1 }]
  vi.mocked(shopify.lines).mockResolvedValueOnce({ revision: 'r1', lines }).mockResolvedValue({ revision: 'r2', lines })
  vi.mocked(shopify.map).mockResolvedValue({ ...connected, revision: 'r2', mappings: { [line_id]: 'ignored' } })
  open()
  await screen.findByText(/3 × Custom line · ABC/)
  screen.getByText(/cannot be matched to a product/i)
  expect(screen.queryByText(/Private title/)).toBeNull()
  expect(screen.queryByRole('combobox')).toBeNull()
  fireEvent.click(screen.getAllByRole('button', { name: 'Not made here' })[0])
  await screen.findByText(/Custom line 10 · Not made here/)
  expect(shopify.map).toHaveBeenCalledWith({ revision: 'r1', line_id, product_id: 'ignored' })
  expect(screen.queryByText(/3 × Custom line/)).toBeNull()
  screen.getByText(/1 × Custom line · DEF/)
  expect(shopify.importNow).not.toHaveBeenCalled()
})

it('shows a custom line without write controls to viewers', async () => {
  user.role = 'viewer'
  const custom = { ...line, variant_id: null, line_id: 'gid://shopify/LineItem/10', title: null }
  vi.mocked(shopify.lines).mockResolvedValue({ revision: 'r1', lines: [custom] })
  open()
  await screen.findByText(/3 × Custom line · ABC/)
  expect(screen.queryByRole('button', { name: 'Not made here' })).toBeNull()
})
