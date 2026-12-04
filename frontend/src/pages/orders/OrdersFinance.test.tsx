import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithCurrency } from '../../test/renderWithCurrency'
import Orders from './Orders'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { orders } from '../../api'
import toast from 'react-hot-toast'
vi.mock('../../permissions', () => ({canDo: () => true,getCurrentUser:()=>({role:'admin'})}))
vi.mock('../../api', () => ({orders: {list:vi.fn(),get:vi.fn(),create:vi.fn(),update:vi.fn(),updateItem:vi.fn()},products:{list:vi.fn()},orderInvoice:vi.fn()}))
import { products } from '../../api'
function render(ui: ReactNode) {
  return renderWithCurrency(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>)
}
const order={id:1,order_number:'Synthetic zero order',status:'pending',revenue:0,platform_fees:0,payment_fees:0,shipping_charged:0,customer_email:'synthetic@example.test',notes:'Synthetic existing note',tracking_number:'SYNTHETIC-TRACKING',items:[{id:3,product_id:5,quantity:2,unit_price:0,subtotal:0,fulfilled_quantity:0,product_name:'Synthetic free product'}]}
beforeEach(()=>{
  vi.mocked(orders.list).mockResolvedValue([{id:order.id,order_number:order.order_number,status:order.status,revenue:order.revenue,customer_name:'Synthetic customer'}] as any)
  vi.mocked(orders.get).mockResolvedValue(order as any)
  vi.mocked(products.list).mockResolvedValue([{id:5,name:'Synthetic free product',price:0}] as any)
  vi.mocked(orders.update).mockResolvedValue(order as any)
  vi.mocked(orders.updateItem).mockResolvedValue(order.items[0] as any)
  vi.mocked(orders.create).mockResolvedValue(order as any)
})

it('shows recorded zero revenue in the order list',async()=>{
  render(<MemoryRouter initialEntries={['/orders']}><Orders /></MemoryRouter>)
  await waitFor(()=>expect(screen.getAllByText('EUR 0.00').length).toBeGreaterThan(0))
})

it('creates a free catalog item with an explicit zero price',async()=>{
  render(<MemoryRouter initialEntries={['/orders']}><Orders /></MemoryRouter>)
  await waitFor(()=>expect(screen.getAllByTitle('Edit Order').length).toBeGreaterThan(0))
  fireEvent.click(screen.getAllByRole('button',{name:'New Order'})[0])
  fireEvent.click(screen.getByRole('button',{name:'Add Item'}))
  const select=screen.getByRole('option',{name:'Synthetic free product'}).closest('select')!
  fireEvent.change(select,{target:{value:'5'}})
  fireEvent.click(screen.getByRole('button',{name:'Create Order'}))
  await waitFor(()=>expect(orders.create).toHaveBeenCalledWith(expect.objectContaining({items:[{product_id:5,quantity:1,unit_price:0}]})))
})

it('clears the old catalog price when switching to an unpriced product',async()=>{
  vi.mocked(products.list).mockResolvedValue([{id:5,name:'Synthetic free product',price:0},{id:7,name:'Synthetic unpriced product',price:null}] as any)
  render(<MemoryRouter initialEntries={['/orders']}><Orders /></MemoryRouter>)
  await waitFor(()=>expect(screen.getAllByTitle('Edit Order').length).toBeGreaterThan(0))
  fireEvent.click(screen.getAllByRole('button',{name:'New Order'})[0])
  fireEvent.click(screen.getByRole('button',{name:'Add Item'}))
  const select=screen.getByRole('option',{name:'Synthetic free product'}).closest('select')!
  fireEvent.change(select,{target:{value:'5'}})
  fireEvent.change(select,{target:{value:'7'}})
  fireEvent.click(screen.getByRole('button',{name:'Create Order'}))
  await waitFor(()=>expect(orders.create).toHaveBeenCalledWith(expect.objectContaining({items:[{product_id:7,quantity:1,unit_price:null}]})))
})
afterEach(()=>{cleanup();vi.clearAllMocks()})
it('preserves recorded financial and item zeroes during an unchanged edit',async()=>{
  render(<MemoryRouter initialEntries={['/orders']}><Orders /></MemoryRouter>)
  await waitFor(()=>expect(screen.getAllByTitle('Edit Order').length).toBeGreaterThan(0))
  fireEvent.click(screen.getAllByTitle('Edit Order')[0])
  const save=await screen.findByRole('button',{name:'Save Changes'})
  fireEvent.click(save)
  await waitFor(()=>expect(orders.update).toHaveBeenCalled())
  expect(orders.update).toHaveBeenCalledWith(1,expect.objectContaining({revenue:0,platform_fees:0,payment_fees:0,shipping_charged:0,customer_email:'synthetic@example.test',notes:'Synthetic existing note',tracking_number:'SYNTHETIC-TRACKING'}))
  await waitFor(()=>expect(orders.updateItem).toHaveBeenCalledWith(1,3,{quantity:2,unit_price:0}))
})

it('does not open an editable summary when the full order cannot be loaded',async()=>{
  vi.mocked(orders.get).mockRejectedValue(new Error('Synthetic isolated failure'))
  const notify=vi.spyOn(toast,'error')
  render(<MemoryRouter initialEntries={['/orders']}><Orders /></MemoryRouter>)
  await waitFor(()=>expect(screen.getAllByTitle('Edit Order').length).toBeGreaterThan(0))
  fireEvent.click(screen.getAllByTitle('Edit Order')[0])
  await waitFor(()=>expect(notify).toHaveBeenCalledWith('Could not load order for editing'))
  expect(screen.queryByRole('button',{name:'Save Changes'})).toBeNull()
  expect(orders.update).not.toHaveBeenCalled()
  notify.mockRestore()
})

it('shows and preserves an unlisted platform on an unchanged edit', async () => {
  const platform = 'local_craft_fair'
  vi.mocked(orders.get).mockResolvedValue({ ...order, platform } as any)
  render(<MemoryRouter initialEntries={['/orders']}><Orders /></MemoryRouter>)
  fireEvent.click((await screen.findAllByTitle('Edit Order'))[0])
  const save = await screen.findByRole('button', { name: 'Save Changes' })
  const select = screen.getByRole('option', { name: 'Wholesale' }).closest('select')!
  expect(select).toHaveDisplayValue('Local craft fair')
  expect(Array.from(select.options).some(option => !option.value.trim())).toBe(false)
  fireEvent.click(save)
  await waitFor(() => expect(orders.update).toHaveBeenCalledWith(1, expect.objectContaining({ platform })))
})

it.each([null, '', '   '])('preserves the unset platform %j when another field changes', async platform => {
  vi.mocked(orders.get).mockResolvedValue({ ...order, platform } as any)
  render(<MemoryRouter initialEntries={['/orders']}><Orders /></MemoryRouter>)
  fireEvent.click((await screen.findAllByTitle('Edit Order'))[0])
  const save = await screen.findByRole('button', { name: 'Save Changes' })
  const select = screen.getByRole('option', { name: 'Wholesale' }).closest('select')!
  expect(select).toHaveDisplayValue('Not set')
  fireEvent.change(screen.getByDisplayValue(order.order_number), { target: { value: 'Updated order' } })
  fireEvent.click(save)
  await waitFor(() => expect(orders.update).toHaveBeenCalledWith(1, expect.objectContaining({
    platform, order_number: 'Updated order',
  })))
})

it('preserves nonzero financial charges loaded from the full order',async()=>{
  const priced={...order,revenue:19.5,platform_fees:2.25,payment_fees:0.75,shipping_charged:4}
  vi.mocked(orders.list).mockResolvedValue([{id:1,order_number:order.order_number,status:'pending',revenue:19.5}] as any)
  vi.mocked(orders.get).mockResolvedValue(priced as any)
  render(<MemoryRouter initialEntries={['/orders']}><Orders /></MemoryRouter>)
  await waitFor(()=>expect(screen.getAllByTitle('Edit Order').length).toBeGreaterThan(0))
  fireEvent.click(screen.getAllByTitle('Edit Order')[0])
  fireEvent.click(await screen.findByRole('button',{name:'Save Changes'}))
  await waitFor(()=>expect(orders.update).toHaveBeenCalledWith(1,expect.objectContaining({revenue:19.5,platform_fees:2.25,payment_fees:0.75,shipping_charged:4})))
})

it('ignores an older edit response after a newer order has opened',async()=>{
  let resolveFirst:any,resolveSecond:any
  const first=new Promise(resolve=>{resolveFirst=resolve})
  const second=new Promise(resolve=>{resolveSecond=resolve})
  vi.mocked(orders.list).mockResolvedValue([{id:1,order_number:'Synthetic first',status:'pending'},{id:2,order_number:'Synthetic second',status:'pending'}] as any)
  vi.mocked(orders.get).mockImplementation((id:any)=>id===1?first:second as any)
  render(<MemoryRouter initialEntries={['/orders']}><Orders /></MemoryRouter>)
  await waitFor(()=>expect(screen.getAllByTitle('Edit Order').length).toBeGreaterThan(1))
  const edits=screen.getAllByTitle('Edit Order')
  fireEvent.click(edits[0]);fireEvent.click(edits[1])
  await act(async()=>resolveSecond({...order,id:2,order_number:'Synthetic second'}))
  await screen.findByRole('button',{name:'Save Changes'})
  await act(async()=>resolveFirst({...order,id:1,order_number:'Synthetic first'}))
  fireEvent.click(screen.getByRole('button',{name:'Save Changes'}))
  await waitFor(()=>expect(orders.update).toHaveBeenCalledWith(2,expect.objectContaining({order_number:'Synthetic second'})))
})

it('submits the selected nondefault platform when creating an order',async()=>{
  render(<MemoryRouter initialEntries={['/orders']}><Orders /></MemoryRouter>)
  await waitFor(()=>expect(screen.getAllByTitle('Edit Order').length).toBeGreaterThan(0))
  fireEvent.click(screen.getAllByRole('button',{name:'New Order'})[0])
  const platform=screen.getByRole('option',{name:'Wholesale'}).closest('select')!
  expect(platform.value).toBe('etsy')
  fireEvent.change(platform,{target:{value:'wholesale'}})
  fireEvent.click(screen.getByRole('button',{name:'Create Order'}))
  await waitFor(()=>expect(orders.create).toHaveBeenCalledWith(expect.objectContaining({platform:'wholesale'})))
})

it.each([[12.99,0,'EUR 12.99'],[12.99,null,'Unknown'],[0,0,'EUR 0.00'],[1e308,1e308,'Unknown'],[NaN,1,'Unknown'],[Infinity,1,'Unknown'],[0,-1,'EUR -1.00']])('shows complete order revenue with cents and zero (%s,%s)',async(first,second,total)=>{
 vi.mocked(orders.list).mockResolvedValue([
  {id:1,order_number:'Synthetic first revenue',status:'pending',revenue:first},
  {id:2,order_number:'Synthetic second revenue',status:'shipped',revenue:second},
 ] as any)
 render(<MemoryRouter initialEntries={['/orders']}><Orders/></MemoryRouter>)
 await screen.findAllByText('Synthetic first revenue')
 const label=screen.getAllByText('Revenue',{exact:true}).find(element=>element.tagName==='SPAN')!
 expect(label.parentElement!.nextElementSibling!.textContent).toBe(total)
})

it('shows the advertised total order count across statuses',async()=>{
 vi.mocked(orders.list).mockResolvedValue([
  {id:1,order_number:'Synthetic count pending',status:'pending',revenue:0},
  {id:2,order_number:'Synthetic count shipped',status:'shipped',revenue:0},
  {id:3,order_number:'Synthetic count cancelled',status:'cancelled',revenue:0},
 ] as any)
 render(<MemoryRouter initialEntries={['/orders']}><Orders/></MemoryRouter>)
 await screen.findAllByText('Synthetic count pending')
 const label=screen.getByText('Total Orders',{exact:true})
 expect(label.parentElement!.nextElementSibling!.textContent).toBe('3')
})

it('shows an unknown average margin when order costs are not known',async()=>{
 render(<MemoryRouter initialEntries={['/orders']}><Orders/></MemoryRouter>)
 await screen.findAllByText('Synthetic zero order')
 const label=screen.getByText('Average Margin',{exact:true})
 expect(label.parentElement!.nextElementSibling!.textContent).toBe('Unknown')
})


it('keeps global order statistics when the visible status filter changes',async()=>{
 const all=[
  {id:1,order_number:'Synthetic global pending',status:'pending',revenue:12.99},
  {id:2,order_number:'Synthetic global shipped',status:'shipped',revenue:0},
  {id:3,order_number:'Synthetic global cancelled',status:'cancelled',revenue:2},
 ]
 vi.mocked(orders.list).mockImplementation(async(status:any)=>status?all.filter(order=>order.status===status):all as any)
 render(<MemoryRouter initialEntries={['/orders']}><Orders/></MemoryRouter>)
 await screen.findAllByText('Synthetic global shipped')
 const value=(text:string)=>screen.getAllByText(text,{exact:true}).find(element=>element.tagName==='SPAN')!.parentElement!.nextElementSibling!.textContent
 expect(value('Total Orders')).toBe('3');expect(value('Revenue')).toBe('EUR 12.99')
 fireEvent.change(screen.getByRole('option',{name:'Pending',exact:true}).closest('select')!,{target:{value:'pending'}})
 await waitFor(()=>expect(screen.queryAllByText('Synthetic global shipped')).toHaveLength(0))
 expect(screen.getAllByText('Synthetic global pending').length).toBeGreaterThan(0)
 expect(value('Total Orders')).toBe('3');expect(value('Revenue')).toBe('EUR 12.99')
 expect(value('Pending')).toBe('1');expect(value('Shipped')).toBe('1')
})


it.each([
  // [ [revenue, estimated_profit, status], ... ] -> card value, subtitle count
  [[[100, 50, 'pending'], [10, -10, 'pending']], '36.4%', '2 of 2'],   // (50-10)/(100+10)
  [[[100, 25, 'pending'], [50, null, 'pending']], '25.0%', '1 of 2'],
  [[[100, 25, 'pending'], [900, 900, 'cancelled']], '25.0%', '1 of 1'],
  [[[0, -5, 'pending'], [null, 3, 'pending']], 'Unknown', '0 of 2'],
  [[[10, NaN, 'pending'], [10, Infinity, 'pending']], 'Unknown', '0 of 2'],
  [[[1e308, 1e308, 'pending'], [1e308, 1e308, 'pending']], 'Unknown', '2 of 2'],
  [[[20, 0, 'pending']], '0.0%', '1 of 1'],
])('average margin is the revenue-weighted BOM estimate (%j)', async (rows, expected, count) => {
  vi.mocked(orders.list).mockResolvedValue(rows.map(([revenue, profit, status], index) => ({
    id: index + 1, order_number: `Synthetic margin ${index}`, status,
    revenue, estimated_profit: profit, margin_percent: null,
  })) as any)
  render(<MemoryRouter initialEntries={['/orders']}><Orders /></MemoryRouter>)
  await screen.findAllByText('Synthetic margin 0')
  const label = screen.getByText('Average Margin', { exact: true })
  expect(label.parentElement!.nextElementSibling!.textContent).toBe(expected)
  expect(screen.getByText(`Revenue-weighted estimate · ${count} orders`)).toBeInTheDocument()
})

it('opens, replaces and clears the order in the router search parameters', async () => {
  function Location() { return <output>{useLocation().search}</output> }
  const second = { ...order, id: 2, order_number: 'Second order' }
  vi.mocked(orders.list).mockResolvedValue([order, second] as any)
  vi.mocked(orders.get).mockImplementation(async id => (id === 1 ? order : second) as any)
  render(<MemoryRouter initialEntries={['/orders?other=keep&order=1']}><Location /><Orders /></MemoryRouter>)
  await screen.findByRole('heading', { name: 'Order Synthetic zero order' })
  fireEvent.click(screen.getAllByText('Second order')[0])
  await screen.findByRole('heading', { name: 'Order Second order' })
  expect(screen.getByText('?other=keep&order=2', { selector: 'output' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'Close' }))
  expect(screen.getByText('?other=keep', { selector: 'output' })).toBeVisible()
  expect(screen.queryByRole('dialog')).toBeNull()
})
