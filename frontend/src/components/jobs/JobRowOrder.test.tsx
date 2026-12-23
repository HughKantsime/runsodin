import { cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import JobRow, { JobCardList } from './JobRow'

const access = vi.hoisted(() => ({ licensed: true, page: true }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({
  loading: false, hasFeature: (feature: string) => feature === 'orders' && access.licensed,
}) }))
vi.mock('../../permissions', () => ({
  canAccessPage: (page: string) => page === 'orders' && access.page,
  canDo: () => false, getCurrentUser: () => null,
}))

function mount(label: string | null, phone = false) {
  const job = { id: 4, item_name: 'Bracket', status: 'pending', priority: 3, quantity: 1, hold: false,
    is_locked: false, order_item_id: 81, order_id: label == null ? null : 32, order_label: label }
  const actions = { onAction: vi.fn(), onToggleSelect: vi.fn() }
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    {phone
      ? <JobCardList jobs={[job]} isLoading={false} emptyText="" selectedIds={new Set()} onSelectAll={vi.fn()} allSelected={false} printers={[]} {...actions} />
      : <table><tbody><JobRow job={job} isSelected={false} {...actions} /></tbody></table>}
  </MemoryRouter></QueryClientProvider>)
}

afterEach(() => { cleanup(); access.licensed = access.page = true })

it.each([false, true])('links the order number to the order, not the line item (phone: %s)', phone => {
  mount('ETSY-4417', phone)
  expect(screen.getByRole('link', { name: 'Order #ETSY-4417' })).toHaveAttribute('href', '/orders?order=32')
})

it.each(['licensed', 'page'] as const)('shows the fallback number as plain text without %s access', key => {
  access[key] = false
  mount('#32')
  expect(screen.getByText('Order #32')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: /Order/ })).toBeNull()
})

it('omits the order line when the item has no visible order', () => {
  mount(null)
  expect(screen.getByText('Bracket')).toBeInTheDocument()
  expect(screen.queryByText(/Order #/)).toBeNull()
})
