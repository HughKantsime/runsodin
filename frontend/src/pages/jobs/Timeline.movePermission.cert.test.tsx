// Timeline drag-to-move follows the RBAC action timeline.move (Settings > Access > Permissions).
// Real Timeline page and real permissions module: /api/auth/me and /api/permissions return the producer
// wire captured by tests/test_contracts/test_cert_D_jobsC_wire.py. Only the HTTP boundary is replaced.
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import Timeline from './Timeline'
import { applyTheme, type ThemeFamily } from '../../hooks/themePreferences'
import { clearSensitiveBrowserState, refreshPermissions } from '../../permissions'
import wire from '../../test-fixtures/certD-jobsC-wire.json'

const api = vi.hoisted(() => ({ timeline: vi.fn(), get: vi.fn() }))
vi.mock('../../api', async () => ({
  timeline: { get: api.timeline }, printers: { list: vi.fn(async () => wire.printers) },
  jobActions: (await import('../../api/jobs')).jobActions, jobs: { get: api.get }, printJobs: { get: vi.fn(), list: vi.fn(async () => []) }, alerts: { list: vi.fn(async () => []) },
}))
vi.mock('react-hot-toast', () => ({ default: { success: vi.fn(), error: vi.fn() } }))

async function signIn(me: unknown, permissions: unknown) {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const body = String(input).endsWith('/timeline') ? { events: [] } : String(input) === '/api/auth/me' ? me : String(input).startsWith('/api/jobs?') ? [] : permissions
    return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }))
  expect(await refreshPermissions()).not.toBeNull()
}
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}><MemoryRouter><Timeline /></MemoryRouter></QueryClientProvider>)
}
async function scheduledBlock(view: ReturnType<typeof mount>) {
  await screen.findAllByText('CertC order scheduled')
  const row = view.container.querySelector('.timeline-grid[data-printer-id="10"]') as HTMLElement
  return within(row).getByText('CertC order scheduled').parentElement!.parentElement!
}
declare const process: { env: Record<string, string | undefined> }
beforeEach(async () => {
  await clearSensitiveBrowserState()
  process.env.TZ = 'UTC'
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(new Date('2026-10-12T12:00:00Z'))
  api.timeline.mockResolvedValue(wire.timeline)
  api.get.mockImplementation(async (id: number) => (wire as any)[`job_${id}`])
})
afterEach(() => { cleanup(); applyTheme('dark', 'classic'); vi.useRealTimers(); vi.clearAllMocks(); vi.unstubAllGlobals() })

it('operator (granted timeline.move by default) can drag a scheduled job', async () => {
  await signIn(wire.me_operator, wire.permissions)
  expect(await scheduledBlock(mount())).toHaveClass('cursor-grab')
})

it('viewer (not granted timeline.move) cannot drag; clicking the block opens its details instead', async () => {
  await signIn(wire.me_viewer, wire.permissions)
  const block = await scheduledBlock(mount())
  expect(block).not.toHaveClass('cursor-grab')
  fireEvent.click(block)
  await screen.findByText('Duration')
  expect(screen.queryByRole('button', { name: 'Move' })).toBeNull()
})

it('a saved permission that grants viewers timeline.move lets them drag', async () => {
  const permissions = { ...wire.permissions, action_access: { ...wire.permissions.action_access, 'timeline.move': ['admin', 'operator', 'viewer'] } }
  await signIn(wire.me_viewer, permissions)
  expect(await scheduledBlock(mount())).toHaveClass('cursor-grab')
})

it.each([undefined, false, true])('shows desktop, mobile and drawer marks with attended_hours_enabled=%s', async enabled => {
  await signIn(wire.me_viewer, wire.permissions)
  api.timeline.mockResolvedValue({
    ...wire.timeline, ...(enabled === undefined ? {} : { attended_hours_enabled: enabled }),
    slots: wire.timeline.slots.map(slot => ({ ...slot, deadline_state: 'late' })),
  })
  api.get.mockResolvedValue({ ...wire.job_203, finish_attended: true, deadline_state: 'late' })
  const view = mount()
  const bar = await scheduledBlock(view)
  expect(bar.getAttribute('data-deadline-state')).toBe('late')
  expect(Boolean(view.container.querySelector('.md\\:hidden [data-deadline-state]'))).toBe(true)
  expect(screen.queryAllByTestId('unattended-band').length > 0).toBe(Boolean(enabled))
  if (enabled) expect(Number(bar.style.zIndex)).toBeGreaterThan(Number(screen.getAllByTestId('unattended-band')[0].style.zIndex))
  fireEvent.click(bar)
  await screen.findByText('Duration')
  expect(Boolean(screen.queryByTestId('job-detail-deadline'))).toBe(true)
  expect(Boolean(screen.queryByTestId('job-detail-finish-line'))).toBe(Boolean(enabled))
})

const themes: ThemeFamily[] = ['classic', 'fjord', 'foundry']
it.each(themes.flatMap(theme => [375, 1440].map(width => ({ theme, width }))))(
  'opens the Move action by keyboard from the $theme planner at $width px', async ({ theme, width }) => {
    vi.stubGlobal('innerWidth', width)
    vi.setSystemTime(new Date('2026-10-12T01:00:00Z'))
    applyTheme('dark', theme)
    await signIn(wire.me_operator, wire.permissions)
    api.get.mockResolvedValue({ ...wire.job_203, move_printer_ids: [9] })
    const view = mount()
    await scheduledBlock(view)
    const planner = view.container.querySelector<HTMLElement>(theme === 'foundry' ? '.f-schedule' :
      width === 375 ? '.md\\:hidden' : '.timeline-grid[data-printer-id="10"]')
    const entry = await within(planner!).findByRole('button', { name: /CertC order scheduled/ })
    entry.focus()
    const user = userEvent.setup()
    await user.keyboard('{Enter}')
    const action = await screen.findByRole('button', { name: 'Move' })
    action.focus()
    await user.keyboard(' ')
    expect(Array.from((screen.getByLabelText('Printer') as HTMLSelectElement).options, p => p.value)).toEqual(['9'])
    expect(screen.getByLabelText('Start time')).toHaveValue('2026-10-12T02:00')
  })

it('submits the same PATCH as drag, shows a refusal, and refreshes after a successful retry', async () => {
  await signIn(wire.me_operator, wire.permissions)
  api.get.mockResolvedValue({ ...wire.job_203, move_printer_ids: [9, 10] })
  const calls: { url: string; method?: string; body: unknown }[] = []
  let refused = false
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (!url.endsWith('/move')) return Response.json({ events: [] })
    calls.push({ url, method: init?.method, body: JSON.parse(String(init?.body)) })
    return refused ? Response.json({ detail: 'Time slot conflicts with another job' }, { status: 400 }) : Response.json({ success: true })
  }))
  const view = mount()
  const bar = await scheduledBlock(view)
  const target = view.container.querySelector('.timeline-grid[data-printer-id="9"]') as HTMLElement
  vi.spyOn(target, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 100, 960, 50))
  fireEvent.mouseDown(bar, { clientX: 1, clientY: 1 })
  fireEvent.mouseMove(window, { clientX: 240, clientY: 120 })
  fireEvent.mouseUp(window, { clientX: 240, clientY: 120 })
  const request = { url: '/api/jobs/203/move', method: 'PATCH', body: { printer_id: 9, scheduled_start: '2026-10-12T03:00:00.000Z' } }
  await waitFor(() => expect(calls).toEqual([request]))
  fireEvent.click(bar)
  fireEvent.click(await screen.findByRole('button', { name: 'Move' }))
  fireEvent.change(screen.getByLabelText('Printer'), { target: { value: '9' } })
  fireEvent.change(screen.getByLabelText('Start time'), { target: { value: '2026-10-12T03:00' } })
  refused = true
  fireEvent.click(screen.getByRole('button', { name: 'Move job' }))
  expect(await screen.findByText('Time slot conflicts with another job')).toHaveAttribute('role', 'alert')
  refused = false
  api.timeline.mockResolvedValue({ ...wire.timeline, slots: wire.timeline.slots.map(slot => slot.job_id === 203
    ? { ...slot, printer_id: 9, printer_name: 'New printer', start: '2026-10-12T03:00:00Z', end: '2026-10-12T06:00:00Z' } : slot) })
  fireEvent.click(screen.getByRole('button', { name: 'Move job' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(await within(target).findByText('CertC order scheduled')).toBeVisible()
  expect(await screen.findByText('New printer')).toBeVisible()
  expect(calls).toEqual([request, request, request])
})
