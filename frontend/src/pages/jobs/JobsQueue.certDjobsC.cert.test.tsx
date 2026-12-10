// cert-D jobsC: the real Jobs page, real RBAC module and real child components rendered against
// HTTP responses captured by tests/test_contracts/test_cert_D_jobsC_wire.py. Only the HTTP client
// boundary ('../../api') is replaced, and it returns the captured producer bodies.
import React from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import Jobs from './Jobs'
import toast from 'react-hot-toast'
import { refreshPermissions } from '../../permissions'
import wire from '../../test-fixtures/certD-jobsC-wire.json'

const api = vi.hoisted(() => ({ list: vi.fn(), reorder: vi.fn(), config: vi.fn(), update: vi.fn(), repeat: vi.fn(), cancel: vi.fn(), fail: vi.fn(), failure: vi.fn(), recent: vi.fn() }))
vi.mock('../../api', () => ({
  config: { get: api.config },
  jobs: { list: api.list, recentTerminal: api.recent, reorder: api.reorder, update: api.update, repeat: api.repeat, cancel: api.cancel, fail: api.fail, create: vi.fn(), start: vi.fn(), complete: vi.fn(), delete: vi.fn(), dispatch: vi.fn(), get: vi.fn() },
  models: { list: vi.fn().mockResolvedValue([]) }, modelRevisions: { list: vi.fn().mockResolvedValue([]) },
  printers: { list: vi.fn(async () => wire.printers) },
  presets: { list: vi.fn().mockResolvedValue([]), create: vi.fn(), schedule: vi.fn(), delete: vi.fn() },
  getApprovalSetting: vi.fn().mockResolvedValue({ require_approval: false }), scheduler: { run: vi.fn() }, bulkOps: { jobs: vi.fn() },
  approveJob: vi.fn(), rejectJob: vi.fn(), resubmitJob: vi.fn(), updateJobFailure: api.failure,
}))
vi.mock('../../contexts/OrgContext', () => ({ useOrg: () => ({ orgId: null }) }))
vi.mock('react-hot-toast', () => ({ default: { success: vi.fn(), error: vi.fn() } }))

let current: any[] = []
const clients: QueryClient[] = []
async function signIn(me: any) {
  // Real permissions module, fed the captured /api/auth/me identity and /api/permissions body.
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => (url.endsWith('/auth/me') ? me : wire.permissions) })))
  await refreshPermissions()
}
async function mount(me: any = wire.me_operator) {
  await signIn(me)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['auth', 'me'], me); clients.push(client)
  const view = render(<QueryClientProvider client={client}><MemoryRouter><Jobs /></MemoryRouter></QueryClientProvider>)
  await screen.findByText('CertC adhoc pending A')
  return view
}
const row = (name: string) => screen.getAllByText(name, { exact: true }).map(e => e.closest('tr')).find(Boolean)!
const visibleQueue = () => Array.from(document.querySelectorAll('tbody tr')).map(r => r.querySelector('td:nth-child(3) .font-medium')?.textContent)
function field(label: string) { const l = within(screen.getByRole('dialog')).getByText(label, { selector: 'label', exact: true }); return l.parentElement!.querySelector('input,select,textarea') as HTMLElement }

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(new Date('2026-10-12T12:00:00Z'))
  api.config.mockResolvedValue({ scheduler_job_order: 'queue' })
  current = wire.jobs_before
  api.list.mockImplementation(async () => current)
  api.recent.mockResolvedValue(wire.recent_terminal)
  api.reorder.mockImplementation(async () => { current = wire.jobs_after_reorder; return wire.reorder_response })
  api.update.mockImplementation(async () => { current = wire.jobs_after; return wire.edit_response })
  api.repeat.mockResolvedValue(wire.repeat_response)
  api.failure.mockResolvedValue(wire.failure_response)
  api.cancel.mockRejectedValue(new Error(wire.cancel_printing_response.detail))
  api.fail.mockResolvedValue(wire.fail_printing_response)
})
afterEach(() => { cleanup(); clients.forEach(c => c.clear()); clients.length = 0; vi.useRealTimers(); vi.unstubAllGlobals(); vi.clearAllMocks() })

it('links an assigned printing job to its printer and keeps Cancel for queued work', async () => {
  current = [...current, { ...current.find(job => job.status === 'printing'), id: 990, item_name: 'Unassigned print', display_name: 'Unassigned print', printer_id: null, printer: null }]
  await mount()
  const printing = within(row('CertC printing'))
  expect(printing.queryByRole('button', { name: 'Cancel job' })).toBeNull()
  expect(printing.getByRole('link', { name: 'Stop print on P1S-09' })).toHaveAttribute('href', '/printers/9')
  const unassigned = within(row('Unassigned print'))
  expect(unassigned.queryByRole('link', { name: /Stop print/ })).toBeNull()
  expect(unassigned.queryByRole('button', { name: 'Cancel job' })).toBeNull()
  const queued = within(row('CertC adhoc pending A'))
  expect(queued.queryByRole('link', { name: /Stop print/ })).toBeNull()
  fireEvent.click(queued.getByRole('button', { name: 'Cancel job' }))
  expect(screen.getByRole('alertdialog')).toHaveTextContent('Cancel this job?')
  expect(screen.getByRole('alertdialog')).not.toHaveTextContent(/printing/i)
  expect(api.cancel).not.toHaveBeenCalled()
})

it('hides the Stop print link from viewers', async () => {
  await mount(wire.me_viewer)
  expect(within(row('CertC printing')).queryByRole('link', { name: /Stop print/ })).toBeNull()
})

// ---- F04-4.3-02 tabs ----
it('F04-4.3-02 queue tabs are All Jobs, Awaiting Approval, Order Jobs, Ad-hoc with wire counts and exact row filtering', async () => {
  await mount()
  const tabs = screen.getAllByRole('button').filter(b => /^(All Jobs|Awaiting Approval|Order Jobs|Ad-hoc)/.test(b.textContent || ''))
  expect(tabs.map(t => t.textContent)).toEqual(['All Jobs16', 'Awaiting Approval1', 'Order Jobs1', 'Ad-hoc15'])
  fireEvent.click(screen.getByRole('button', { name: /Order Jobs/ }))
  expect(visibleQueue()).toEqual(['CertC order scheduled'])
  fireEvent.click(screen.getByRole('button', { name: /Ad-hoc/ }))
  expect(visibleQueue()).not.toContain('CertC order scheduled')
  expect(visibleQueue()).toHaveLength(15)
  fireEvent.click(screen.getByRole('button', { name: /All Jobs/ }))
  expect(visibleQueue()).toHaveLength(16)
})

// ---- F04-4.3-03 at-risk ----
it('F04-4.3-03 overdue active jobs get the red tint; future-due and completed-overdue rows do not', async () => {
  await mount()
  for (const name of ['CertC adhoc pending A', 'CertC printing']) expect(row(name)).toHaveClass('bg-red-950/30', 'border-l-red-500')
  for (const name of ['CertC adhoc pending B', 'CertC completed overdue', 'CertC order scheduled']) expect(row(name)).not.toHaveClass('bg-red-950/30')
  expect(within(row('CertC adhoc pending A')).getByText('2d overdue')).toHaveClass('text-red-400')
})

// ---- F04-4.3-01 drag reorder ----
it('F04-4.3-01 operator drags B onto A and the exact captured reorder body is sent', async () => {
  await mount()
  const transfer = { effectAllowed: '', dropEffect: '', setData: vi.fn() }
  expect(row('CertC adhoc pending B')).toHaveAttribute('draggable', 'true')
  expect(row('CertC completed overdue')).not.toHaveAttribute('draggable')
  fireEvent.dragStart(row('CertC adhoc pending B'), { dataTransfer: transfer })
  fireEvent.dragOver(row('CertC adhoc pending A'), { dataTransfer: transfer })
  fireEvent.drop(row('CertC adhoc pending A'), { dataTransfer: transfer })
  await waitFor(() => expect(api.reorder).toHaveBeenCalledExactlyOnceWith(wire.reorder_request.job_ids))
  await waitFor(() => expect(api.list.mock.calls.length).toBeGreaterThan(1))
})
it('F04-4.3-01 viewer (captured RBAC) gets no drag handles and a synthetic drop sends nothing', async () => {
  await mount(wire.me_viewer)
  expect(row('CertC adhoc pending B')).not.toHaveAttribute('draggable')
  const transfer = { effectAllowed: '', dropEffect: '', setData: vi.fn() }
  fireEvent.dragStart(row('CertC adhoc pending B'), { dataTransfer: transfer }); fireEvent.drop(row('CertC adhoc pending A'), { dataTransfer: transfer })
  expect(api.reorder).not.toHaveBeenCalled()
})
// GET /jobs lists by queue_position (now serialized) and the Jobs page defaults to that queue order.
it('F04-4.3-01 after the drop the refetched queue shows B above A', async () => {
  await mount()
  const transfer = { effectAllowed: '', dropEffect: '', setData: vi.fn() }
  fireEvent.dragStart(row('CertC adhoc pending B'), { dataTransfer: transfer }); fireEvent.drop(row('CertC adhoc pending A'), { dataTransfer: transfer })
  await waitFor(() => expect(api.list.mock.calls.length).toBeGreaterThan(1))
  await waitFor(() => { const q = visibleQueue(); expect(q.indexOf('CertC adhoc pending B')).toBeLessThan(q.indexOf('CertC adhoc pending A')) }, { timeout: 500 })
})

// ---- F04-4.3-04 edit modal ----
it('F04-4.3-04 Edit job modal prefills from the wire row and submits the exact body the backend accepted; list shows the persisted edit', async () => {
  await mount()
  fireEvent.click(within(row('CertC adhoc pending B')).getByRole('button', { name: 'Edit job' }))
  expect(screen.getByRole('dialog')).toHaveTextContent('Edit Job')
  expect(field('Item Name *')).toHaveValue('CertC adhoc pending B'); expect(field('Due Date')).toHaveValue('2026-10-20')
  fireEvent.change(field('Item Name *'), { target: { value: 'CertC adhoc pending B edited' } })
  fireEvent.change(field('Priority'), { target: { value: '1' } })
  fireEvent.change(screen.getByLabelText('Quantity'), { target: { value: '2' } })
  fireEvent.change(field('Pinned Printer'), { target: { value: '9' } })
  fireEvent.change(field('Due Date'), { target: { value: '2026-10-21' } })
  fireEvent.change(field('Notes'), { target: { value: 'Synthetic edited notes' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  await waitFor(() => expect(api.update).toHaveBeenCalledExactlyOnceWith(202, wire.edit_request))
  await screen.findAllByText('CertC adhoc pending B edited')
  const r = row('CertC adhoc pending B edited')
  expect(within(r).getByText('P1')).toBeInTheDocument(); expect(within(r).getByTitle('Only scheduled on this printer')).toHaveTextContent('Pinned: P1S-09'); expect(within(r).getByText('Synthetic edited notes')).toBeInTheDocument()
})

// ---- F04-4.4 Print Again ----
it.each([true, false])('Print again reports whether the repeat is held for planned loading: %s', async held => {
  api.repeat.mockResolvedValue({ ...wire.repeat_response, held_for_planned_load: held })
  await mount()
  fireEvent.click(within(row('CertC completed overdue')).getByRole('button', { name: 'Print again' }))
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(held
    ? 'Job duplicated and held for planned filament loading. Review the job’s planned load before releasing.'
    : 'Job duplicated'))
  expect(api.repeat).toHaveBeenCalledExactlyOnceWith(205)
})

it('F04-4.4-01 Print again on a failed row is one click and calls repeat for that exact job', async () => {
  await mount()
  fireEvent.click(within(row('CertC failed clog')).getByRole('button', { name: 'Print again' }))
  await waitFor(() => expect(api.repeat).toHaveBeenCalledExactlyOnceWith(206))
})
it('F04-4.4-01 Print again is offered on a completed row and repeats that exact job', async () => {
  await mount()
  fireEvent.click(within(row('CertC completed overdue')).getByRole('button', { name: 'Print again' }))
  await waitFor(() => expect(api.repeat).toHaveBeenCalledExactlyOnceWith(205))
})

// ---- F04-4.5-01 failure logging ----
it('F04-4.5-01 failed-row failure dialog offers the backend reasons and submits reason + free-text notes', async () => {
  await mount()
  fireEvent.click(within(row('CertC failed clog')).getByRole('button', { name: 'Add failure reason' }))
  const dialog = screen.getByRole('dialog'); expect(dialog).toHaveTextContent('Print Failure')
  const select = within(dialog).getByLabelText(/Failure Reason/) as HTMLSelectElement
  expect(Array.from(select.options).slice(1).map(o => [o.value, o.textContent])).toEqual(wire.failure_reasons.map((r: any) => [r.value, r.label]))
  expect(within(dialog).getByRole('button', { name: 'Mark as Failed' })).toBeDisabled()
  fireEvent.change(select, { target: { value: wire.failure_request.fail_reason } })
  fireEvent.change(within(dialog).getByLabelText(/Notes/), { target: { value: wire.failure_request.fail_notes } })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Mark as Failed' }))
  await waitFor(() => expect(api.failure).toHaveBeenCalledExactlyOnceWith(206, 'clog', 'Synthetic nozzle clog at layer 12'))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
})
// JobResponse serializes fail_reason/fail_notes, so the refetched row shows the saved reason.
it('F04-4.5-01 saved failure reason and notes are shown on the queue row after refetch', async () => {
  current = wire.jobs_after
  await mount()
  expect(within(row('CertC failed clog')).getByText(/clog: Synthetic nozzle clog at layer 12/)).toBeInTheDocument()
})
// Mark job failed calls POST /jobs/{id}/fail (captured producer response) and then opens the reason dialog;
// it never goes through /cancel, which the real route refuses for printing jobs.
it('F04-4.5-01 Mark job failed on a printing row fails the job and opens the failure-reason dialog', async () => {
  await mount()
  fireEvent.click(within(row('CertC printing')).getByRole('button', { name: 'Mark job failed' }))
  await waitFor(() => expect(api.fail.mock.calls.map(c => c[0])).toEqual([204]))
  expect(api.cancel).not.toHaveBeenCalled()
  expect(wire.fail_printing_response.status).toBe('failed')
  const dialog = await screen.findByRole('dialog', {}, { timeout: 500 })
  expect(dialog).toHaveTextContent('Print Failure')
  fireEvent.change(within(dialog).getByLabelText(/Failure Reason/), { target: { value: 'clog' } })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Mark as Failed' }))
  await waitFor(() => expect(api.failure).toHaveBeenCalledWith(204, 'clog', ''))
})

// ---- F04-4.7 time tracking ----
it('F04-4.7-01/02 completed row shows the estimate and the actual duration from the wire timestamps', async () => {
  await mount()
  const r = row('CertC completed overdue')
  expect(within(r).getByText('2h')).toBeInTheDocument()
  expect(within(r).getByTitle('Actual duration')).toHaveTextContent('2h 30m actual')
  expect(within(row('CertC adhoc pending A')).queryByTitle('Actual duration')).not.toBeInTheDocument()
})

// ---- F04-4.9-01 recently completed ----
it('F04-4.9-01 Recently Completed grid shows the newest 8 terminal outcomes with thumbnails, durations and outcome icons', async () => {
  await mount()
  const section = screen.getByRole('region', { name: 'Recent completed and failed jobs' })
  const cards = within(section).getAllByRole('article')
  expect(cards).toHaveLength(8)
  expect(cards.map(c => c.querySelector('span[title]')?.textContent)).toEqual(wire.recent_terminal.map((j: any) => j.item_name))
  expect(within(cards[0]).getByRole('img', { name: 'Thumbnail for CertC failed clog' }).getAttribute('src')).toBe(wire.recent_terminal[0].thumbnail_data)
  expect(within(cards[1]).getByRole('img', { name: 'Thumbnail for CertC completed overdue' })).toBeInTheDocument()
  expect(within(cards[2]).getByLabelText('Thumbnail unavailable')).toBeInTheDocument()
  expect(within(cards[0]).getByLabelText('Failed')).toBeInTheDocument(); expect(within(cards[1]).getByLabelText('Completed')).toBeInTheDocument()
  expect(cards[1]).toHaveTextContent('P1S-09 · 2.5h'); expect(cards[0]).toHaveTextContent('P1S-10 · 45m'); expect(cards[2]).toHaveTextContent('P1S-09 · 8h')
  expect(cards[1].querySelector('time')).toHaveAttribute('dateTime', '2026-10-11T12:30:00Z')
  expect(within(section).queryByText('CertC history 0')).not.toBeInTheDocument() // 9th..11th oldest excluded
})

// ---- F04-4.2-02 pinned printer shown, and a blocked pin is visible (not silent) ----
it('F04-4.2-02 a job pinned to an inactive printer shows the pin and why it stays queued', async () => {
  current = [...wire.jobs_before, wire.pinned_blocked_job]
  await mount()
  const r = row('CertC pinned blocked')
  const printer = wire.printers.find((p: any) => p.id === wire.pinned_blocked_job.pinned_printer_id)
  expect(within(r).getByTitle('Only scheduled on this printer')).toHaveTextContent(`Pinned: ${printer.name}`)
  expect(within(r).getByRole('status')).toHaveTextContent('Pinned printer is inactive — job stays queued')
  expect(within(row('CertC adhoc pending A')).queryByTitle('Only scheduled on this printer')).not.toBeInTheDocument()
})

// ---- edit modal clears a pin: null = any printer ----
it('F04-4.2-02 edit modal clears the pin by sending pinned_printer_id null', async () => {
  current = wire.jobs_after
  await mount()
  fireEvent.click(within(row('CertC adhoc pending B edited')).getByRole('button', { name: 'Edit job' }))
  expect(field('Pinned Printer')).toHaveValue('9')
  fireEvent.change(field('Pinned Printer'), { target: { value: '' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  await waitFor(() => expect(api.update.mock.calls[0][1]).toMatchObject({ pinned_printer_id: null }))
  expect(api.update.mock.calls[0][1]).not.toHaveProperty('printer_id')
})

// ---- drag only in queue order ----
it('F04-4.3-01 rows are draggable only while the list is in queue order', async () => {
  await mount()
  expect(row('CertC adhoc pending B')).toHaveAttribute('draggable', 'true')
  fireEvent.click(screen.getByText('Pri', { selector: 'div' }).closest('th')!)
  expect(row('CertC adhoc pending B')).not.toHaveAttribute('draggable')
  fireEvent.click(screen.getByRole('button', { name: 'Sort by queue order' }))
  expect(row('CertC adhoc pending B')).toHaveAttribute('draggable', 'true')
})

// ---- round 4: a notes-only save never sends a pin (it would wipe model/protocol targets) ----
it('F04-4.2-02 notes-only edit sends no pinned_printer_id', async () => {
  await mount()
  fireEvent.click(within(row('CertC adhoc pending A')).getByRole('button', { name: 'Edit job' }))
  fireEvent.change(field('Notes'), { target: { value: 'only the notes changed' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  await waitFor(() => expect(api.update).toHaveBeenCalled())
  expect(api.update.mock.calls[0][1]).not.toHaveProperty('pinned_printer_id')
  expect(api.update.mock.calls[0][1]).not.toHaveProperty('printer_id')
})

it('F04-4.2-02 a deleted pin is shown in the edit modal and kept on save', async () => {
  current = [...wire.jobs_before, { ...wire.pinned_blocked_job, id: 9990, item_name: 'CertC deleted pin', display_name: 'CertC deleted pin', pinned_printer_id: null, pinned_printer_issue: 'pinned_printer_deleted', target_filter: 'deleted:10' }]
  await mount()
  expect(within(row('CertC deleted pin')).getByRole('status')).toHaveTextContent('Pinned printer was deleted — choose another printer')
  fireEvent.click(within(row('CertC deleted pin')).getByRole('button', { name: 'Edit job' }))
  const select = field('Pinned Printer') as HTMLSelectElement
  expect(select.selectedOptions[0].textContent).toBe('Deleted printer — choose another')
  fireEvent.change(field('Notes'), { target: { value: 'keep the pin' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  await waitFor(() => expect(api.update).toHaveBeenCalled())
  expect(api.update.mock.calls[0][1]).not.toHaveProperty('pinned_printer_id')
})

it('accepts the tray-identity printer wire without inventing material or blocking job edits', async () => {
  // The jobsC producer has no observed tray identity; the new fields are
  // explicitly unknown. Queue consumers must still accept these printers.
  for (const printer of wire.printers) {
    for (const slot of printer.filament_slots) {
      expect(slot).toMatchObject({ observed_state: null, preset: null, brand: null,
        spool_change_pending: false, remaining: null, remaining_weight: null, rack_filament: null })
    }
  }
  await mount()
  fireEvent.click(within(row('CertC adhoc pending B')).getByRole('button', { name: 'Edit job' }))
  expect(screen.getByRole('dialog')).toHaveTextContent('Edit Job')
  expect(field('Item Name *')).toHaveValue('CertC adhoc pending B')
})

it.each(['queue', 'shortest_first'])('explains the effect of dragging in %s mode', async mode => {
  api.config.mockResolvedValue({ scheduler_job_order: mode })
  await mount()
  await waitFor(() => expect(api.config).toHaveBeenCalled())
  const note = 'Job order is Shortest job first: dragging only orders jobs of equal length'
  if (mode === 'shortest_first') expect(await screen.findByText(note)).toBeVisible()
  else expect(screen.queryByText(note)).toBeNull()
})
