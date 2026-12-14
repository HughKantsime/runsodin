import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { spoolman, type SpoolmanDelivery } from '../../api/inventory'
import { DeliveryCount, SpoolDeliveries } from './SpoolmanDeliveries'

afterEach(() => { cleanup(); vi.restoreAllMocks() })

function mount(canAct: boolean, changes: Partial<SpoolmanDelivery> = {}, configured = true) {
  const row: SpoolmanDelivery = { id: 'a', attempts: 2, state: 'outcome_unknown', reason: 'HTTP 503',
    created_at: new Date(Date.now() - 3600000).toISOString(), grams_used: 3.5, spoolman_spool_id: 42,
    upstream_used_before: 33, legacy: false, legacy_hold: false, waiting: false, same_server: true, different_server: false, ...changes }
  vi.spyOn(spoolman, 'deliveries').mockResolvedValue({ linked_id: 42, current_used: 37, can_act: canAct, server_configured: configured, rows: [row] })
  vi.spyOn(spoolman, 'deliverySummary').mockResolvedValue({ count: 1, spools: { 7: 1 }, can_review_unassigned: canAct })
  const decide = vi.spyOn(spoolman, 'decide').mockResolvedValue({ success: true })
  render(<QueryClientProvider client={new QueryClient()}>
    <DeliveryCount audience="1" /><SpoolDeliveries spoolId={7} count={1} />
  </QueryClientProvider>)
  fireEvent.click(screen.getByRole('button', { name: 'Spoolman · 1 to review' }))
  return { decide, row }
}

it.each([['Send again', 'send_again'], ['Mark as sent', 'mark_sent'], ['Set aside', 'set_aside']])('submits %s for the reviewed attempt', async (label, action) => {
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
  expect(screen.queryByRole('button', { name: /Retry now|Send again|Mark as sent|Set aside|without a matching/ })).toBeNull()
})

it('offers all three decisions for held pending deductions', async () => {
  mount(true, { legacy: true, legacy_hold: true, state: 'pending' })
  expect(await screen.findByText('Restored from backup.')).toBeVisible()
  expect(screen.getByRole('button', { name: 'Send again' })).toBeEnabled()
  expect(screen.getByRole('button', { name: 'Mark as sent' })).toBeEnabled()
  expect(screen.getByRole('button', { name: 'Set aside' })).toBeEnabled()
})

it.each(['failed', 'outcome_unknown'] as const)('blocks sending %s to a different server', async state => {
  mount(true, { state, different_server: true, same_server: false })
  expect(await screen.findByText(/different Spoolman server/)).toBeVisible()
  expect(screen.queryByText(/Used now/)).toBeNull()
  expect(screen.getByRole('button', { name: /Send again|Retry now/ })).toBeDisabled()
  expect(screen.getByRole('button', { name: 'Mark as sent' })).toBeEnabled()
  expect(screen.getByRole('button', { name: 'Set aside' })).toBeEnabled()
})

it('keeps failed deliveries retryable and set-aside history read only', async () => {
  const { row, decide } = mount(true, { state: 'failed' })
  expect(await screen.findByRole('button', { name: 'Retry now' })).toBeEnabled()
  vi.mocked(spoolman.deliveries).mockResolvedValue({ linked_id: 42, current_used: null, can_act: true, server_configured: true,
    rows: [{ ...row, state: 'set_aside' }] })
  fireEvent.click(screen.getByRole('button', { name: 'Set aside' }))
  expect(await screen.findByText(/Set aside · 3.5 g/)).toBeVisible()
  expect(decide).toHaveBeenCalledWith(7, row, 'set_aside')
  expect(screen.queryByRole('button', { name: /Retry now|Set aside/ })).toBeNull()
})

it('explains why later deliveries cannot be retried', async () => {
  mount(true, { state: 'pending', waiting: true })
  expect(await screen.findByText('Waiting behind an earlier delivery.')).toBeVisible()
  expect(screen.getByRole('button', { name: 'Retry now' })).toBeDisabled()
})

it('only offers closure when the original server was never recorded', async () => {
  mount(true, { state: 'pending', legacy: true, same_server: false })
  expect(await screen.findByText(/cannot verify the original Spoolman server/)).toBeVisible()
  expect(screen.queryByRole('button', { name: /Retry now|Send again/ })).toBeNull()
  expect(screen.getByRole('button', { name: 'Mark as sent' })).toBeEnabled()
  expect(screen.getByRole('button', { name: 'Set aside' })).toBeEnabled()
})

it.each([
  ['pending', false, false], ['pending', true, true], ['failed', false, true], ['outcome_unknown', false, true],
] as const)('limits %s actions with no URL and legacy hold %s', async (state, held, review) => {
  mount(true, { state, legacy: held, legacy_hold: held, same_server: false }, false)
  expect(await screen.findByText('Set the Spoolman URL in Settings first.')).toBeVisible()
  expect(screen.queryByText(/different Spoolman server|Used now/)).toBeNull()
  expect(screen.queryByRole('button', { name: /Retry now|Send again/ })).toBeNull()
  expect(!!screen.queryByRole('button', { name: 'Mark as sent' })).toBe(review)
  expect(!!screen.queryByRole('button', { name: 'Set aside' })).toBe(review)
})

it.each([
  ['failed', true, false],
  ['outcome_unknown', false, false],
  ['outcome_unknown', true, true],
] as const)('reviews an unmatched %s delivery in Settings with same server %s', async (state, sameServer, resend) => {
  const { row, decide } = mount(true, { state, same_server: sameServer, different_server: !sameServer, reason: 'unlinked' })
  fireEvent.click(screen.getByRole('button', { name: 'Spoolman · 1 to review' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Deliveries without a matching ODIN spool' }))
  expect(await screen.findByText('The spool was unlinked.')).toBeVisible()
  expect(spoolman.deliveries).toHaveBeenCalledWith('unassigned')
  expect(screen.getByRole('button', { name: 'Mark as sent' })).toBeEnabled()
  expect(screen.queryByRole('button', { name: 'Retry now' })).toBeNull()
  expect(!!screen.queryByRole('button', { name: 'Send again' })).toBe(resend)
  fireEvent.click(screen.getByRole('button', { name: 'Set aside' }))
  await waitFor(() => expect(decide).toHaveBeenCalledWith('unassigned', row, 'set_aside'))
})
