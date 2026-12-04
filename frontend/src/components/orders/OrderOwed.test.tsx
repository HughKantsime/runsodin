import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { orders } from '../../api'
import type { OrderOwed as OwedResponse } from '../../api/orders'
import OrderOwed from './OrderOwed'

const component = { model_id: 7, model: 'Bracket', needed: 10, completed: 4, in_hand: 3,
  lost: 3, owed: 3, pieces_per_plate: 4, pieces_per_unit: 1, jobs_needed: 1 }
const view: OwedResponse = { order_id: 12, can_queue: true, reason: null,
  items: [{ order_item_id: 9, components: [component], reason: null }] }
const nothing = { ...view, can_queue: false, reason: 'Nothing owed', items: [{ ...view.items[0],
  components: [{ ...component, in_hand: 6, owed: 0, jobs_needed: 0 }] }] }
function mount(maySchedule = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const updated = vi.fn()
  render(<QueryClientProvider client={client}><OrderOwed orderId={12} items={[{ id: 9, product_name: 'Tool kit' }]}
    maySchedule={maySchedule} onUpdated={updated} /></QueryClientProvider>)
  return { client, updated }
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('shows the saved counts and plate sizes before sending one request, then refreshes the order and jobs', async () => {
  let queued = false
  const send = vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/orders/12/owed' && !options.method) return Response.json(queued ? nothing : view)
    if (url === '/api/orders/12/queue-owed' && options.method === 'POST') {
      queued = true
      return Response.json({ order_id: 12, jobs_created: 1, details: [{ model: 'Bracket', quantity_on_bed: 3, job_id: 21 }] })
    }
    throw new Error('Unexpected order request')
  })
  vi.stubGlobal('fetch', send)
  const { client, updated } = mount()
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  expect(await screen.findByText('3 pieces of Bracket are still owed: 1 print of 3')).toBeInTheDocument()
  expect(screen.getByText('Tool kit')).toBeInTheDocument()
  const table = within(screen.getByRole('table', { name: 'Print progress for Tool kit' }))
  expect(table.getAllByRole('columnheader').map(cell => cell.textContent)).toEqual(['Model', 'Made', 'Printing or queued', 'Lost', 'Still owed'])
  expect(table.getByRole('rowheader')).toHaveTextContent('Bracket')
  expect(table.getAllByRole('cell').map(cell => cell.textContent)).toEqual(['4', '3', '3', '3'])
  expect(queued).toBe(false)
  const button = screen.getByRole('button', { name: 'Queue what is still owed' })
  fireEvent.click(button)
  fireEvent.click(button)
  expect(await screen.findByText('Nothing owed')).toBeInTheDocument()
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
  const posts = send.mock.calls.filter(([, options]) => options.method === 'POST')
  expect(posts).toHaveLength(1)
  expect(JSON.parse(String(posts[0][1].body))).toEqual({ expected: [{ order_item_id: 9, model_id: 7, owed: 3 }] })
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['orders', 12] })
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['jobs'] })
  await waitFor(() => expect(updated).toHaveBeenCalledOnce())
})

it('shows a server refusal as written', async () => {
  vi.spyOn(orders, 'owed').mockResolvedValue(view)
  vi.spyOn(orders, 'queueOwed').mockRejectedValue(new Error('This order is shipped.'))
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Queue what is still owed' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('This order is shipped.')
})

it('shows counts without a queue button for a viewer', async () => {
  vi.spyOn(orders, 'owed').mockResolvedValue(view)
  mount(false)
  expect(await screen.findByText('Bracket')).toBeInTheDocument()
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
})

it('shows the conflict sentence and refreshed plan without queuing it', async () => {
  const message = 'What is still owed has changed. Check the new numbers and try again.'
  const changed = { ...view, items: [{ ...view.items[0], components: [{ ...component, in_hand: 0, lost: 6, owed: 6, jobs_needed: 2 }] }] }
  let posts = 0
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/orders/12/owed') return Response.json(posts ? changed : view)
    if (url === '/api/orders/12/queue-owed' && options.method === 'POST') {
      posts++
      return Response.json({ detail: message }, { status: 409 })
    }
    throw new Error('Unexpected order request')
  }))
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Queue what is still owed' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(message)
  expect(await screen.findByText('6 pieces of Bracket are still owed: 1 print of 4 and 1 print of 2')).toBeInTheDocument()
  expect(posts).toBe(1)
})
