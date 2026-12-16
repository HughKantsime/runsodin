// Mobile web pass, slice 1: Jobs renders stacked cards under 640 px and the unchanged
// table at 640 px and above. Same harness as JobsBulk.certDops.cert.test.tsx.
import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import Jobs from './Jobs'
import wire from '../../test-fixtures/certDops-bulk-jobs-wire.json'

const h = vi.hoisted(() => ({ licensed: true, config: vi.fn().mockResolvedValue({}), list: vi.fn(), get: vi.fn(), dispatch: vi.fn(), reorder: vi.fn() }))
vi.mock('react-hot-toast', () => ({ default: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../../api', async () => {
  const real = await vi.importActual<typeof import('../../api/printers')>('../../api/printers')
  return {
    config: { get: h.config },
    jobs: { list: h.list, get: h.get, reorder: h.reorder, create: vi.fn(), update: vi.fn(), start: vi.fn(), complete: vi.fn(), cancel: vi.fn(), delete: vi.fn(), repeat: vi.fn(), dispatch: h.dispatch, recentTerminal: vi.fn().mockResolvedValue([]) },
    models: { list: vi.fn().mockResolvedValue([]) }, modelRevisions: { list: vi.fn().mockResolvedValue([]) },
    printers: { list: vi.fn().mockResolvedValue([]) },
    getApprovalSetting: vi.fn().mockResolvedValue({ require_approval: false }),
    presets: { list: vi.fn().mockResolvedValue([]), create: vi.fn(), schedule: vi.fn(), delete: vi.fn() },
    scheduler: { run: vi.fn() }, bulkOps: real.bulkOps,
    approveJob: vi.fn(), rejectJob: vi.fn(), resubmitJob: vi.fn(), updateJobFailure: vi.fn(), timeline: { get: vi.fn() }, jobActions: { move: vi.fn() }, printJobs: { get: vi.fn() },
  }
})
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: (key: string) => h.licensed && key === 'auto_planning' }) }))
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ id: 3, role: 'admin' }), clearSensitiveBrowserState: vi.fn() }))
vi.mock('../../contexts/OrgContext', () => ({ useOrg: () => ({ orgId: null }) }))

const PHONE = '(max-width: 639px)'
const clients: QueryClient[] = []
function viewport(phone: boolean) {
  vi.stubGlobal('matchMedia', (q: string) => ({ matches: phone && q === PHONE, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
}
function show(url = '/jobs') {
  const c = new QueryClient({ defaultOptions: { queries: { retry: false } } }); clients.push(c)
  c.setQueryData(['auth', 'me'], { id: 3, role: 'admin', group_id: null })
  return render(<QueryClientProvider client={c}><MemoryRouter initialEntries={[url]}><Jobs /></MemoryRouter></QueryClientProvider>)
}
beforeEach(() => { vi.clearAllMocks(); h.list.mockResolvedValue(wire.jobs) })
afterEach(() => { cleanup(); h.licensed = true; delete document.documentElement.dataset.themeFamily; clients.forEach(c => c.clear()); clients.length = 0; vi.unstubAllGlobals() })

describe('Jobs phone cards vs desktop table', () => {
  it('renders one card per job and no table under 640 px', async () => {
    viewport(true)
    const { container } = show()
    const cards = await screen.findAllByTestId('job-card')
    expect(cards).toHaveLength(wire.jobs.length)
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
    expect(container.querySelector('[aria-label="Jobs table"]')).toBeNull()
    expect(within(cards[0]).getByRole('checkbox', { name: 'Select job Owned ordinary batch' })).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Select all jobs' })).toBeInTheDocument()
  })

  it('card checkbox and select-all drive the same selection state', async () => {
    viewport(true)
    show()
    const cards = await screen.findAllByTestId('job-card')
    fireEvent.click(within(cards[0]).getByRole('checkbox'))
    expect(await screen.findByText('1 selected')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select all jobs' }))
    expect(await screen.findByText(`${wire.jobs.length} selected`)).toBeInTheDocument()
  })

  it('keeps the table, its label and its select-all at 640 px and above', async () => {
    viewport(false)
    const { container } = show()
    await screen.findAllByText('Owned ordinary batch')
    expect(screen.getByRole('table')).toBeInTheDocument()
    expect(container.querySelector('[aria-label="Jobs table"]')).not.toBeNull()
    expect(screen.queryAllByTestId('job-card')).toHaveLength(0)
    expect(screen.getByRole('checkbox', { name: 'Select all jobs' })).toBeInTheDocument()
  })

  it('falls back to the table when matchMedia is unavailable', async () => {
    show()
    await screen.findAllByText('Owned ordinary batch')
    expect(screen.getByRole('table')).toBeInTheDocument()
  })

  it('a linked job outside the list is the first card on a phone, highlighted, with the dispatch safeguards', async () => {
    viewport(true)
    h.get.mockResolvedValue({ ...wire.jobs[0], id: 999, item_name: 'Far away job', display_name: 'Far away job', status: 'scheduled', printer_id: 7, printer: { id: 7, name: 'Printer Alpha' } })
    h.dispatch.mockReturnValue(new Promise(() => {})) // stays in flight
    show('/jobs?job=999')
    const card = (await screen.findByText('Far away job')).closest('[data-testid="job-card"]') as HTMLElement
    expect(within(card).getByRole('button', { name: 'Start by hand' })).toBeVisible()
    expect(card).toHaveAttribute('data-job-id', '999')
    expect(card.className).toContain('ring-2')
    expect(within(card).getByText('Job 999')).toBeInTheDocument()
    expect(screen.getAllByTestId('job-card')[0]).toBe(card)
    fireEvent.click(within(card).getByRole('button', { name: 'Dispatch to printer' }))
    await screen.findByText(/will be uploaded to/)
    fireEvent.click(screen.getAllByRole('button').find(b => b.textContent === 'Dispatch' && b.getAttribute('aria-label') !== 'Dispatch to printer')!)
    expect(await within(card).findByRole('button', { name: 'Dispatching...' })).toBeDisabled()
  })

  it.each(['Edit job', 'Dispatch to printer'])('shows five physical rack slots in %s', async action => {
    const { printers } = await import('../../api')
    vi.mocked(printers.list).mockResolvedValueOnce([{ id: 7, api_type: 'bambu', model: 'H3C', name: 'Rack' } as Awaited<ReturnType<typeof printers.list>>[number]])
    const slots = [5, 4, 3, 2, 1]
    const detail = { ...wire.jobs[0], printer_id: 7, status: 'scheduled', ams_mapping: null, ams_preview: {
      required: slots.map((_, i) => ({ slot: i + 1, material: 'PLA', color: '#FFFFFF' })),
      available: slots.map(slot => ({ slot, material: 'PLA', color_hex: '12345' + slot })),
      suggested_mapping: [], rack_mapping: slots.map((slot, i) => ({ source_slot: i + 1, target_slot: slot })),
    } }
    h.list.mockResolvedValue([detail])
    h.get.mockResolvedValue(detail)
    viewport(true)
    show()
    fireEvent.click(await screen.findByRole('button', { name: action }))
    const preview = await screen.findByRole('region', { name: 'Rack slot preview' })
    const rows = within(preview).getAllByRole('listitem')
    expect(rows).toHaveLength(5)
    slots.forEach((slot, i) => expect(rows[i]).toHaveTextContent(`Filament ${i + 1} · PLA · #FFFFFFPosition ${slot} · PLA · #12345${slot}`))
    expect(h.dispatch).not.toHaveBeenCalled()
  })

  it('a queued job can be moved one place on a phone, where the table\'s drag does not exist', async () => {
    // Codex sign-off 11-12: cards had no way to reorder the queue.
    viewport(true)
    const queued = [1, 2, 3].map(n => ({ ...wire.jobs[0], id: 9500 + n, item_name: `Queued ${n}`, display_name: `Queued ${n}`, status: 'pending', priority: 3 }))
    h.list.mockResolvedValue([...queued, { ...wire.jobs[0], id: 9600, item_name: 'Printing now', display_name: 'Printing now', status: 'printing' }])
    h.reorder.mockResolvedValue({})
    show()
    await screen.findByText('Queued 2')
    expect(screen.queryByRole('button', { name: 'Move Printing now up in the queue' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Move Queued 2 up in the queue' }))
    await vi.waitFor(() => expect(h.reorder).toHaveBeenCalledWith([9502, 9501, 9503]))
    fireEvent.click(screen.getByRole('button', { name: 'Move Queued 3 down in the queue' }))   // already last: nothing sent
    expect(h.reorder).toHaveBeenCalledTimes(1)
  })

  it('the phone card offers the filament check on a scheduled job with a printer, like the table row', async () => {
    viewport(true)
    h.list.mockResolvedValue([
      { ...wire.jobs[0], id: 9701, item_name: 'Scheduled one', display_name: 'Scheduled one', status: 'scheduled', printer_id: 7, printer: { id: 7, name: 'Printer Alpha' } },
      { ...wire.jobs[0], id: 9702, item_name: 'Pending one', display_name: 'Pending one', status: 'pending', printer_id: null },
    ])
    show()
    const scheduled = (await screen.findByText('Scheduled one')).closest('[data-testid="job-card"]') as HTMLElement
    const pending = screen.getByText('Pending one').closest('[data-testid="job-card"]') as HTMLElement
    expect(within(scheduled).getByRole('button', { name: 'Filament check' })).toHaveAttribute('aria-expanded', 'false')
    expect(within(pending).queryByRole('button', { name: 'Filament check' })).not.toBeInTheDocument()
  })
})

it.each([
  { family: 'classic', enabled: true, licensed: true, checked: true },
  { family: 'foundry', enabled: true, licensed: true, checked: true },
  { family: 'classic', enabled: true, licensed: true, checked: false },
  { family: 'foundry', enabled: false, licensed: true, checked: false },
  { family: 'classic', enabled: true, licensed: false, checked: true },
])('shows the automatic planning state beside Run Scheduler $family $enabled $licensed $checked',
  async ({ family, enabled, licensed, checked }) => {
    document.documentElement.dataset.themeFamily = family
    viewport(true)
    h.licensed = licensed
    const last = checked ? '2026-12-16T10:20:00Z' : null
    h.config.mockResolvedValueOnce({ scheduler_auto_plan: enabled, scheduler_auto_plan_last_check: last })
    show()
    await screen.findAllByTestId('job-card')
    expect(screen.getByRole('button', { name: 'Run Scheduler' })).toBeEnabled()
    if (enabled && licensed) {
      expect(await screen.findByText('Planned automatically')).toBeVisible()
      if (last) expect(screen.getByText(/Last checked/).querySelector('time')).toHaveAttribute('datetime', last)
      else expect(screen.getByText('Waiting for the first check')).toBeVisible()
    } else expect(screen.queryByText('Planned automatically')).toBeNull()
  })
