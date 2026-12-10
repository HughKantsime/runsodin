// Mobile web pass, slice 3: the phone order card carries the same fields and actions as a table row.
import { cleanup } from '@testing-library/react'
import { renderWithCurrency as render } from '../../test/renderWithCurrency'
import { afterEach, expect, test, vi } from 'vitest'
import OrderTable from './OrderTable'
import type { OrderSummary } from '../../types'
import { parseServerDate } from '../../utils/shared'

vi.mock('../../permissions', () => ({ canDo: () => true }))

// Shaped like a GET /orders row (backend OrderSummary), not the full order.
const order: OrderSummary = {
  id: 7, order_number: 'ETSY-100', platform: 'etsy', customer_name: 'Ada', status: 'pending', revenue: 12.5,
  order_date: '2026-10-13T12:00:00', created_at: '2026-11-02T12:00:00', item_count: 3, fulfilled: false,
  has_show_fulfillment: false, estimated_cogs: null, estimated_profit: null, estimated_margin_percent: null,
}
const day = (value: string) => parseServerDate(value).toLocaleDateString()
const noop = () => {}
function show() {
  return render(<OrderTable orders={[order]} STATUS_CLASSES={{}} onDetail={noop} onEdit={noop} onSchedule={noop} onShip={noop} onCancel={noop} onDelete={noop} />)
}
const titles = (el: Element) => Array.from(el.querySelectorAll('button[title]')).map(b => b.getAttribute('title'))
afterEach(cleanup)

test('card shows the same fields as the table row', () => {
  const { container } = show()
  const card = container.querySelector('.md\\:hidden') as HTMLElement
  const row = container.querySelector('tbody tr') as HTMLElement
  for (const text of ['ETSY-100', 'Ada', 'Etsy', 'EUR 12.50', day(order.order_date!)]) {
    expect(card.textContent).toContain(text)
    expect(row.textContent).toContain(text)
  }
  expect(card.textContent).toMatch(/pending/i)
  expect(row.textContent).toMatch(/pending/i)
  expect(card.textContent).toContain('Items: 3')
})

test('the date shown is the order date, else the day the order was entered', () => {
  const entered = { ...order, id: 8, order_number: 'HAND-1', order_date: null }
  const undated = { ...order, id: 9, order_number: 'OLD-1', order_date: null, created_at: null }
  const { container } = render(<OrderTable orders={[order, entered, undated]} STATUS_CLASSES={{}} onDetail={noop} onEdit={noop} onSchedule={noop} onShip={noop} onCancel={noop} onDelete={noop} />)
  const cards = Array.from(container.querySelectorAll('.md\\:hidden > div'))
  const dateCells = Array.from(container.querySelectorAll('tbody tr')).map(row => row.querySelectorAll('td')[1].textContent)
  expect(dateCells).toEqual([day(order.order_date!), day(order.created_at!), '-'])
  expect(cards.map(card => card.textContent!.match(/Date: ([^A-Z]*)/)?.[1] ?? null))
    .toEqual([day(order.order_date!), day(order.created_at!), null])
  expect(day(order.order_date!)).not.toEqual(day(order.created_at!))
})

test('card offers the same row actions as the table row', () => {
  const { container } = show()
  const card = container.querySelector('.md\\:hidden') as HTMLElement
  const row = container.querySelector('tbody tr') as HTMLElement
  expect(titles(card).length).toBeGreaterThan(1)
  expect(titles(card)).toEqual(titles(row))
})

test('card actions get 44 px targets under 640 only; the 640+ switch is unchanged', () => {
  const { container } = show()
  const card = container.querySelector('.md\\:hidden') as HTMLElement
  expect(card.className).toBe('block md:hidden divide-y divide-[var(--brand-card-border)]')
  expect(card.querySelector('button[title="Edit Order"]')!.parentElement!.className).toContain('max-sm:[&_button]:min-h-11')
  expect(container.querySelector('table')!.className).toContain('hidden md:table')
})

test('shows readable platform and status labels for ebay, show_ship_later, and in_progress', () => {
  const rows: OrderSummary[] = [
    { ...order, id: 8, order_number: 'EBAY-1', platform: 'ebay', status: 'in_progress' },
    { ...order, id: 9, order_number: 'SHOW-1', platform: 'show_ship_later', status: 'fulfilled' },
  ]
  const { container } = render(<OrderTable orders={rows} STATUS_CLASSES={{}} onDetail={noop} onEdit={noop} onSchedule={noop} onShip={noop} onCancel={noop} onDelete={noop} />)
  const table = container.querySelector('tbody') as HTMLElement
  expect(table.textContent).toContain('eBay')
  expect(table.textContent).toContain('Show ship later')
  expect(table.textContent).toContain('In progress')
  expect(table.textContent).not.toContain('show_ship_later')
  expect(table.textContent).not.toContain('in_progress')
})
