import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import type { Archive } from '../../../types'
import FilamentAccounting from '../FilamentSettlement'

const permission = vi.hoisted(() => ({ allowed: true, correct: false }))
vi.mock('../../../permissions', () => ({ canDo: (action: string) =>
  action === 'archives.settle_filament' ? permission.allowed : action === 'archives.correct_filament' && permission.correct }))

const flagged = {
  id: 9, accounting_state: 'reconciliation_required', shortfall_closable: true,
  consumption: [{ spool_id: 12, grams_used: 40, inventory_shortfall_g: 30, deducted_now_g: 40 },
    { spool_id: 15, grams_used: 2.5, inventory_shortfall_g: 0 }, { spool_id: null, grams_used: null }],
} as Archive
const closed = { ...flagged, accounting_state: 'accounted', accounting_reason: 'operator_accepted_shortfall',
  shortfall_closable: false, accounting_settled: { by: 'Kai', at: '2026-12-22T12:00:00Z' } }
const name = 'Keep as recorded'
const api = vi.fn()

function mount(archive = flagged) {
  const client = new QueryClient()
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const view = render(<QueryClientProvider client={client}><FilamentAccounting archive={archive} /></QueryClientProvider>)
  return { ...view, invalidate }
}

function open() {
  fireEvent.click(screen.getByRole('button', { name }))
  return within(screen.getByRole('dialog', { name }))
}

beforeEach(() => {
  permission.allowed = true
  permission.correct = false
  api.mockReset()
  vi.stubGlobal('fetch', api)
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

test('a closed shortfall explains why correction is unavailable without showing a load error', async () => {
  permission.correct = true
  const message = 'This spool ran out during the print, so ODIN does not know how much it really gave.'
  // The preview answers 200 and carries the refusal per spool, as for every other correction refusal.
  api.mockResolvedValueOnce(Response.json({ archive_id: 9, reason: message, spools: [{ spool_id: 7, grams_recorded: 40,
    minimum_g: 0, grams_used: 40, can_correct: false, reason: message, correction: null }] }))
  mount(closed)
  expect(await screen.findByText(message)).toBeVisible()
  expect(api).toHaveBeenCalledWith('/api/archives/9/filament-correction', expect.anything())
  expect(screen.queryByRole('alert')).toBeNull()
  expect(screen.queryByRole('button')).toBeNull()
})

test.each([
  ['accounted', true, true],
  ['unresolved', true, true],
  ['reconciliation_required', false, true],
  ['reconciliation_required', undefined, true],
  ['reconciliation_required', true, false],
] as const)('hides the action for state %s, closable %s, permission %s', (state, closable, allowed) => {
  permission.allowed = allowed
  mount({ ...flagged, accounting_state: state, shortfall_closable: closable })
  expect(screen.queryByRole('button', { name })).toBeNull()
})

test('shows each named spool, explains the effect and allows cancellation without a request', () => {
  mount()
  const modal = open()
  expect(modal.getByText('Spool 12: 40 g used, 30 g more than the spool held')).toBeVisible()
  expect(modal.getByText('Spool 15: 2.5 g used, 0 g more than the spool held')).toBeVisible()
  expect(modal.getAllByText(/^Spool /)).toHaveLength(2)
  expect(modal.getByText('ODIN already took what the spool held. Keeping the print as recorded closes this review and changes no spool balance.')).toBeVisible()
  expect(modal.getByLabelText('Note (optional)')).toHaveAttribute('maxlength', '200')
  fireEvent.click(modal.getByRole('button', { name: 'Cancel' }))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(api).not.toHaveBeenCalled()
})

test('locks the dialog during submission, refreshes and focuses the settled line before refreshing the list', async () => {
  let finish!: (response: Response) => void
  api.mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve }))
    .mockResolvedValueOnce(Response.json(closed))
  const view = mount()
  const modal = open()
  fireEvent.change(modal.getByLabelText('Note (optional)'), { target: { value: 'Checked both' } })
  fireEvent.click(modal.getByRole('button', { name }))
  for (const button of modal.getAllByRole('button')) expect(button).toBeDisabled()
  fireEvent.keyDown(document, { key: 'Escape' })
  fireEvent.click(screen.getByRole('dialog'))
  expect(screen.getByRole('dialog')).toBeVisible()
  expect(api).toHaveBeenCalledOnce()
  expect(api).toHaveBeenCalledWith('/api/archives/9/accept-filament-shortfall', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ note: 'Checked both' }),
  }))
  finish(Response.json({ archive_id: 9, accounting_state: 'accounted', accounting_reason: 'operator_accepted_shortfall' }))
  expect(await screen.findByText(/Filament settled by Kai/)).toBeVisible()
  expect(screen.getByText('40.0 g from spool 12')).toBeVisible()
  expect(screen.queryByText(/deducted now/)).toBeNull()
  expect(api).toHaveBeenLastCalledWith('/api/archives/9', expect.anything())
  expect(screen.getByRole('status')).toHaveFocus()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.queryByRole('button', { name })).toBeNull()
  expect(view.invalidate).not.toHaveBeenCalled()
  view.unmount()
  expect(view.invalidate).toHaveBeenCalledWith({ queryKey: ['archives'] })
})

test('shows the server refusal and requires a reload on dismissal', async () => {
  const message = 'Filament records are busy. Refresh and try again.'
  api.mockResolvedValueOnce(Response.json({ detail: { code: 'busy', message } }, { status: 409 }))
    .mockResolvedValueOnce(Response.json(flagged))
  mount()
  const modal = open()
  fireEvent.click(modal.getByRole('button', { name }))
  expect(await modal.findByRole('alert')).toHaveTextContent(message)
  expect(modal.getByRole('button', { name })).toBeDisabled()
  expect(modal.getByRole('alert')).toHaveFocus()
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(screen.getByText('Reload this print before trying again.')).toBeVisible()
  expect(screen.getByRole('status')).toHaveFocus()
  expect(screen.queryByRole('button', { name })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Reload this print' }))
  expect(await screen.findByRole('button', { name })).toBeEnabled()
})

test('a failed refresh after acceptance still refreshes the review list on dismissal', async () => {
  api.mockResolvedValueOnce(Response.json({ archive_id: 9 })).mockRejectedValueOnce(new Error('Offline'))
  const view = mount()
  const modal = open()
  fireEvent.click(modal.getByRole('button', { name }))
  expect(await modal.findByRole('alert')).toHaveTextContent('Filament was settled')
  fireEvent.click(modal.getByRole('button', { name: 'Cancel' }))
  expect(view.invalidate).not.toHaveBeenCalled()
  view.unmount()  // the operator closes the print without pressing Reload
  expect(view.invalidate).toHaveBeenCalledWith({ queryKey: ['archives'] })
})

test('a refusal before anything was stored does not refresh the review list', async () => {
  api.mockResolvedValueOnce(Response.json({ detail: { code: 'busy', message: 'Filament records are busy.' } }, { status: 409 }))
  const view = mount()
  const modal = open()
  fireEvent.click(modal.getByRole('button', { name }))
  await modal.findByRole('alert')
  fireEvent.click(modal.getByRole('button', { name: 'Cancel' }))
  view.unmount()
  expect(view.invalidate).not.toHaveBeenCalled()
})

test('a failed refresh after acceptance offers reload without another POST', async () => {
  api.mockResolvedValueOnce(Response.json({ archive_id: 9 })).mockRejectedValueOnce(new Error('Offline'))
    .mockResolvedValueOnce(Response.json(closed))
  mount()
  const modal = open()
  fireEvent.click(modal.getByRole('button', { name }))
  expect(await modal.findByRole('alert')).toHaveTextContent('Filament was settled')
  expect(modal.getByRole('button', { name })).toBeDisabled()
  fireEvent.click(modal.getByRole('button', { name: 'Cancel' }))
  fireEvent.click(screen.getByRole('button', { name: 'Reload this print' }))
  expect(await screen.findByText(/Filament settled by Kai/)).toBeVisible()
  expect(api.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(1)
})
