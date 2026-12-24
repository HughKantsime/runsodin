import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import type { Archive } from '../../types'
import FilamentAccounting from './FilamentSettlement'

const permission = vi.hoisted(() => ({ allowed: true }))
vi.mock('../../permissions', () => ({ canDo: (key: string) => permission.allowed && key === 'archives.correct_filament' }))

const archive = { id: 8, accounting_state: 'accounted' } as Archive
const api = vi.fn()
const button = (name: string) => screen.getByRole('button', { name })
const reason = () => screen.getByLabelText('Reason for correction (required)')
const field = (id: number) => screen.getByLabelText(`Grams used from spool ${id}`)
let changes: { spool_id: number; grams_used: number }[]
let refusal: boolean
let reloadFailed: boolean
let minimum: number
let blocked: Record<number, string>
let undoReason: string | null
let recorded: (number | null)[]
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><FilamentAccounting archive={archive} /></QueryClientProvider>)
  return client
}
async function open() {
  const client = mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Correct filament used' }))
  return client
}

beforeEach(() => {
  changes = []
  refusal = false
  reloadFailed = false
  minimum = 0
  blocked = {}
  undoReason = null
  recorded = [23.95, 15]
  permission.allowed = true
  api.mockReset().mockImplementation(async (url: string, init: RequestInit) => {
    if (url === '/api/archives/8') return Response.json({ ...archive,
      accounting_settled: { by: 'Jo', at: '2026-12-22T12:00:00Z' }, consumption: changes })
    if (url === '/api/archives/8/filament-correction') {
      if (reloadFailed) return Response.json({}, { status: 503 })
      return Response.json({ archive_id: 8, spools: recorded.map((grams, index) => {
        const change = changes.find(s => s.spool_id === index + 1)
        return { spool_id: index + 1, grams_recorded: grams, grams_used: change?.grams_used ?? grams, minimum_g: index ? 0 : minimum,
          can_correct: !changes.length && !blocked[index + 1], reason: blocked[index + 1],
          correction: change && { by: 'Kai', at: '2026-12-23T12:00:00Z',
            grams_recorded: grams, grams_corrected: change.grams_used, balance_changed: index === 0, undo_reason: undoReason } }
      }) })
    }
    if (init.method === 'POST' && url === '/api/archives/8/correct-filament') {
      if (refusal) return Response.json({ detail: 'Stock for this spool is kept in Spoolman.' }, { status: 409 })
      changes = JSON.parse(String(init.body)).spools
      return Response.json({ spools: changes })
    }
    if (init.method === 'POST' && url === '/api/archives/8/undo-filament-correction') {
      changes = []
      return Response.json({ spools: [] })
    }
    throw new Error(url)
  })
  vi.stubGlobal('fetch', api)
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

test('zero shortcut, required note, corrected amounts and undo for the whole print', async () => {
  await open()
  expect(screen.getByText('Spool 1 · 23.95 g recorded')).toBeVisible()
  fireEvent.click(button('No material was used'))
  expect(field(1)).toHaveValue('0')
  expect(field(2)).toHaveValue('0')
  expect(button('Save correction')).toBeDisabled()
  fireEvent.change(reason(), { target: { value: '  No extrusion  ' } })
  fireEvent.click(button('Save correction'))
  expect(await screen.findByText(/Filament corrected by Kai on .*23.95 g to 0 g/)).toBeVisible()
  const kept = 'The spool balance stayed the same.'
  expect(within(screen.getByText('Spool 1').parentElement!).queryByText(kept)).toBeNull()
  expect(within(screen.getByText('Spool 2').parentElement!).getByText(kept)).toBeVisible()
  const request = api.mock.calls.find(([url]) => url.endsWith('/correct-filament'))!
  expect(JSON.parse(request[1].body)).toEqual({ note: 'No extrusion',
    spools: [{ spool_id: 1, grams_used: 0 }, { spool_id: 2, grams_used: 0 }] })
  await waitFor(() => expect(button('Undo')).toBeEnabled())
  fireEvent.click(button('Undo'))
  await screen.findByRole('button', { name: 'Correct filament used' })
  expect(changes).toEqual([])
  expect(screen.queryByText(/Filament corrected by/)).toBeNull()
})

test('submits only lower amounts and accepts a decimal comma', async () => {
  const client = await open()
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  fireEvent.change(reason(), { target: { value: 'Stopped early' } })
  for (const value of ['-1', 'Infinity', '23.95', '24']) {
    fireEvent.change(field(1), { target: { value } })
    expect(button('Save correction')).toBeDisabled()
  }
  fireEvent.change(field(1), { target: { value: '12,5' } })
  fireEvent.click(button('Save correction'))
  await screen.findByText(/23.95 g to 12.5 g/)
  expect(changes).toEqual([{ spool_id: 1, grams_used: 12.5 }])
  expect(screen.getByText('12.5 g from spool 1')).toBeVisible()
  for (const key of ['archives', 'archive-compare', 'spools', 'spool-history', 'job-cost', 'jobs', 'printers', 'maintenance']) {
    expect(invalidate).toHaveBeenCalledWith({ queryKey: [key] })
  }
})

test('every typed amount must be a plain decimal in its own range', async () => {
  minimum = 10
  await open()
  expect(screen.queryByText('No material was used')).toBeNull()
  fireEvent.change(reason(), { target: { value: 'Stopped early' } })
  fireEvent.change(field(2), { target: { value: '8.5' } })
  expect(button('Save correction')).toBeEnabled()
  for (const value of ['9.99', '23.95', '24']) {
    fireEvent.change(field(1), { target: { value } })
    expect(field(1)).toHaveAccessibleDescription('Enter a number from 10 up to but not including 23.95.')
    expect(button('Save correction')).toBeDisabled()
  }
  for (const value of ['0x10', '1e2', '1e1', '   ', '12.3,4', '12..3', '+11']) {
    fireEvent.change(field(1), { target: { value } })
    expect(field(1)).toHaveAccessibleDescription('Use digits and at most one decimal point or comma.')
    expect(button('Save correction')).toBeDisabled()
  }
  fireEvent.change(field(1), { target: { value: '10' } })
  expect(button('Save correction')).toBeEnabled()
  expect(screen.queryByRole('alert')).toBeNull()
})

test('shows precise range limits and accepts the manual minimum', async () => {
  minimum = 10.124
  recorded = [23.956789]
  await open()
  expect(screen.getByText('Spool 1 · 23.96 g recorded')).toBeVisible()
  fireEvent.change(reason(), { target: { value: 'Stopped early' } })
  for (const value of ['10.12', '23.956789']) {
    fireEvent.change(field(1), { target: { value } })
    expect(field(1)).toHaveAccessibleDescription('Enter a number from 10.124 up to but not including 23.956789.')
    expect(button('Save correction')).toBeDisabled()
  }
  fireEvent.change(field(1), { target: { value: '10.124' } })
  expect(screen.queryByRole('alert')).toBeNull()
  fireEvent.click(button('Save correction'))
  await screen.findByText(/23.96 g to 10.12 g/)
  expect(changes).toEqual([{ spool_id: 1, grams_used: 10.124 }])
})

test('shows at most two decimals and a reason in place of blocked undo', async () => {
  recorded = [23.9567]
  undoReason = 'The delivered record for this job is locked.'
  await open()
  expect(screen.getByText('Spool 1 · 23.96 g recorded')).toBeVisible()
  fireEvent.change(field(1), { target: { value: '10.125' } })
  fireEvent.change(reason(), { target: { value: 'Stopped early' } })
  fireEvent.click(button('Save correction'))
  await screen.findByText(/23.96 g to 10.13 g/)
  expect(screen.getByText(undoReason)).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull()
})

test('a blocked line has a reason instead of an input', async () => {
  blocked = { 2: 'Stock for this spool is kept in Spoolman.' }
  await open()
  expect(field(1)).toBeEnabled()
  expect(screen.queryByLabelText('Grams used from spool 2')).toBeNull()
  expect(screen.getByText(blocked[2])).toBeVisible()
})

test('an unreadable amount is not shown as zero beside a correctable spool', async () => {
  recorded = [40, null]
  blocked = { 2: 'The recorded filament use could not be read.' }
  await open()
  expect(field(1)).toBeEnabled()
  expect(screen.getByText('Spool 2')).toBeVisible()
  expect(screen.getByText(blocked[2])).toBeVisible()
  expect(screen.queryByText('Spool 2 · 0 g recorded')).toBeNull()
})

test('each unavailable spool shows its own reason', async () => {
  blocked = { 1: 'This spool was archived, merged or deleted.', 2: 'Stock for this spool is kept in Spoolman.' }
  mount()
  for (const id of [1, 2]) {
    const line = await screen.findByText(`Spool ${id}`)
    expect(within(line.parentElement!).getByText(blocked[id])).toBeVisible()
  }
  expect(screen.queryByRole('button')).toBeNull()
})

test('failed preview reload keeps the refusal and draft through Retry', async () => {
  refusal = true
  await open()
  reloadFailed = true
  fireEvent.change(field(1), { target: { value: '10,25' } })
  fireEvent.change(reason(), { target: { value: 'Stopped early' } })
  fireEvent.click(button('Save correction'))
  await screen.findByText('Could not load the recorded filament use.')
  expect(button('Save correction')).toBeDisabled()
  for (const retry of [false, true]) {
    if (retry) {
      reloadFailed = false
      fireEvent.click(button('Retry'))
      await waitFor(() => expect(button('Save correction')).toBeEnabled())
    }
    expect(screen.getByText('Stock for this spool is kept in Spoolman.')).toBeVisible()
    expect(field(1)).toHaveValue('10,25')
    expect(reason()).toHaveValue('Stopped early')
  }
})

test('a refusal leaves the note in place and shows the reason', async () => {
  refusal = true
  await open()
  fireEvent.click(button('No material was used'))
  fireEvent.change(reason(), { target: { value: 'No extrusion' } })
  fireEvent.click(button('Save correction'))
  await screen.findByText('Stock for this spool is kept in Spoolman.')
  expect(reason()).toHaveValue('No extrusion')
  expect(changes).toEqual([])
})

test('does not request correction details without permission', () => {
  permission.allowed = false
  mount()
  expect(api).not.toHaveBeenCalled()
  expect(screen.queryByRole('button')).toBeNull()
})
