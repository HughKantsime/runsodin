import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import Archives from './Archives'
import { fetchAPI } from '../../api/client'
vi.mock('../../permissions', () => ({ canDo: () => false, getCurrentUser: () => ({ role: 'viewer' }), clearSensitiveBrowserState: vi.fn() }))
const fetcher = vi.fn()
beforeEach(() => {
  fetcher.mockReset().mockImplementation(async (url: string) => new Response(JSON.stringify(url.startsWith('/api/archives?') ? { items: [], total: 0 } : [])))
  vi.stubGlobal('fetch', fetcher)
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); vi.restoreAllMocks() })
function Location() { return <output data-testid="query">{useLocation().search}</output> }
function mount(path: string) { render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter initialEntries={[path]}><Archives /><Location /></MemoryRouter></QueryClientProvider>) }
function requests() {
  return fetcher.mock.calls.filter(([url]) => url.startsWith('/api/archives?'))
    .map(([url]) => Object.fromEntries(new URL(url, 'http://localhost').searchParams))
}
function lastRequest() { return requests().pop() }
function query() { return Object.fromEntries(new URLSearchParams(screen.getByTestId('query').textContent!)) }

test('either date filters the list, and clearing both restores the original empty state', async () => {
  mount('/archives?end_date=2026-03-08')
  expect(screen.getByLabelText('To')).toHaveValue('2026-03-08')
  expect(screen.getByLabelText('From')).toHaveAttribute('type', 'date')
  await screen.findByText('No prints match these filters')
  expect(lastRequest()).toEqual({ page: '1', per_page: '50', end_date: '2026-03-08' })
  fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-03-08' } })
  await waitFor(() => expect(lastRequest()).toMatchObject({ start_date: '2026-03-08', end_date: '2026-03-08' }))
  fireEvent.change(screen.getByLabelText('To'), { target: { value: '' } })
  await waitFor(() => expect(lastRequest()).toEqual({ page: '1', per_page: '50', start_date: '2026-03-08' }))
  fireEvent.change(screen.getByLabelText('From'), { target: { value: '' } })
  await screen.findByText('No archived prints yet')
  expect(query()).toEqual({})
  expect(lastRequest()).toEqual({ page: '1', per_page: '50' })
})

test('a reversed range blocks requests and shows an inline error until corrected', async () => {
  mount('/archives?start_date=2026-03-09&end_date=2026-03-08')
  const end = screen.getByLabelText('To')
  expect(end).toHaveAccessibleDescription('The end date must be on or after the start date.')
  expect(screen.queryByText('No prints match these filters')).toBeNull()
  expect(requests()).toEqual([])
  fireEvent.change(end, { target: { value: '2026-03-10' } })
  await screen.findByText('No prints match these filters')
  expect(end).not.toHaveAttribute('aria-invalid')
  fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-03-11' } })
  expect(end).toHaveAttribute('aria-invalid', 'true')
  expect(requests()).toHaveLength(1)
})

test('changing a date resets paging and keeps the range and other filters on the next page', async () => {
  const result = { items: [{ id: 1, print_name: 'Gear', status: 'completed', completed_at: '2026-03-09 03:59:00' }],
    total: 60, farm_timezone: 'America/New_York' }
  fetcher.mockImplementation(async (url: string) => new Response(JSON.stringify(url.startsWith('/api/archives?') ? result : [])))
  mount('/archives?start_date=2026-03-07&status=completed&page=2')
  await screen.findByText('2 / 2')
  expect(screen.getByLabelText('From')).toHaveValue('2026-03-07')
  fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-03-08' } })
  await screen.findByText('1 / 2')
  const filters = { status: 'completed', start_date: '2026-03-07', end_date: '2026-03-08' }
  expect(query()).toEqual(filters)
  expect(lastRequest()).toMatchObject({ ...filters, page: '1' })
  expect(screen.getByText('Farm time (America/New_York)')).toBeVisible()
  expect(screen.getByText('Gear').closest('tr')).toHaveTextContent('Mar 8, 2026')
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }))
  await screen.findByText('2 / 2')
  expect(query()).toEqual({ ...filters, page: '2' })
  expect(lastRequest()).toMatchObject({ ...filters, page: '2' })
})

test.each([false, true])('the same farm day and time appear before and after filtering and in detail (phone %s)', async phone => {
  vi.stubEnv('TZ', 'UTC')
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: phone && query === '(max-width: 639px)' }))
  const gear = { id: 1, print_name: 'Gear', status: 'completed', started_at: '2026-03-09 03:00:00', completed_at: '2026-03-09 03:59:00' }
  const result = { items: [gear], total: 1, farm_timezone: 'America/New_York' }
  fetcher.mockImplementation(async (url: string) => new Response(JSON.stringify(url.startsWith('/api/archives?') ? result : [])))
  mount('/archives')
  const label = 'Farm time (America/New_York)'
  const completed = 'Mar 8, 2026, 11:59 PM'
  expect(await screen.findByText(label)).toBeVisible()
  expect(screen.getByText(completed)).toBeVisible()
  expect(lastRequest()).toEqual({ page: '1', per_page: '50' })
  for (const field of ['From', 'To']) {
    fireEvent.change(screen.getByLabelText(field), { target: { value: '2026-03-08' } })
  }
  await waitFor(() => expect(lastRequest()).toMatchObject({ start_date: '2026-03-08', end_date: '2026-03-08' }))
  expect(await screen.findByText(completed)).toBeVisible()
  expect(screen.getByText(label)).toBeVisible()
  fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-03-07' } })
  expect(screen.getByText(label)).toBeVisible()
  fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-03-08' } })
  fireEvent.click(screen.getByText('Gear'))
  const detail = within(screen.getByRole('dialog'))
  expect(detail.getByText('Mar 8, 2026, 11:00 PM')).toBeVisible()
  expect(detail.getByText(completed)).toBeVisible()
  expect(detail.getByText(label)).toBeVisible()
})

test('comparison labels the farm time for both prints without a date filter', async () => {
  const a = { id: 1, print_name: 'Gear', status: 'completed', started_at: '2026-03-09 03:00:00', completed_at: '2026-03-09 03:59:00' }
  const b = { ...a, id: 2, print_name: 'Axle', completed_at: '2026-03-09 04:01:00' }
  const result = { items: [a, b], total: 2, farm_timezone: 'America/New_York' }
  fetcher.mockImplementation(async (url: string) => new Response(JSON.stringify(
    url.startsWith('/api/archives?') ? result : url.startsWith('/api/archives/compare?') ? { a, b } : [])))
  mount('/archives')
  for (const box of await screen.findAllByRole('checkbox')) fireEvent.click(box)
  fireEvent.click(screen.getByRole('button', { name: 'Compare' }))
  const comparison = within(screen.getByRole('dialog'))
  expect(await comparison.findByText('Mar 8, 2026, 11:59 PM')).toBeVisible()
  expect(comparison.getByText('Mar 9, 2026, 12:01 AM')).toBeVisible()
  expect(comparison.getAllByText('Mar 8, 2026, 11:00 PM')).toHaveLength(2)
  expect(comparison.getByText('Farm time (America/New_York)')).toBeVisible()
})

test('URL initialises the accounting filter and the real request carries it', async () => {
  mount('/archives?accounting=unresolved')
  expect(screen.getByLabelText('Filter by filament accounting')).toHaveValue('unresolved')
  await screen.findByText('No prints match these filters')
  expect(fetcher.mock.calls.some(([url]) => url.startsWith('/api/archives?') && new URL(url, 'http://localhost').searchParams.get('accounting') === 'unresolved')).toBe(true)
})
test('invalid URL filter shows All and does not send an invalid accounting value', async () => {
  mount('/archives?accounting=junk')
  expect(screen.getByLabelText('Filter by filament accounting')).toHaveValue('')
  await screen.findByText('No archived prints yet')
  expect(fetcher.mock.calls.filter(([url]) => url.startsWith('/api/archives?')).every(([url]) => !new URL(url, 'http://localhost').searchParams.has('accounting'))).toBe(true)
})
test('real fetchAPI preserves the 409 object message and status', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  fetcher.mockResolvedValue(new Response(JSON.stringify({ detail: { code: 'already_deducted', message: 'Keep the existing deduction.' } }), { status: 409 }))
  await expect(fetchAPI('/archives/1/settle-filament', { method: 'POST' })).rejects.toMatchObject({ message: 'Keep the existing deduction.', status: 409, detail: { code: 'already_deducted' } })
})
