import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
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
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><FilamentAccounting archive={archive} /></QueryClientProvider>)
}
async function open() {
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Correct filament used' }))
}

beforeEach(() => {
  changes = []
  refusal = false
  permission.allowed = true
  api.mockReset().mockImplementation(async (url: string, init: RequestInit) => {
    if (url === '/api/archives/8') return Response.json(archive)
    if (url === '/api/archives/8/filament-correction') {
      return Response.json({ archive_id: 8, spools: [23.95, 15].map((grams, index) => {
        const change = changes.find(s => s.spool_id === index + 1)
        return { spool_id: index + 1, grams_recorded: grams, grams_used: change?.grams_used ?? grams,
          can_correct: !changes.length, correction: change && { by: 'Kai', at: '2026-12-23T12:00:00Z',
            grams_recorded: grams, grams_corrected: change.grams_used, balance_changed: false } }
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
  expect(screen.getAllByText('The spool balance stayed the same.')).toHaveLength(2)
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
  await open()
  fireEvent.change(reason(), { target: { value: 'Stopped early' } })
  for (const value of ['-1', 'Infinity', '23.95', '24']) {
    fireEvent.change(field(1), { target: { value } })
    expect(button('Save correction')).toBeDisabled()
  }
  fireEvent.change(field(1), { target: { value: '12,5' } })
  fireEvent.click(button('Save correction'))
  await screen.findByText(/23.95 g to 12.5 g/)
  expect(changes).toEqual([{ spool_id: 1, grams_used: 12.5 }])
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
