import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { spoolman, type SpoolmanDelivery } from '../../api/inventory'
import { DeliveryCount, SpoolDeliveries } from './SpoolmanDeliveries'

afterEach(() => { cleanup(); vi.restoreAllMocks() })

function mount(canAct: boolean, changes: Partial<SpoolmanDelivery> = {}) {
  const row: SpoolmanDelivery = { id: 'a', attempts: 2, state: 'outcome_unknown', reason: 'HTTP 503',
    created_at: new Date(Date.now() - 3600000).toISOString(), grams_used: 3.5, spoolman_spool_id: 42,
    upstream_used_before: 33, legacy: false, legacy_hold: false, waiting: false, ...changes }
  vi.spyOn(spoolman, 'deliveries').mockResolvedValue({ linked_id: 42, current_used: 37, can_act: canAct, rows: [row] })
  vi.spyOn(spoolman, 'deliverySummary').mockResolvedValue({ count: 1, spools: { 7: 1 } })
  const decide = vi.spyOn(spoolman, 'decide').mockResolvedValue({ success: true })
  render(<QueryClientProvider client={new QueryClient()}>
    <DeliveryCount audience="1" /><SpoolDeliveries spoolId={7} count={1} />
  </QueryClientProvider>)
  fireEvent.click(screen.getByRole('button', { name: 'Spoolman · 1 to review' }))
  return { decide, row }
}

it.each([['Send again', 'send_again'], ['Mark as sent', 'mark_sent']])('submits %s for the reviewed attempt', async (label, action) => {
  const { decide, row } = mount(true)
  expect(await screen.findByText('1 failed or unconfirmed delivery')).toBeVisible()
  expect(await screen.findByText('Used before sending · 33 g')).toBeVisible()
  expect(screen.getByText('Used now · 37 g')).toBeVisible()
  expect(screen.getByText(/1 hour ago · 2 attempts/)).toBeVisible()
  expect(screen.getByText(/Result unknown · 3.5 g/)).toBeVisible()
  expect(decide).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: label }))
  await waitFor(() => expect(decide).toHaveBeenCalledWith(7, row, action))
})

it('keeps the evidence read only for non-admins', async () => {
  mount(false)
  expect(await screen.findByText('Used now · 37 g')).toBeVisible()
  expect(screen.queryByRole('button', { name: /Retry now|Send again|Mark as sent/ })).toBeNull()
})

it('offers the two decisions for older pending deductions', async () => {
  mount(true, { legacy: true, legacy_hold: true, state: 'pending' })
  expect(await screen.findByText('Restored from backup.')).toBeVisible()
  expect(screen.getByRole('button', { name: 'Send again' })).toBeEnabled()
  expect(screen.getByRole('button', { name: 'Mark as sent' })).toBeEnabled()
})

it('explains why later deliveries cannot be retried', async () => {
  mount(true, { state: 'pending', waiting: true })
  expect(await screen.findByText('Waiting behind an earlier delivery.')).toBeVisible()
  expect(screen.getByRole('button', { name: 'Retry now' })).toBeDisabled()
})
