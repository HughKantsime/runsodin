// Timeline drag-to-move follows the RBAC action timeline.move (Settings > Access > Permissions).
// Real Timeline page and real permissions module: /api/auth/me and /api/permissions return the producer
// wire captured by tests/test_contracts/test_cert_D_jobsC_wire.py. Only the HTTP boundary is replaced.
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import toast from 'react-hot-toast'
import BlockDetail from '../../components/jobs/TimelineJobDetail'
import userEvent from '@testing-library/user-event'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import Timeline from './Timeline'
import { Schedule } from '../../components/foundry/ScheduleLane'
import { TimelineMove } from '../../components/jobs/TimelineMove'
import type { Printer } from '../../types'
import { applyTheme, type ThemeFamily } from '../../hooks/themePreferences'
import { clearSensitiveBrowserState, refreshPermissions } from '../../permissions'
import wire from '../../test-fixtures/certD-jobsC-wire.json'

const api = vi.hoisted(() => ({ timeline: vi.fn(), get: vi.fn(), config: vi.fn() }))
vi.mock('../../api', async () => ({
  config: { get: api.config }, timeline: { get: api.timeline }, printers: { list: vi.fn(async () => wire.printers) },
  jobActions: (await import('../../api/jobs')).jobActions, jobs: { get: api.get }, printJobs: { get: vi.fn(), list: vi.fn(async () => []) }, alerts: { list: vi.fn(async () => []) },
}))
vi.mock('react-hot-toast', () => ({ default: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }) }))

async function signIn(me: unknown, permissions: unknown) {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const body = String(input).endsWith('/timeline') ? { events: [] } : String(input) === '/api/auth/me' ? me : String(input).startsWith('/api/jobs?') ? [] : permissions
    return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }))
  expect(await refreshPermissions()).not.toBeNull()
}
function mount(page = <Timeline />) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}><MemoryRouter>{page}</MemoryRouter></QueryClientProvider>)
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
  api.config.mockResolvedValue({ farm_timezone_effective: { zone: 'UTC' } })
  api.timeline.mockResolvedValue(wire.timeline)
  api.get.mockImplementation(async (id: number) => (wire as any)[`job_${id}`])
})
afterEach(() => { cleanup(); applyTheme('dark', 'classic'); vi.useRealTimers(); vi.clearAllMocks(); vi.unstubAllGlobals() })

it('operator (granted timeline.move by default) can drag a scheduled job', async () => {
  await signIn(wire.me_operator, wire.permissions)
  const block = await scheduledBlock(mount())
  expect(block).toHaveClass('cursor-grab')
  expect(block.tagName).toBe('BUTTON')
  expect(block.querySelector('div, p, button')).toBeNull()
})

it.each(['desktop', 'mobile'])('keeps a running retry distinct from its earlier attempt on %s and opens the queue job without Move', async surface => {
  await signIn(wire.me_operator, wire.permissions)
  const running = { ...wire.timeline.slots.find(s => s.job_id === 204)!, mqtt_job_id: 304,
    start: '2026-10-12T06:15:00', end: '2026-10-12T09:45:00' }
  // Print IDs and queue IDs come from separate tables and can coincide.
  const earlier = { ...running, job_id: null, mqtt_job_id: 204, display_name: 'Earlier attempt', status: 'failed',
    start: '2026-10-12T05:00:00', end: '2026-10-12T06:00:00' }
  api.timeline.mockResolvedValue({ ...wire.timeline, slots: [running, earlier] })
  const errors = vi.spyOn(console, 'error')
  try {
    const view = mount()
    await screen.findAllByText('CertC printing')
    const region = view.container.querySelector<HTMLElement>(surface === 'desktop' ? '.timeline-grid[data-printer-id="9"]' : '.md\\:hidden')!
    const block = within(region).getByRole('button', { name: /CertC printing/ })
    expect(within(region).getByRole('button', { name: /Earlier attempt/ })).toBeInTheDocument()
    expect(errors.mock.calls.some(([message]) => String(message).includes('same key'))).toBe(false)
    expect(block).not.toHaveClass('cursor-grab')
    if (surface === 'desktop') expect(block).toHaveStyle({ left: '500px', width: '278px' })
    else expect(block).toHaveTextContent('06:15')
    fireEvent.click(block, { detail: 1 })
    await screen.findByText('Priority')
    expect(api.get).toHaveBeenCalledWith(204)
    expect(screen.queryByRole('button', { name: 'Move' })).toBeNull()
  } finally {
    errors.mockRestore()
  }
})

it('clips unavailable time to its printer and shades overlapping unattended time only once', async () => {
  await signIn(wire.me_viewer, wire.permissions)
  api.timeline.mockResolvedValue({ ...wire.timeline, attended_hours_enabled: true, attended_windows: [],
    unavailable: [
      { printer_id: 10, starts_at: '2026-10-11T23:00:00Z', ends_at: '2026-10-12T02:00:00Z' },
      { printer_id: 10, starts_at: '2026-10-18T23:00:00Z', ends_at: '2026-10-20T01:00:00Z' },
      { printer_id: 9, starts_at: '2026-10-10T01:00:00Z', ends_at: '2026-10-11T01:00:00Z' },
    ] })
  const view = mount()
  await scheduledBlock(view)
  const row = within(view.container.querySelector<HTMLElement>('.timeline-grid[data-printer-id="10"]')!)
  const [first, last] = row.getAllByTestId('unavailable-band')
  expect(first).toHaveStyle({ left: '0px', width: '160px' })
  expect(last).toHaveStyle({ left: '13360px', width: '80px' })
  expect(row.getByTestId('unattended-band')).toHaveStyle({ left: '160px', width: '13200px' })
  expect(screen.getAllByTestId('unavailable-band')).toHaveLength(2)
  expect(screen.getByText('Outside available hours')).toBeInTheDocument()
})

it('shows a move warning alongside success without using the server wording', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ success: true, availability_notice: 'Server text' })))
  mount(<TimelineMove jobId={203} printerId={10} start="2026-10-12T12:00:00Z"
    printers={wire.printers as Printer[]} onMoved={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: 'Move' }))
  const submit = screen.getByRole('button', { name: 'Move job' })
  await waitFor(() => expect(submit).toBeEnabled())
  fireEvent.click(submit)
  await waitFor(() => expect(toast).toHaveBeenCalledWith("Outside this printer's available hours.", { icon: '⚠️' }))
  expect(toast.success).toHaveBeenCalledTimes(1)
})

it('stacks the Reserve text above the current-time line and keeps bookings below it', async () => {
  await signIn(wire.me_operator, wire.permissions)
  api.timeline.mockResolvedValue({ ...wire.timeline, reservations_enabled: true, reservations_mode: 'all', farm_timezone: 'UTC',
    reservations: [{ id: 1, printer_id: 10, holder: 'Workshop',
      starts_at: '2026-10-12T12:00:00Z', ends_at: '2026-10-12T13:00:00Z' }] })
  const view = mount()
  await scheduledBlock(view)
  const grid = within(view.container.querySelector<HTMLElement>('[data-printer-id="10"]')!)
  const button = grid.getByRole('button', { name: /^Reserve / })
  expect(button.firstElementChild).toHaveClass('z-30', 'bg-[var(--brand-card-bg)]')
  expect(button.parentElement).not.toHaveClass('z-10')
  expect(screen.getByTestId('timeline-now-line')).toHaveClass('z-20', 'pointer-events-none')
  expect(grid.getByRole('button', { name: /Workshop/ })).toHaveClass('z-10')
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

it.each([
  { width: 768, fine: true, drag: true },
  { width: 767, fine: true, drag: false },
  { width: 1440, fine: false, drag: false },
])('matches Foundry bar help and planner instructions at $width px with fine pointer=$fine', async ({ width, fine, drag }) => {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query === '(min-width: 768px) and (any-pointer: fine)' && width >= 768 && fine,
  }))
  vi.setSystemTime(new Date('2026-10-12T01:00:00Z'))
  applyTheme('dark', 'foundry')
  await signIn(wire.me_operator, wire.permissions)
  const { container } = mount()
  const bar = await within(container.querySelector<HTMLElement>('.f-schedule')!).findByRole('button', { name: /CertC order scheduled/ })
  const summary = container.querySelector('.f-planning summary')
  expect(summary).toHaveTextContent('Open the job planner')
  if (drag) {
    expect(bar).toHaveAttribute('data-movable')
    expect(bar).toHaveAccessibleDescription(/Drag.*Escape/)
    expect(summary).toHaveTextContent('Drag jobs in the chart')
    expect(summary).not.toHaveTextContent('choose Move')
  } else {
    expect(bar).not.toHaveAttribute('data-movable')
    expect(bar).not.toHaveAttribute('aria-describedby')
    expect(summary).not.toHaveTextContent('Drag jobs in the chart')
    expect(summary).toHaveTextContent('Open the job details and choose Move')
  }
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
    await waitFor(() => expect(screen.getByLabelText('Start time')).toHaveValue('2026-10-12T02:00'))
    for (const control of [action, screen.getByLabelText('Printer'), screen.getByLabelText('Start time'), screen.getByRole('button', { name: 'Move job' })]) {
      if (width === 375) expect.soft(control).toHaveClass('max-sm:min-h-[44px]', 'max-sm:min-w-[44px]')
      else {
        // Any positive min-size utility outside the phone variant also sizes larger screens.
        const largerMinimums = [...control.classList].filter(name =>
          !name.startsWith('max-sm:') && /(?:^|:)min-[hw]-(?!0$)/.test(name))
        expect.soft(largerMinimums).toEqual([])
      }
    }
  })

it('moves a phone job by keyboard from the drawer close button and restores focus to the job', async () => {
  vi.stubGlobal('innerWidth', 375)
  await signIn(wire.me_operator, wire.permissions)
  api.get.mockResolvedValue({ ...wire.job_203, move_printer_ids: [10] })
  // jsdom allows focus inside inert panels. Record such attempts while exercising real Tab navigation.
  const inertTargets: Element[] = []
  const view = mount(<div onFocus={event => {
    if (event.target.closest('[inert]')) inertTargets.push(event.target)
  }}><Timeline /></div>)
  const list = view.container.querySelector<HTMLElement>('.md\\:hidden')!
  const job = await within(list).findByRole('button', { name: /CertC order scheduled/ })
  const user = userEvent.setup()
  job.focus()
  await user.keyboard('{Enter}')
  const dialog = within(await screen.findByRole('dialog'))
  expect(dialog.getByRole('button', { name: 'Close' })).toHaveFocus()
  expect(inertTargets).toHaveLength(0)
  const move = await dialog.findByRole('button', { name: 'Move' })
  await user.tab()
  expect(move).toHaveFocus()
  await user.keyboard('{Enter}')
  await user.tab()
  expect(dialog.getByLabelText('Printer')).toHaveFocus()
  const start = dialog.getByLabelText('Start time')
  await waitFor(() => expect(start).toBeEnabled())
  await user.tab()
  expect(start).toHaveFocus()
  await user.tab()
  expect(dialog.getByRole('button', { name: 'Move job' })).toHaveFocus()
  await user.keyboard('{Enter}')
  await waitFor(() => expect(job).toHaveFocus())
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(fetch).toHaveBeenCalledWith('/api/jobs/203/move', expect.objectContaining({ method: 'PATCH' }))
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
  await waitFor(() => expect(screen.getByLabelText('Start time')).toBeEnabled())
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

it('opens a movable desktop block on a plain mouse click', async () => {
  await signIn(wire.me_operator, wire.permissions)
  await userEvent.click(await scheduledBlock(mount()))
  expect(await screen.findByRole('button', { name: 'Move' })).toBeVisible()
  expect(fetch).not.toHaveBeenCalledWith(expect.stringMatching(/\/move$/), expect.anything())
})

it('uses a native phone card button with valid contents and pointer feedback', async () => {
  await signIn(wire.me_operator, wire.permissions)
  const view = mount()
  const list = view.container.querySelector<HTMLElement>('.md\\:hidden')!
  const entry = await within(list).findByRole('button', { name: /CertC order scheduled/ })
  expect(entry.tagName).toBe('BUTTON')
  expect(entry.querySelector('div, p, button')).toBeNull()
  expect(entry).toHaveClass('min-h-11', 'hover:brightness-110', 'active:border-[var(--brand-text-muted)]')
})

it('offers named printers in the Foundry Floor drawer without range controls', async () => {
  applyTheme('dark', 'foundry')
  await signIn(wire.me_operator, wire.permissions)
  api.get.mockResolvedValue({ ...wire.job_203, move_printer_ids: [9, 10] })
  const printers = wire.printers.map(p => ({ ...p, nickname: p.id === 9 ? 'Workshop' : null })) as Printer[]
  mount(<Schedule printers={printers} now={Date.parse('2026-10-12T01:00:00Z')} />)
  fireEvent.click(await screen.findByRole('button', { name: /CertC order scheduled/ }))
  fireEvent.click(await screen.findByRole('button', { name: 'Move' }))
  const options = within(screen.getByLabelText('Printer')).getAllByRole('option')
  expect(options.map(o => o.textContent)).toEqual(['Workshop', printers[1].name])
})

it.each([
  { edit: null, instant: '2026-11-01T06:30:45.123Z' },
  { edit: '2026-11-01T01:15', occurrence: 'Earlier (EDT)', instant: '2026-11-01T05:15:00.000Z' },
  { edit: '2026-11-01T01:15', occurrence: 'Later (EST)', instant: '2026-11-01T06:15:00.000Z' },
  { edit: '2026-11-03T15:40', instant: '2026-11-03T20:40:00.000Z' },
  { edit: '2026-11-01T01:15', error: /occurs twice/ },
  { edit: '2026-03-08T02:15', error: /does not exist/ },
])('moves in farm time across DST with edit $edit', async ({ edit, instant, error, occurrence }) => {
  api.config.mockResolvedValue({ farm_timezone_effective: { zone: 'America/New_York' } })
  const send = vi.fn(async () => Response.json({ success: true }))
  vi.stubGlobal('fetch', send)
  mount(<TimelineMove jobId={203} printerId={10} start="2026-11-01T06:30:45.123Z"
    printers={wire.printers as Printer[]} onMoved={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: 'Move' }))
  const time = screen.getByLabelText('Start time')
  await waitFor(() => expect(time).toHaveValue('2026-11-01T01:30'))
  fireEvent.change(screen.getByLabelText('Printer'), { target: { value: '9' } })
  if (edit) fireEvent.change(time, { target: { value: edit } })
  if (occurrence) await userEvent.selectOptions(screen.getByLabelText('Occurrence'), screen.getByRole('option', { name: occurrence }))
  fireEvent.click(screen.getByRole('button', { name: 'Move job' }))
  if (error) {
    expect(await screen.findByRole('alert')).toHaveTextContent(error)
    expect(send).not.toHaveBeenCalled()
  } else {
    await waitFor(() => expect(send).toHaveBeenCalledWith('/api/jobs/203/move', expect.objectContaining({
      body: JSON.stringify({ printer_id: 9, scheduled_start: instant }),
    })))
    if (edit === '2026-11-03T15:40') {
      expect(new Date(instant!).getTimezoneOffset()).toBe(0)
      await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Moved job to 2026-11-03 15:40 (EST)'))
    }
  }
})

it.each(['chart', 'phone', 'Foundry'])('returns focus to the moved job in the %s after a cross-printer refetch', async surface => {
  await signIn(wire.me_operator, wire.permissions)
  api.get.mockResolvedValue({ ...wire.job_203, move_printer_ids: [9, 10] })
  const view = surface === 'Foundry'
    ? mount(<Schedule printers={wire.printers as Printer[]} now={Date.parse('2026-10-12T01:00:00Z')} />)
    : mount()
  await screen.findAllByRole('button', { name: /CertC order scheduled/ })
  const region = view.container.querySelector<HTMLElement>(
    surface === 'Foundry' ? '.f-schedule-lanes' : surface === 'phone' ? '.md\\:hidden' : '.hidden.md\\:flex.overflow-auto')!
  const job = await within(region).findByRole('button', { name: /CertC order scheduled/ })
  job.focus()
  await userEvent.keyboard('{Enter}')
  fireEvent.click(await screen.findByRole('button', { name: 'Move' }))
  await waitFor(() => expect(screen.getByLabelText('Start time')).toBeEnabled())
  fireEvent.change(screen.getByLabelText('Printer'), { target: { value: '9' } })
  const originalQueries = api.timeline.mock.calls.length
  const refreshed = { ...wire.timeline, slots: wire.timeline.slots.map(slot => slot.job_id === 203
    ? { ...slot, printer_id: 9, printer_name: 'New printer' } : slot) }
  let finishRefetch!: (data: typeof refreshed) => void
  api.timeline.mockImplementationOnce(() => new Promise(resolve => { finishRefetch = resolve }))
  fireEvent.click(screen.getByRole('button', { name: 'Move job' }))
  await waitFor(() => expect(api.timeline.mock.calls.length).toBeGreaterThan(originalQueries))
  finishRefetch(refreshed)
  const destination = surface === 'chart' ? region.querySelector<HTMLElement>('[data-printer-id="9"]')!
    : surface === 'Foundry' ? region.querySelector<HTMLElement>('.f-lane-name[href="/printers/9"]')!.parentElement! : region
  const moved = await within(destination).findByRole('button', { name: /CertC order scheduled/ })
  if (surface === 'phone') expect(await within(moved).findByText('New printer')).toBeVisible()
  await waitFor(() => expect(moved).toHaveFocus())
})

it.each(['printer_id', 'start'])('omits Move if the slot has no %s', async field => {
  await signIn(wire.me_operator, wire.permissions)
  const block = { job_id: 203, printer_id: 10, start: '2026-10-12T02:00:00Z', end: '2026-10-12T05:00:00Z', [field]: undefined }
  mount(<BlockDetail block={block} onMoved={vi.fn()} />)
  expect(await screen.findByText('Duration')).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Move' })).toBeNull()
})

it.each(['Printer', 'Start time'])('clears a server refusal when %s changes', async field => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ detail: 'Slot conflict' }, { status: 400 })))
  mount(<TimelineMove jobId={203} printerId={10} start="2026-10-12T02:00:00Z" printers={wire.printers as Printer[]} onMoved={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: 'Move' }))
  await waitFor(() => expect(screen.getByLabelText('Start time')).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: 'Move job' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Slot conflict')
  fireEvent.change(screen.getByLabelText(field), { target: { value: field === 'Printer' ? '9' : '2026-10-12T04:00' } })
  expect(screen.queryByRole('alert')).toBeNull()
})

it('reports the first drag refusal even after a second drag succeeds', async () => {
  await signIn(wire.me_operator, wire.permissions)
  let finishFirst!: (value: Response) => void
  const send = vi.fn()
    .mockImplementationOnce(() => new Promise<Response>(resolve => { finishFirst = resolve }))
    .mockResolvedValueOnce(Response.json({ success: true }))
  vi.stubGlobal('fetch', send)
  const view = mount()
  const job = await scheduledBlock(view)
  const row = view.container.querySelector('.timeline-grid[data-printer-id="9"]')!
  vi.spyOn(row, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 100, 960, 50))
  for (const x of [240, 320]) {
    fireEvent.mouseDown(job, { clientX: 1, clientY: 1 })
    fireEvent.mouseMove(window, { clientX: x, clientY: 120 })
    fireEvent.mouseUp(window, { clientX: x, clientY: 120 })
  }
  await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1))
  finishFirst(Response.json({ detail: 'First slot refused' }, { status: 400 }))
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Move failed: First slot refused'))
})

it('shows each Classic calendar day once across the fall DST change with reservations off', async () => {
  vi.stubEnv('TZ', 'America/New_York')
  try {
    vi.setSystemTime(new Date('2026-11-01T05:30:00Z'))
    await signIn(wire.me_viewer, wire.permissions)
    api.timeline.mockResolvedValue({ ...wire.timeline, reservations_enabled: false, reservations_mode: null, farm_timezone: 'UTC', slots: [] })
    mount()
    const first = await screen.findByText('Nov 1', { selector: 'span.ml-2' })
    expect(first.previousElementSibling).toHaveTextContent('Sun')
    expect(first.parentElement).toHaveStyle({ width: '1920px' })
    expect(first.parentElement).toHaveClass('text-[var(--brand-primary)]')
    const headers = Array.from(first.parentElement!.parentElement!.children, el => el.textContent)
    expect(headers).toEqual(['SunNov 1', 'MonNov 2', 'TueNov 3', 'WedNov 4', 'ThuNov 5', 'FriNov 6', 'SatNov 7'])
  } finally {
    vi.unstubAllEnvs()
  }
})
