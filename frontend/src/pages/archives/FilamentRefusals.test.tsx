import '../../test/preloadLocales'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { I18nProvider } from '../../contexts/I18nContext'
import type { Archive } from '../../types'
import FilamentAccounting from './FilamentSettlement'
import SettlementForm from './SettlementForm'
import FilamentCorrection from './FilamentCorrection'
import FilamentShortfall from './FilamentShortfall'
import MoveFilamentShortfall from './MoveFilamentShortfall'

vi.mock('../../permissions', () => ({ canDo: () => true }))

const noop = () => {}
const archive = { id: 8, accounting_state: 'unresolved' } as Archive
const props = { archive, onCommitted: noop, onClose: noop, onSaved: noop }
const preview = { archive_id: 8, job_id: 1, settleable: true, grams: {}, suggested: [], manual_usage: [],
  balance_set_after_print: [], prior_usage: 'marker' }
const line = { spool_id: 1, grams_recorded: 12, grams_used: 12, minimum_g: 0 }
const busy = 'Die Filamentdaten werden gerade bearbeitet. Aktualisiere die Ansicht und versuche es erneut.'
const blocked = 'Für diesen Druck steht keine Prüfung der Spulenrestmenge an. Es wurde nichts geändert.'
const form = <SettlementForm id={8} onBusy={noop} onCancel={noop} onRefresh={noop} onSaved={noop} />
const correction = <FilamentCorrection id={8} onRefresh={noop} />
const move = <MoveFilamentShortfall {...props} />

function show(content: React.ReactNode, data: object, detail: unknown = { code: 'busy', text: 'busy', params: {}, message: 'Busy' }) {
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (init.method === 'POST') return Response.json({ detail }, { status: 409 })
    if (url.startsWith('/api/spools?')) return Response.json([{ id: 17 }])
    return Response.json(url === '/api/archives/8' ? archive : data)
  }))
  render(<QueryClientProvider client={new QueryClient()}><I18nProvider localOnly>{content}</I18nProvider></QueryClientProvider>)
}

beforeEach(() => localStorage.setItem('odin-locale', 'de'))
afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.removeItem('odin-locale') })

test('translates the archive explanation when the print cannot be settled', () => {
  show(<FilamentAccounting archive={{ ...archive, accounting_cause: {
    code: 'not_settleable', text: 'imported', title: 'History', next_step: '',
  } }} />, {})
  expect(screen.getByText('Für diesen importierten Verlauf gibt es keinen Druck zum Abrechnen.')).toBeVisible()
})

test.each([
  ['invalid_balance', 'Die Restmenge von Spule 17 ist ungültig. Korrigiere die Restmenge oder wiege die Spule und versuche es erneut.'],
  ['new_server_key', 'Server sentence'],
  [undefined, 'Server sentence'],
])('settlement preview uses the translated sentence or server fallback for %s', async (text, expected) => {
  show(form, { ...preview, settleable: false, not_settleable: 'Server sentence',
    not_settleable_text: text, not_settleable_params: { spool_id: 17 } })
  expect(await screen.findByRole('alert')).toHaveTextContent(expected)
})

test.each([false, true])('translates a refused settlement and preserves the queue code (queue %s)', async queue => {
  show(queue ? <SettlementForm id={8} queue onBusy={noop} onCancel={noop} onSettled={noop} /> : form, preview,
    { code: 'invalid_balance', text: 'invalid_balance', params: { spool_id: 17 }, message: 'Invalid balance' })
  const button = await screen.findByRole('button', { name: 'Bestehenden Abzug beibehalten' })
  await waitFor(() => expect(button).toBeEnabled())
  fireEvent.click(button)
  expect((await screen.findByRole('alert')).textContent).toBe((queue ? 'invalid_balance · ' : '') +
    'Die Restmenge von Spule 17 ist ungültig. Korrigiere die Restmenge oder wiege die Spule und versuche es erneut.')
})

test('translates the correction reason for the print and a separate reason on a spool', async () => {
  show(correction, { reason: 'Finish first', reason_text: 'finish_print', reason_params: {}, spools: [
    { ...line, can_correct: false, reason: null },
    { ...line, spool_id: 2, can_correct: false, reason: 'External', reason_text: 'spoolman', reason_params: {} },
  ] })
  expect(await screen.findByText('Beende diesen Druck, bevor du den Filamentverbrauch korrigierst.')).toBeVisible()
  expect(screen.getByText('Der Bestand dieser Spule wird in Spoolman verwaltet.')).toBeVisible()
})

test('translates a refused correction', async () => {
  show(correction, { spools: [{ ...line, can_correct: true }] })
  fireEvent.click(await screen.findByRole('button', { name: 'Filamentverbrauch korrigieren' }))
  fireEvent.click(screen.getByRole('button', { name: 'Kein Material verbraucht' }))
  fireEvent.change(screen.getByRole('textbox', { name: /Grund für die Korrektur/ }), { target: { value: 'Fehler' } })
  fireEvent.click(screen.getByRole('button', { name: 'Korrektur speichern' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(busy)
})

test('translates a blocked undo', async () => {
  show(correction, { spools: [{ ...line, correction: { balance_changed: true, undo_reason: 'Unavailable',
    undo_reason_text: 'unavailable', undo_reason_params: {} } }] })
  expect(await screen.findByText('Diese Spule wurde archiviert, mit einer anderen zusammengeführt oder gelöscht.')).toBeVisible()
})

test('translates a refused undo', async () => {
  show(correction, { spools: [{ ...line, correction: { balance_changed: true } }] })
  fireEvent.click(await screen.findByRole('button', { name: 'Rückgängig' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(busy)
})

test('translates a refused Keep as recorded', async () => {
  show(<FilamentShortfall {...props} />, {})
  fireEvent.click(screen.getByRole('button', { name: 'Wie erfasst übernehmen' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(busy)
})

test('translates the move options reason', async () => {
  show(move, { movable: false, reason: 'Not flagged', reason_text: 'not_flagged', reason_params: {} })
  expect(await screen.findByRole('alert')).toHaveTextContent(blocked)
})

test('translates a refused move', async () => {
  show(move, { movable: true, entries: [{ spool_id: 1, shortfall_g: 30 }] })
  fireEvent.change(await screen.findByRole('combobox'), { target: { value: '17' } })
  fireEvent.click(screen.getByRole('button', { name: '30 g übertragen' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(busy)
})
