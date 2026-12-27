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

const moveName = 'Another roll took over'
const movable = { ...flagged, shortfall_movable: true }
const choices = {
  archive_id: 9, movable: true, reason: null,
  entries: [{ spool_id: 12, grams_used: 40, shortfall_g: 30 }],
  suggested: [{ spool_id: 18, first_g: 990, last_g: 830, fell_g: 160 }],
}

async function openMove(entries = choices.entries) {
  api.mockResolvedValueOnce(Response.json({ ...choices, entries }))
    .mockResolvedValueOnce(Response.json([{ id: 12 }, { id: 17, filament_name: 'Blue' }, { id: 18, filament_name: 'Green' }]))
  fireEvent.click(screen.getByRole('button', { name: moveName }))
  const modal = within(screen.getByRole('dialog', { name: moveName }))
  await modal.findByRole('combobox', { name: 'Roll that took over' })
  expect(api).toHaveBeenCalledWith('/api/archives/9/filament-shortfall-options', expect.anything())
  return modal
}

test('offers the suggested rolls first, lets the operator choose a shortfall and refreshes the print', async () => {
  const view = mount(movable)
  const modal = await openMove([...choices.entries, { spool_id: 15, grams_used: 2.5, shortfall_g: 1.5 }])
  expect(modal.getByText('Spool 12: 40 g used, 30 g more than the spool held')).toBeVisible()
  expect(modal.getByText('Spool 15: 2.5 g used, 1.5 g more than the spool held')).toBeVisible()
  const target = modal.getByRole('combobox', { name: 'Roll that took over' })
  const options = within(target).getAllByRole('option')
  expect(options).toHaveLength(3)
  expect(options[1]).toHaveTextContent('#18 Green · AMS reading fell 160 g during this print')
  expect(options[1].parentElement).toHaveAttribute('label', 'Suggested rolls')
  expect(options[2]).toHaveTextContent('#17 Blue')
  expect(modal.getByRole('button', { name: 'Move 30 g' })).toBeDisabled()
  fireEvent.change(modal.getByRole('combobox', { name: 'Roll that ran out' }), { target: { value: '15' } })
  expect(modal.getByText("ODIN moves the missing 1.5 g from spool 15 to the roll you choose. That roll's balance is lowered, unless it was weighed, edited or measured after this print. Spool 15 keeps the amount it really gave. You can still correct either amount afterwards.")).toBeVisible()
  const confirm = modal.getByRole('button', { name: 'Move 1.5 g' })
  expect(confirm).toBeDisabled()
  fireEvent.change(target, { target: { value: '18' } })
  const note = modal.getByLabelText('Note (optional)')
  expect(note).toHaveAttribute('maxlength', '200')
  fireEvent.change(note, { target: { value: '  Backup roll  ' } })
  let finish!: (response: Response) => void
  api.mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve }))
    .mockResolvedValueOnce(Response.json({ ...closed, accounting_reason: 'operator_moved_shortfall',
      consumption: [{ spool_id: 15, grams_used: 1, deducted_now_g: 1, shortfall_moved_to: 18 }, { spool_id: 18, grams_used: 1.5 }] }))
  fireEvent.click(confirm)
  expect(api).toHaveBeenCalledWith('/api/archives/9/move-filament-shortfall', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ from_spool_id: 15, to_spool_id: 18, note: 'Backup roll' }),
  }))
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(modal.getByRole('button', { name: 'Cancel' })).toBeDisabled()
  finish(Response.json({ archive_id: 9 }))
  expect(await screen.findByText('1.5 g from spool 18')).toBeVisible()
  expect(screen.getByText('1.0 g from spool 15')).toBeVisible()
  expect(screen.queryByText(/Balance kept:/)).toBeNull()
  expect(screen.getByRole('status')).toHaveFocus()
  expect(screen.queryByRole('button', { name: moveName })).toBeNull()
  view.unmount()
  expect(view.invalidate).toHaveBeenCalledWith({ queryKey: ['archives'] })
})

test.each([closed, flagged])('explains a kept balance only under the affected spool when $accounting_state', archive => {
  mount({ ...archive, consumption: [
    { spool_id: 15, grams_used: 1 }, { spool_id: 18, grams_used: 1.5, balance_kept: true },
  ] })
  const kept = screen.getByText('Balance kept: this roll was weighed, edited or measured after the print.')
  expect(kept).toBeVisible()
  expect(screen.getByText('1.5 g from spool 18')).toContainElement(kept)
})

test('requires settlement permission to move a flagged or previously accepted shortfall', () => {
  permission.allowed = false
  mount(movable)
  mount({ ...closed, shortfall_movable: true })
  expect(screen.queryByRole('button', { name: moveName })).toBeNull()
  expect(api).not.toHaveBeenCalled()
})

test.each([
  { movable: false, entries: choices.entries, reason: 'This print cannot be moved.' },
  { movable: true, entries: [], reason: null },
])('focuses the options alert when movable is $movable and no move is possible', async result => {
  mount(movable)
  api.mockResolvedValueOnce(Response.json({ ...choices, ...result })).mockResolvedValueOnce(Response.json([]))
  fireEvent.click(screen.getByRole('button', { name: moveName }))
  const modal = within(screen.getByRole('dialog', { name: moveName }))
  const alert = await modal.findByRole('alert')
  expect(alert).toHaveTextContent(result.reason ?? 'Reload this print before trying again.')
  expect(alert).toHaveFocus()
  expect(modal.queryByRole('combobox')).toBeNull()
})

test('focuses a move refusal and requires a fresh read before trying again', async () => {
  const view = mount(movable)
  const modal = await openMove()
  const message = 'Weigh this spool first, then try again.'
  api.mockResolvedValueOnce(Response.json({ detail: { code: 'unknown_balance', message } }, { status: 409 }))
  fireEvent.change(modal.getByRole('combobox'), { target: { value: '17' } })
  fireEvent.click(modal.getByRole('button', { name: 'Move 30 g' }))
  expect(await modal.findByRole('alert')).toHaveTextContent(message)
  expect(modal.getByRole('alert')).toHaveFocus()
  expect(modal.getByRole('button', { name: 'Move 30 g' })).toBeDisabled()
  fireEvent.click(modal.getByRole('button', { name: 'Cancel' }))
  expect(screen.getByRole('button', { name: 'Reload this print' })).toBeEnabled()
  view.unmount()
  expect(view.invalidate).not.toHaveBeenCalled()
})

test('a stored move still refreshes the list when re-reading an accepted print fails', async () => {
  const view = mount({ ...closed, shortfall_movable: true })
  const modal = await openMove()
  api.mockResolvedValueOnce(Response.json({ archive_id: 9 })).mockRejectedValueOnce(new Error('Offline'))
  fireEvent.change(modal.getByRole('combobox'), { target: { value: '18' } })
  fireEvent.click(modal.getByRole('button', { name: 'Move 30 g' }))
  expect(await modal.findByRole('alert')).toHaveTextContent('Filament was settled')
  fireEvent.click(modal.getByRole('button', { name: 'Cancel' }))
  expect(screen.getByRole('button', { name: 'Reload this print' })).toBeEnabled()
  expect(view.invalidate).not.toHaveBeenCalledWith({ queryKey: ['archives'] })
  view.unmount()
  expect(view.invalidate).toHaveBeenCalledWith({ queryKey: ['archives'] })
})

test('another shortfall shows the flag again with both actions', async () => {
  mount(movable)
  const modal = await openMove()
  api.mockResolvedValueOnce(Response.json({ archive_id: 9 })).mockResolvedValueOnce(Response.json({
    ...movable, accounting_cause: { title: 'This roll ran out too' }, accounting_settled: closed.accounting_settled,
    consumption: [{ spool_id: 18, grams_used: 30, inventory_shortfall_g: 5 }],
  }))
  fireEvent.change(modal.getByRole('combobox'), { target: { value: '18' } })
  fireEvent.click(modal.getByRole('button', { name: 'Move 30 g' }))
  expect(await screen.findByText('This roll ran out too')).toBeVisible()
  expect(screen.getByRole('status')).toHaveFocus()
  expect(screen.queryByText(/Filament settled by Kai/)).toBeNull()
  expect(screen.getByRole('button', { name })).toBeEnabled()
  expect(screen.getByRole('button', { name: moveName })).toBeEnabled()
})
