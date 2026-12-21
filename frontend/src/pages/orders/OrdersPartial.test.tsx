import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { renderWithCurrency } from '../../test/renderWithCurrency'
import Orders from './Orders'

vi.mock('../../permissions', () => ({
  getCurrentUser: () => ({ role: 'admin' }),
  canDo: (action: string) => action.startsWith('orders.'),
}))

const rows = ['in_progress', 'partial', 'fulfilled', 'shipped'].map((status, index) => ({
  id: index + 1, order_number: `Order-${index + 1}`, status, item_count: 1, total_items: 5,
  fulfilled_items: [0, 2, 5, 5][index],
}))

async function mount() {
  const send = vi.fn(async (url: string) => {
    if (url === '/api/products') return Response.json([])
    if (url.startsWith('/api/orders?') || url === '/api/orders') {
      const filter = new URLSearchParams(url.split('?')[1]).get('status_filter')
      return Response.json(rows.filter(row => !filter || row.status === filter))
    }
    const order = rows.find(row => url === `/api/orders/${row.id}`)
    if (order) return Response.json({ ...order, items: [{ id: 9, quantity: 5, fulfilled_quantity: order.fulfilled_items }] })
    if (url === '/api/orders/2/owed') return Response.json({ can_queue: true, items: [
      { order_item_id: 9, components: [{ model_id: 1, model: 'Bracket', completed: 2, in_hand: 0, lost: 3, owed: 3, pieces_per_plate: 4 }] },
    ] })
    return Response.json({ detail: 'Unavailable' }, { status: 404 })
  })
  vi.stubGlobal('fetch', send)
  const view = renderWithCurrency(<QueryClientProvider client={new QueryClient()}>
    <MemoryRouter><Orders /></MemoryRouter>
  </QueryClientProvider>)
  await screen.findAllByText('Order-2')
  return { ...view, send }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  delete document.documentElement.dataset.themeFamily
})

it('counts both production states while each status filter selects only its own rows', async () => {
  const { send } = await mount()
  const count = () => screen.getByText('In Progress').parentElement!.nextElementSibling
  expect(count()).toHaveTextContent('2')
  const filter = screen.getByLabelText('Filter by status')
  for (const [status, name] of [['in_progress', 'Order-1'], ['partial', 'Order-2']]) {
    fireEvent.change(filter, { target: { value: status } })
    await waitFor(() => expect(screen.getAllByRole('row')).toHaveLength(2))
    expect(await screen.findByRole('row', { name: new RegExp(name) })).toBeInTheDocument()
    expect(send.mock.calls.some(([url]) => url === `/api/orders?status_filter=${status}`)).toBe(true)
    expect(count()).toHaveTextContent('2')
  }
})

it.each(['classic', 'foundry'])('%s shows production tones and whole units on cards and rows', async theme => {
  document.documentElement.dataset.themeFamily = theme
  const { container } = await mount()
  expect(container.querySelectorAll('thead th[scope="col"]')).toHaveLength(8)
  for (const selector of ['.md\\:hidden > div', 'tbody tr']) {
    const entries = container.querySelectorAll<HTMLElement>(selector)
    expect(entries).toHaveLength(4)
    const labels = ['In progress', 'Partial 2/5', 'Fulfilled', 'Shipped']
    entries.forEach((entry, index) => {
      const badge = within(entry).getByText(labels[index])
      if (theme === 'foundry') {
        expect(badge).toHaveAttribute('data-status', ['printing', 'waitingOnYou', 'ready', 'neutral'][index])
      } else {
        const tone = ['printing', 'warning', 'completed', 'completed'][index]
        expect(badge.parentElement).toHaveClass(`text-[var(--status-${tone})]`)
      }
    })
    expect(within(entries[1]).getByTitle('Cancel Order')).toBeInTheDocument()
    expect(within(entries[1]).queryByTitle('Mark Shipped')).toBeNull()
    expect(within(entries[1]).queryByTitle('Schedule Jobs')).toBeNull()
  }
})

it.each([
  ['Order-1', 'In progress', 'text-status-printing', 'printing'],
  ['Order-2', 'Partial', 'text-[var(--status-warning)]', 'waitingOnYou'],
  ['Order-3', 'Fulfilled', 'text-status-completed', 'ready'],
  ['Order-4', 'Shipped', 'text-status-completed', 'neutral'],
])('order detail shows the %s badge in both themes', async (number, label, classic, foundry) => {
  await mount()
  fireEvent.click(screen.getAllByText(number)[0])
  const detail = within(await screen.findByRole('dialog'))
  expect(detail.getByText(label)).toHaveClass(classic)
  document.documentElement.dataset.themeFamily = 'foundry'
  await waitFor(() => expect(detail.getByText(label)).toHaveAttribute('data-status', foundry))
})

it.each(['classic', 'foundry'])('%s keeps partial orders cancellable and shows replacement prints', async theme => {
  document.documentElement.dataset.themeFamily = theme
  await mount()
  fireEvent.click(screen.getAllByText('Order-2')[0])
  const detail = within(await screen.findByRole('dialog'))
  expect(detail.getByRole('button', { name: 'Cancel Order' })).toBeEnabled()
  expect(await detail.findByRole('button', { name: 'Queue what is still owed' })).toBeEnabled()
})
