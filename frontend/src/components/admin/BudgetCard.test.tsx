import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useJobMutations } from '../../hooks/useJobMutations'
import toast from 'react-hot-toast'
import BudgetCard from './BudgetCard'
import { fetchAPI } from '../../api/client'

vi.mock('react-hot-toast', () => ({ default: Object.assign(vi.fn(), { error: vi.fn() }) }))

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.clearAllMocks() })

const state = { can_edit: true, amount: 10, mode: 'warn', spent: 4, reserved: 3, remaining: 3, currency: 'GBP', unpriced_jobs: 2 }
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status })

it.each([3, null])('displays usage and saves limits for scope %s', async groupId => {
  const savePath = groupId ? '/api/orgs/3/settings' : '/api/admin/budgets/unscoped'
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/orgs') return json([{ id: 4, name: 'Art' }])
    if (url === '/api/budgets/current') return json(state)
    if (url === savePath && init?.method === 'PUT') return json({})
    throw Error(url)
  })
  vi.stubGlobal('fetch', fetcher)
  render(<BudgetCard groupId={groupId} />)
  expect(await screen.findByRole('meter')).toHaveAttribute('aria-valuenow', '7')
  expect(screen.getByText(/Spent GBP 4.00 · Reserved GBP 3.00 · Remaining GBP 3.00/)).toBeVisible()
  expect(screen.getByText('2 prints have no cost and are not counted.')).toBeVisible()
  expect(screen.getByText('Prints with no estimated cost (for example from an uploaded file) are not counted and are never blocked.')).toBeVisible()
  fireEvent.change(screen.getByLabelText(/Monthly amount/), { target: { value: '' } })
  fireEvent.change(screen.getByLabelText(/When a print/), { target: { value: 'block' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save budget' }))
  expect(await screen.findByText('Monthly budget saved.')).toBeVisible()
  expect(fetcher).toHaveBeenCalledWith(savePath, expect.objectContaining({
    method: 'PUT', body: JSON.stringify({ budget_amount: null, budget_mode: 'block' }),
  }))
})

it('shows the selected organisation’s usage and saves its own budget', async () => {
  const fetcher = vi.fn(async (url: string) => json(url.endsWith('/orgs') ? [{ id: 4, name: 'Art' }]
    : url.endsWith('/current') ? state : { budget_usage: { ...state, amount: 45, mode: 'block', reserved: 7, currency: 'EUR' } }))
  vi.stubGlobal('fetch', fetcher)
  render(<BudgetCard groupId={null} />)
  await screen.findByRole('option', { name: 'Art' })
  fireEvent.change(screen.getByLabelText('Budget for'), { target: { value: '4' } })
  expect(await screen.findByRole('spinbutton')).toHaveValue(45)
  expect(screen.getByRole('meter')).toHaveAttribute('aria-valuenow', '11')
  expect(screen.getByText(/Reserved EUR 7.00/)).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'Save budget' }))
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith('/api/orgs/4/settings', expect.objectContaining({ method: 'PUT' })))
})

it('displays one warning per successful creation and the server refusal on a blocked print', async () => {
  const warning = 'This would go over the March budget (3.00 GBP left, this print is about 5.00 GBP).'
  const fetcher = vi.fn().mockResolvedValueOnce(json({ budget_warning: warning }))
    .mockResolvedValueOnce(json([{ budget_warning: warning }, { budget_warning: warning }]))
    .mockResolvedValueOnce(json({ detail: warning, error: { code: 'quota_exceeded', reason: 'budget_exceeded' } }, 429))
  vi.stubGlobal('fetch', fetcher)
  await fetchAPI('/jobs', { method: 'POST' })
  await fetchAPI('/jobs/bulk', { method: 'POST' })
  expect(toast).toHaveBeenCalledTimes(2)
  expect(toast).toHaveBeenCalledWith(warning, expect.anything())
  const client = new QueryClient()
  const { result } = renderHook(useJobMutations, { wrapper: ({ children }) =>
    <QueryClientProvider client={client}>{children}</QueryClientProvider> })
  act(() => result.current.createJob.mutate({ item_name: 'Bracket' }))
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining(warning)))
  expect(toast.error).toHaveBeenCalledTimes(1)
})

it('shows the unpriced explanation with an empty read-only budget and disables editing', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json({ ...state, can_edit: false, unpriced_jobs: 0 })))
  render(<BudgetCard groupId={3} />)
  expect(await screen.findByText('Prints with no estimated cost (for example from an uploaded file) are not counted and are never blocked.')).toBeVisible()
  expect(screen.getByLabelText(/Monthly amount/)).toBeDisabled()
  expect(screen.getByLabelText(/When a print/)).toBeDisabled()
  expect(screen.queryByRole('button', { name: 'Save budget' })).toBeNull()
  expect(screen.getByRole('meter')).toBeVisible()
})
