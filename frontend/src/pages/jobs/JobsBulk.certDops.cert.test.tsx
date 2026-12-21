// cert-D ops: F04-4.3-05 / F19-19.2-01 bulk job toolbar against the captured
// producer wire (tests/test_contracts/test_cert_D_ops_bulk_audit.py). The real
// bulkOps client and fetchAPI run; only the network transport is stubbed.
import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import Jobs from './Jobs'
import { I18nProvider } from '../../contexts/I18nContext'
import { loadLocale } from '../../i18n/translate'
import wire from '../../test-fixtures/certDops-bulk-jobs-wire.json'

import { bulkNames, testBulkUpdatePage } from '../../test/bulkUpdateCases'

const h = vi.hoisted(() => ({ list: vi.fn(), partial: vi.fn(), success: vi.fn(), error: vi.fn() }))
vi.mock('react-hot-toast', () => ({ default: Object.assign(h.partial, { success: h.success, error: h.error }) }))
vi.mock('../../api', async () => {
  const real = await vi.importActual<typeof import('../../api/printers')>('../../api/printers')
  return {
    jobs: { list: h.list, reorder: vi.fn(), create: vi.fn(), update: vi.fn(), start: vi.fn(), complete: vi.fn(), cancel: vi.fn(), delete: vi.fn(), repeat: vi.fn(), dispatch: vi.fn(), recentTerminal: vi.fn().mockResolvedValue([]) },
    models: { list: vi.fn().mockResolvedValue([]) }, modelRevisions: { list: vi.fn().mockResolvedValue([]) },
    printers: { list: vi.fn().mockResolvedValue([]) },
    getApprovalSetting: vi.fn().mockResolvedValue({ require_approval: false }),
    presets: { list: vi.fn().mockResolvedValue([]), create: vi.fn(), schedule: vi.fn(), delete: vi.fn() },
    scheduler: { run: vi.fn() }, bulkOps: real.bulkOps,
    approveJob: vi.fn(), rejectJob: vi.fn(), resubmitJob: vi.fn(), updateJobFailure: vi.fn(), timeline: { get: vi.fn() }, jobActions: { move: vi.fn() }, printJobs: { get: vi.fn() },
  }
})
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ id: 3, role: 'admin' }), clearSensitiveBrowserState: vi.fn() }))
vi.mock('../../contexts/OrgContext', () => ({ useOrg: () => ({ orgId: null }) }))

type Action = 'cancel' | 'set_priority' | 'reschedule' | 'delete'
const transport = vi.fn()
const clients: QueryClient[] = []
function show() {
  const c = new QueryClient({ defaultOptions: { queries: { retry: false } } }); clients.push(c)
  c.setQueryData(['auth', 'me'], { id: 3, role: 'admin', group_id: null })
  return render(<QueryClientProvider client={c}><MemoryRouter><I18nProvider localOnly><Jobs /></I18nProvider></MemoryRouter></QueryClientProvider>)
}
function bulkCalls() { return transport.mock.calls.filter(([url]) => String(url).endsWith('/jobs/bulk-update')) }
async function selectBoth() {
  await screen.findAllByText('Owned ordinary batch')
  const boxes = screen.getAllByRole('checkbox', { name: 'Select job Owned ordinary batch' })
  expect(boxes).toHaveLength(2)
  boxes.forEach(b => fireEvent.click(b))
  expect(await screen.findByText('2 selected')).toBeInTheDocument()
}
beforeEach(() => {
  vi.clearAllMocks()
  h.list.mockResolvedValue(wire.jobs)
  vi.stubGlobal('fetch', transport)
})
afterEach(() => { cleanup(); clients.forEach(c => c.clear()); clients.length = 0; vi.unstubAllGlobals() })

describe('F04-4.3-05 / F19-19.2-01 multi-select bulk job toolbar', () => {
  it('per-row checkboxes and select-all drive the selected count and toolbar', async () => {
    show(); await screen.findAllByText('Owned ordinary batch')
    expect(screen.queryByText(/selected$/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select all jobs' }))
    expect(await screen.findByText('2 selected')).toBeInTheDocument()
    for (const name of ['Cancel', 'Priority 1', 'Reschedule', 'Delete']) expect(screen.getByRole('button', { name })).toBeEnabled()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select all jobs' }))
    await waitFor(() => expect(screen.queryByText('2 selected')).not.toBeInTheDocument())
  })

  it('shows the server message when linked records block deletion', async () => {
    const message = 'This job has linked records and cannot be deleted.'
    transport.mockResolvedValueOnce(new Response(JSON.stringify({ code: 'job_has_linked_records', message }), { status: 409 }))
    show(); await selectBoth()
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    const dialog = await screen.findByRole('alertdialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete All' }))
    await waitFor(() => expect(h.error).toHaveBeenCalledWith(`Bulk delete failed: ${message}`))
    expect(h.success).not.toHaveBeenCalled()
  })

  it.each([
    ['cancel', 'Cancel', '2 jobs cancelled.'],
    ['set_priority', 'Priority 1', '2 jobs updated to priority 1.'],
    ['reschedule', 'Reschedule', '2 jobs returned to the queue.'],
    ['delete', 'Delete', '2 jobs deleted.'],
  ] as [Action, string, string][])('%s sends the exact producer-accepted payload and reports the real response', async (action, label, toastText) => {
    transport.mockImplementation(async () => new Response(JSON.stringify(wire[action].response), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    show(); await selectBoth()
    fireEvent.click(screen.getByRole('button', { name: label }))
    if (action === 'delete') {
      const dialog = await screen.findByRole('alertdialog')
      expect(dialog).toHaveTextContent('Permanently delete 2 selected job(s)?')
      expect(bulkCalls()).toHaveLength(0)
      fireEvent.click(within(dialog).getByRole('button', { name: 'Delete All' }))
    }
    await waitFor(() => expect(bulkCalls()).toHaveLength(1))
    const [url, init] = bulkCalls()[0]
    expect(url).toBe('/api/jobs/bulk-update')
    expect(init.method).toBe('POST')
    expect(JSON.parse(init.body)).toEqual(wire[action].request)
    await waitFor(() => expect(h.success).toHaveBeenCalledWith(toastText))
    await waitFor(() => expect(screen.queryByText('2 selected')).not.toBeInTheDocument())
  })
})

describe('German bulk results', () => {
  beforeEach(async () => {
    await loadLocale('de')
    localStorage.setItem('odin-locale', 'de')
  })
  afterEach(() => localStorage.removeItem('odin-locale'))

  async function reschedule(count: number) {
    h.list.mockResolvedValue(Array.from({ length: count }, (_, i) => ({ ...wire.jobs[0], id: i + 1 })))
    show()
    await screen.findAllByText('Owned ordinary batch')
    fireEvent.click(screen.getByRole('checkbox', { name: 'Alle Jobs auswählen' }))
    fireEvent.click(screen.getByRole('button', { name: 'Neu planen' }))
  }

  it.each([[1, 'Job'], [2, 'Jobs']] as const)('reports %i updated jobs', async (affected, noun) => {
    transport.mockResolvedValueOnce(new Response(JSON.stringify({ status: 'ok', affected, skipped: 3 - affected })))
    await reschedule(3)
    await waitFor(() => expect(h.partial).toHaveBeenCalledWith(
      `${affected} ${noun} aktualisiert. Unverändert: ${3 - affected}.\n${3 - affected}: Kein Grund angegeben.`, expect.anything(),
    ))
  })

  it('translates the network error for the first batch', async () => {
    transport.mockRejectedValueOnce(new TypeError())
    await reschedule(2)
    await waitFor(() => expect(h.error).toHaveBeenCalledWith('Neuplanung mehrerer Jobs fehlgeschlagen: Netzwerkfehler. Verbindung prüfen und erneut versuchen.'))
  })

  it('translates the result and network error when the next batch fails', async () => {
    transport.mockResolvedValueOnce(new Response(JSON.stringify({ status: 'ok', affected: 100, skipped: 0 })))
      .mockRejectedValueOnce(new TypeError())
    await reschedule(101)
    await waitFor(() => expect(h.error).toHaveBeenCalledWith(
      '100 Jobs aktualisiert. Unverändert: 0.\nDie nächste Gruppe konnte nicht aktualisiert werden. Netzwerkfehler. Verbindung prüfen und erneut versuchen.', expect.anything(),
    ))
  })
})

testBulkUpdatePage({
  item: 'job', action: 'Reschedule', notices: h,
  checkbox: name => screen.getByRole('checkbox', { name: `Select job ${name}` }),
  mount: async (affected, skips) => {
    h.list.mockResolvedValue(bulkNames.map((display_name, i) => ({ ...wire.jobs[0], id: 41 + i, display_name })))
    transport.mockImplementation(async () => new Response(JSON.stringify({
      status: 'ok', affected, skipped: skips.length, skipped_items: skips.map(({ id, detail }) => ({ job_id: id, detail })),
    })))
    show()
    await screen.findByRole('checkbox', { name: 'Select job Birch' })
  },
})
