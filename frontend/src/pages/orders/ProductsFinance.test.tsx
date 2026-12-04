import React from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithCurrency as render } from '../../test/renderWithCurrency'
import Products from './Products'
import { products, models, consumables } from '../../api'
import toast from 'react-hot-toast'
vi.mock('../../permissions', () => ({getCurrentUser: () => ({role:'admin'}), canDo: () => true}))
vi.mock('../../api', () => ({products: {list:vi.fn(),get:vi.fn(),update:vi.fn(),removeComponent:vi.fn(),addComponent:vi.fn()}, models:{list:vi.fn()},consumables:{list:vi.fn()}}))
const product={id:1,name:'Synthetic free product',sku:'FREE',price:0,description:'Synthetic details',components:[],component_count:0}
beforeEach(()=>{
  vi.mocked(products.list).mockResolvedValue([product] as any)
  vi.mocked(products.get).mockResolvedValue(product as any)
  vi.mocked(products.update).mockResolvedValue(product as any)
  vi.mocked(models.list).mockResolvedValue([])
  vi.mocked(consumables.list).mockResolvedValue([])
})
afterEach(()=>{cleanup();vi.clearAllMocks()})
it('renders recorded zero prices in both product presentations',async()=>{
  render(<MemoryRouter><Products /></MemoryRouter>)
  await screen.findAllByText('Synthetic free product')
  expect(screen.getByText('Price: EUR 0.00')).toBeTruthy()
  expect(screen.getAllByText('EUR 0.00').length).toBeGreaterThan(0)
})
it('preserves an explicit zero during an unchanged edit',async()=>{
  render(<MemoryRouter><Products /></MemoryRouter>)
  fireEvent.click((await screen.findAllByTitle('Edit'))[0])
  fireEvent.click(await screen.findByRole('button',{name:'Save Changes'}))
  await waitFor(()=>expect(products.update).toHaveBeenCalledWith(1,expect.objectContaining({price:0})))
})
it('does not offer editing after a failed full product load',async()=>{
  vi.mocked(products.get).mockRejectedValue(new Error('Synthetic isolated load failure'))
  const notify=vi.spyOn(toast,'error')
  render(<MemoryRouter><Products /></MemoryRouter>)
  fireEvent.click((await screen.findAllByTitle('Edit'))[0])
  await waitFor(()=>expect(notify).toHaveBeenCalledWith('Could not load product for editing'))
  expect(screen.queryByRole('button',{name:'Save Changes'})).toBeNull()
  expect(products.update).not.toHaveBeenCalled()
  expect(products.removeComponent).not.toHaveBeenCalled()
  notify.mockRestore()
})
it('edits full product fields instead of stale list values',async()=>{
  vi.mocked(products.get).mockResolvedValue({...product,name:'Current product',sku:'CURRENT',price:12.5,description:'Current description'} as any)
  render(<MemoryRouter><Products /></MemoryRouter>)
  fireEvent.click((await screen.findAllByTitle('Edit'))[0])
  fireEvent.click(await screen.findByRole('button',{name:'Save Changes'}))
  await waitFor(()=>expect(products.update).toHaveBeenCalledWith(1,{name:'Current product',sku:'CURRENT',price:12.5,description:'Current description'}))
})
it('preserves an unknown price as unknown during unchanged editing',async()=>{
  vi.mocked(products.get).mockResolvedValue({...product,price:null} as any)
  render(<MemoryRouter><Products /></MemoryRouter>)
  fireEvent.click((await screen.findAllByTitle('Edit'))[0])
  fireEvent.click(await screen.findByRole('button',{name:'Save Changes'}))
  await waitFor(()=>expect(products.update).toHaveBeenCalledWith(1,expect.objectContaining({price:null})))
})

it('ignores a slow edit after a newer product editor opens',async()=>{
  let resolveFirst:any
  const slow=new Promise(resolve=>{resolveFirst=resolve})
  vi.mocked(products.list).mockResolvedValue([product,{...product,id:2,name:'Second product'}] as any)
  vi.mocked(products.get).mockImplementation((id:any)=>id===1?slow as any:Promise.resolve({...product,id:2,name:'Current second'}) as any)
  render(<MemoryRouter><Products /></MemoryRouter>)
  const edits=await screen.findAllByTitle('Edit')
  fireEvent.click(edits[0]);fireEvent.click(edits[1])
  await screen.findByRole('button',{name:'Save Changes'})
  await act(async()=>resolveFirst({...product,name:'Stale first'}))
  fireEvent.click(screen.getByRole('button',{name:'Save Changes'}))
  await waitFor(()=>expect(products.update).toHaveBeenCalledWith(2,expect.objectContaining({name:'Current second'})))
})
it('does not replace a create form with a pending edit response',async()=>{
  let resolveEdit:any
  vi.mocked(products.get).mockImplementation(()=>new Promise(resolve=>{resolveEdit=resolve}) as any)
  render(<MemoryRouter><Products /></MemoryRouter>)
  fireEvent.click((await screen.findAllByTitle('Edit'))[0])
  fireEvent.click(screen.getAllByRole('button',{name:'New Product'})[0])
  await act(async()=>resolveEdit(product))
  expect(screen.getByRole('button',{name:'Create Product'})).toBeTruthy()
  expect(screen.queryByRole('button',{name:'Save Changes'})).toBeNull()
})

it.each([0,null])('shows zero and unknown product estimates explicitly (%s)',async estimate=>{
 vi.mocked(products.list).mockResolvedValue([{...product,estimated_cogs:estimate}] as any)
 render(<MemoryRouter><Products/></MemoryRouter>);await screen.findAllByText('Synthetic free product')
 expect(screen.getByText(estimate===0?'Est. COGS: EUR 0.00':'Est. COGS: Unknown')).toBeInTheDocument()
 const row=screen.getAllByText('Synthetic free product').find(element=>element.closest('tr'))!.closest('tr')!
 expect(row.children[4].textContent).toBe(estimate===0?'EUR 0.00':'Unknown')
})

it.each([[12.99,0,'EUR 6.50'],[0,0,'EUR 0.00'],[12.99,null,'Unknown'],[null,null,'Unknown'],[1e308,1e308,'Unknown'],[-1,1,'Unknown']])('shows catalog counts and a complete precise average (%s,%s)',async(first,second,average)=>{
 vi.mocked(products.list).mockResolvedValue([
  {...product,id:1,name:'Synthetic first catalog',price:first,components:[{id:10},{id:11}]},
  {...product,id:2,name:'Synthetic second catalog',sku:null,price:second,components:[{id:12}]},
 ] as any)
 render(<MemoryRouter><Products/></MemoryRouter>);await screen.findAllByText('Synthetic first catalog')
 const value=(label:string)=>screen.getAllByText(label,{exact:true}).find(element=>element.tagName==='DIV')!.parentElement!.firstElementChild!.textContent
 expect(value('Products')).toBe('2')
 expect(value('Components')).toBe('3')
 expect(value('With SKU')).toBe('1')
 expect(value('Avg Price')).toBe(average)
})

// F16-16.3-03: the real N shortcut opens the real New Product dialog.
import { MemoryRouter } from 'react-router-dom'
import useKeyboardShortcuts from '../../hooks/useKeyboardShortcuts'
function Shortcuts() { useKeyboardShortcuts(); return null }
it('F16-16.3-03 N on /products opens the New Product dialog', async () => {
  render(<MemoryRouter initialEntries={['/products']}><Shortcuts /><Products /></MemoryRouter>)
  await screen.findAllByText('Synthetic free product')
  expect(screen.queryByRole('dialog')).toBeNull()
  fireEvent.keyDown(document, { key: 'n' })
  expect(await screen.findByRole('dialog', { name: 'New Product' })).toBeTruthy()
})

it.each(['1', '999', 'missing'])('shows the linked product filter and can clear it (%s)', async id => {
  vi.mocked(products.list).mockResolvedValue([product, { ...product, id: 2, name: 'Second product' }] as any)
  render(<MemoryRouter initialEntries={['/products?product=' + id]}><Products /></MemoryRouter>)
  const notice = await screen.findByText(/Showing one product\./)
  expect(notice).toHaveTextContent('Totals cover all products.')
  expect(screen.queryByText(/Not found\./) !== null).toBe(id !== '1')
  expect(screen.queryByText('Second product')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Show all' }))
  expect((await screen.findAllByText('Second product')).length).toBeGreaterThan(0)
  expect(screen.queryByText(/Showing one product\./)).toBeNull()
})
