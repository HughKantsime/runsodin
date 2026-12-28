import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import Alerts from './Alerts'
import { groupAlerts } from './alertGroups'
import { alerts as api } from '../../api'
import { getCurrentUser } from '../../permissions'

vi.mock('../../api', () => ({ alerts: { unreadCount: async () => ({ unread_count: 3 }), list: vi.fn(), remove: vi.fn(), markRead: vi.fn(), markAllRead: vi.fn(), dismiss: vi.fn() }, fetchAPI: vi.fn(async () => ({ user_digest: null })), approveJob: vi.fn(), rejectJob: vi.fn(), printers: {} }))
vi.mock('../../permissions', () => ({ getCurrentUser: vi.fn() }))

const TITLE = 'Hubble: Pikachu Magnet (H2D) 12-up 5-colour auto-flush paused'
function mk(id: number, hour: number, over: Record<string, unknown> = {}) {
  return { id, title: TITLE, message: null, severity: 'warning', alert_type: 'print_paused', is_read: false, is_dismissed: false, printer_id: 7, printer_name: 'H2D-1', created_at: `2026-10-11T${String(hour).padStart(2, '0')}:00:00`, ...over }
}
const trio = () => [mk(3, 12), mk(2, 11), mk(1, 10)]

function show() {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><Alerts /></MemoryRouter></QueryClientProvider>)
}

beforeEach(() => {
  vi.mocked(getCurrentUser).mockReturnValue({ username: 'op', role: 'operator' } as any)
  vi.mocked(api.dismiss).mockResolvedValue(undefined as any)
  vi.mocked(api.markRead).mockResolvedValue(undefined as any)
})
afterEach(() => { cleanup(); vi.clearAllMocks() })

test('a group shows the count and expands to its members', async () => {
  vi.mocked(api.list).mockResolvedValue(trio() as any)
  show()
  await screen.findByText('x3')
  expect(screen.getAllByText(TITLE)).toHaveLength(1)
  expect(screen.getByText(TITLE).getAttribute('title')).toBe(TITLE)
  expect(screen.getByText(/^first .*, last /)).toBeTruthy()
  expect(screen.getByText('3 unread')).toBeTruthy() // counts stay per alert
  const toggle = screen.getByRole('button', { name: 'Show 3 alerts' })
  expect(toggle.getAttribute('aria-expanded')).toBe('false')
  expect(screen.queryAllByRole('button', { name: 'Dismiss' })).toHaveLength(0)
  fireEvent.click(toggle)
  expect(screen.getByRole('button', { name: 'Hide 3 alerts' }).getAttribute('aria-expanded')).toBe('true')
  expect(screen.getAllByRole('button', { name: 'Dismiss' })).toHaveLength(3)
  expect(screen.getAllByRole('button', { name: 'Mark read' })).toHaveLength(3)
})

test('group dismiss calls the API once per member and keeps a failed member', async () => {
  // The list is read again after a group action, so the mock answers as the server would.
  const gone = new Set<number>()
  vi.mocked(api.list).mockImplementation(async () => trio().filter(a => !gone.has(a.id)) as any)
  vi.mocked(api.dismiss).mockImplementation(async (id: number) => { if (id === 2) throw new Error('refused'); gone.add(id) })
  const notify = vi.spyOn(toast, 'error')
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'Dismiss 3 alerts' }))
  await waitFor(() => expect(notify).toHaveBeenCalledWith('Failed to dismiss 1 of 3 alerts'))
  expect(api.dismiss).toHaveBeenCalledTimes(3)
  expect(vi.mocked(api.dismiss).mock.calls.map(c => c[0])).toEqual([3, 2, 1])
  await waitFor(() => expect(screen.queryByText('x3')).toBeNull())
  expect(api.list).toHaveBeenCalledTimes(2)   // once on load, once after the action
  expect(screen.getByText(TITLE)).toBeTruthy() // the failed member stays visible
  expect(screen.getAllByRole('button', { name: 'Dismiss' })).toHaveLength(1)
  notify.mockRestore()
})

test('group mark read calls the API only for unread members', async () => {
  const read = new Set<number>([2])
  vi.mocked(api.list).mockImplementation(async () => [mk(3, 12), mk(2, 11), mk(1, 10)].map(a => ({ ...a, is_read: read.has(a.id) })) as any)
  vi.mocked(api.markRead).mockImplementation(async (id: number) => { read.add(id) })
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'Mark 2 alerts read' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Mark 2 alerts read' })).toBeNull())
  expect(vi.mocked(api.markRead).mock.calls.map(c => c[0])).toEqual([3, 1])
})

test('a single alert renders as before', async () => {
  vi.mocked(api.list).mockResolvedValue([mk(1, 10)] as any)
  show()
  const title = await screen.findByText(TITLE)
  expect(screen.queryByText(/^x\d+$/)).toBeNull()
  expect(document.querySelector('[aria-expanded]')).toBeNull()
  expect(title.className).not.toContain('line-clamp')
  expect(title.getAttribute('title')).toBeNull()
  expect(screen.getByRole('button', { name: 'Mark read' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Delete alert' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Dismiss' })).toBeTruthy()
})

test('a group action that finishes after the filter changed reloads the list on screen, not the old one', async () => {
  // Codex sign-off 11-12: rows and the paging offset were patched by hand and went wrong when
  // the filter changed mid-action. Now the current list is simply read again.
  let release: () => void = () => {}
  vi.mocked(api.list).mockResolvedValue(trio() as any)
  vi.mocked(api.dismiss).mockImplementation(() => new Promise<void>(resolve => { release = resolve }) as any)
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'Dismiss 3 alerts' }))
  await waitFor(() => expect(api.dismiss).toHaveBeenCalledTimes(1))
  const before = vi.mocked(api.list).mock.calls.length
  vi.mocked(api.dismiss).mockResolvedValue(undefined as any)
  release()
  await waitFor(() => expect(api.dismiss).toHaveBeenCalledTimes(3))
  await waitFor(() => expect(vi.mocked(api.list).mock.calls.length).toBe(before + 1))
  const calls = vi.mocked(api.list).mock.calls
  const last = calls[calls.length - 1][0]
  expect(last.offset).toBe(0)
})

async function refresh(rows: ReturnType<typeof trio>) {
  vi.mocked(api.list).mockResolvedValue(rows as any)
  await act(async () => { window.dispatchEvent(new Event('odin:alerts-changed')) })
}

test.each([1, 2, 3, 4])('an open group stays open after a newer repeat and dismissal of member %i', async id => {
  vi.mocked(api.list).mockResolvedValue(trio() as any)
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'Show 3 alerts' }))
  const four = [mk(4, 13), ...trio()]
  await refresh(four)
  await screen.findByRole('button', { name: 'Hide 4 alerts' })
  await refresh(four.filter(a => a.id !== id))
  await screen.findByRole('button', { name: 'Hide 3 alerts' })
})

test('a window key survives either end changing and belongs to only one fragment after a split', () => {
  const first = [mk(4, 22), mk(3, 12), mk(2, 2), mk(1, 1)]
  const original = groupAlerts(first)
  const chain = [mk(5, 23), ...first]
  const joined = groupAlerts(chain, undefined, original)
  expect(joined[0].key).toBe(original[0].key)
  for (const id of [1, 2, 4, 5]) {
    const remaining = groupAlerts(chain.filter(a => a.id !== id), undefined, joined)
    expect(remaining.map(g => g.key)).toEqual([original[0].key])
  }
  const split = groupAlerts(chain.filter(a => a.id !== 3), undefined, joined)
  expect(split[1].oldest.id).toBe(joined[0].oldest.id)
  expect(split[1].key).toBe(original[0].key)
  expect(split[1].key).not.toBe(split[0].key)
  const next = groupAlerts([mk(6, 23), ...chain.filter(a => a.id !== 3)], undefined, split)
  expect(next.map(g => g.key)).toEqual(split.map(g => g.key))
  // New arrivals don't count as survivors. Once part of the prior group,
  // the same member makes the newer fragment the larger one.
  const larger = [mk(6, 23), ...chain]
  const before = groupAlerts(larger, undefined, joined)
  const after = groupAlerts(larger.filter(a => a.id !== 3), undefined, before)
  expect(after[0].key).toBe(original[0].key)
  const single = groupAlerts([first[0]], undefined, after)
  expect(single[0].key).toBe(original[0].key)
  expect(groupAlerts([first[0]], undefined, single)[0].key).toBe(single[0].key)
})

test('removing a bridge splits a chain into independently expandable groups', async () => {
  const chain = [mk(5, 23), mk(4, 22), mk(3, 12), mk(2, 2), mk(1, 1)]
  vi.mocked(api.list).mockResolvedValue(chain as any)
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'Show 5 alerts' }))
  await refresh(chain.filter(a => a.id !== 3))
  await screen.findByRole('button', { name: 'Hide 2 alerts' })
  fireEvent.click(screen.getByRole('button', { name: 'Show 2 alerts' }))
  expect(screen.getAllByRole('button', { name: 'Hide 2 alerts' })).toHaveLength(2)
  await refresh([mk(6, 23), ...chain.filter(a => a.id !== 3)])
  await screen.findByRole('button', { name: 'Hide 3 alerts' })
  expect(screen.getByRole('button', { name: 'Hide 2 alerts' })).toBeVisible()
})

test('a single job becoming a group keeps the focused rejection reason', async () => {
  const job = { alert_type: 'job_submitted', job_id: 9 }
  const first = mk(1, 10, job)
  vi.mocked(api.list).mockResolvedValue([first] as any)
  show()
  fireEvent.click(await screen.findByTitle('Reject Job'))
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Reduce infill' } })
  await refresh([mk(2, 11, job), first])
  await screen.findByRole('button', { name: 'Hide 2 alerts' })
  expect(screen.getByRole('textbox')).toHaveValue('Reduce infill')
  expect(screen.getByRole('textbox')).toHaveFocus()
})

test.each(['Reject Job', 'Cancel'])('closing a single rejection with %s leaves later repeats collapsed', async close => {
  const job = { alert_type: 'job_submitted', job_id: 9 }
  const first = mk(1, 10, job)
  vi.mocked(api.list).mockResolvedValue([first] as any)
  show()
  fireEvent.click(await screen.findByTitle('Reject Job'))
  fireEvent.click(screen.getByRole('button', { name: close }))
  expect(screen.queryByRole('textbox')).toBeNull()
  await refresh([mk(2, 11, job), first])
  await screen.findByText('x2')
  expect(screen.getByRole('button', { name: 'Show 2 alerts', expanded: false })).toBeVisible()
})

test('closing Reject preserves a manually expanded group through a singleton', async () => {
  const job = { alert_type: 'job_submitted', job_id: 9 }
  const first = mk(1, 10, job)
  const pair = [mk(2, 11, job), first]
  vi.mocked(api.list).mockResolvedValue(pair as any)
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'Show 2 alerts' }))
  await refresh([first])
  fireEvent.click(await screen.findByTitle('Reject Job'))
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  await refresh(pair)
  expect(await screen.findByRole('button', { name: 'Hide 2 alerts' })).toBeVisible()
})

test('Reject expands a long title only on opening the form', async () => {
  const title = TITLE.repeat(2)
  vi.mocked(api.list).mockResolvedValue([mk(1, 10, { title, alert_type: 'job_submitted', job_id: 9 })] as any)
  show()
  const toggle = await screen.findByTitle(title)
  fireEvent.click(screen.getByTitle('Reject Job'))
  expect(toggle).toHaveAttribute('aria-expanded', 'true')
  fireEvent.click(toggle)
  fireEvent.click(screen.getByTitle('Reject Job'))
  expect(toggle).toHaveAttribute('aria-expanded', 'false')
  expect(screen.queryByRole('textbox')).toBeNull()
})

test.each(['read', 'dismiss'])('group %s blocks duplicate submissions during the loop and never resends successful members after a failed refresh', async action => {
  const read = action === 'read'
  const call = read ? api.markRead : api.dismiss
  const label = (count: number) => read ? 'Mark ' + count + ' alerts read' : 'Dismiss ' + count + ' alerts'
  let fail: (err: Error) => void
  vi.mocked(api.list).mockResolvedValueOnce(trio() as any)
    .mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
  let release: () => void
  vi.mocked(call).mockImplementationOnce(() => new Promise(resolve => { release = resolve }))
    .mockRejectedValueOnce(new Error()).mockRejectedValueOnce(new Error())
  show()
  const button = await screen.findByRole('button', { name: label(3) })
  fireEvent.click(button)
  expect(button).toBeDisabled()
  fireEvent.click(button)
  expect(call).toHaveBeenCalledTimes(1)
  await act(async () => release())
  const retry = await screen.findByRole('button', { name: label(2) })
  expect(retry).toBeEnabled()
  await act(async () => fail(new Error('Offline')))
  expect(retry).toBeEnabled()
  expect(call).toHaveBeenCalledTimes(3)
  vi.mocked(call).mockImplementationOnce(() => new Promise(resolve => { release = resolve }))
  fireEvent.click(retry)
  expect(retry).toBeDisabled()
  fireEvent.click(retry)
  await refresh(read ? [mk(3, 12, { is_read: true }), ...trio().slice(1)] : trio().slice(1))
  expect(retry).toBeDisabled()
  fireEvent.click(retry)
  expect(call).toHaveBeenCalledTimes(4)
  await act(async () => release())
  await waitFor(() => expect(vi.mocked(call).mock.calls.map(([id]) => id)).toEqual([3, 2, 1, 2, 1]))
})

test.each([1, 2, 3])('the older, larger or tied fragment retains expansion against %i newer members', async count => {
  const chain = [mk(6, 23), mk(5, 22), mk(4, 21)].slice(-count)
    .concat(mk(3, 12), mk(2, 2), mk(1, 1), mk(0, 0, { message: 'Oldest member' }))
  vi.mocked(api.list).mockResolvedValue(chain as any)
  show()
  const toggle = await screen.findByRole('button', { name: 'Show ' + chain.length + ' alerts' })
  fireEvent.click(toggle)
  await refresh(chain.filter(a => a.id !== 3))
  expect(await screen.findByRole('button', { name: 'Hide 3 alerts' })).toBe(toggle)
  expect(screen.getByText('Oldest member')).toBeVisible()
  if (count > 1) expect(screen.getByRole('button', { name: 'Show ' + count + ' alerts' })).toBeVisible()
})

test('group actions recover after an unrelated failed refresh', async () => {
  const client = new QueryClient()
  vi.mocked(api.list).mockResolvedValueOnce(trio() as any).mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce([])
  render(<QueryClientProvider client={client}><MemoryRouter><Alerts /></MemoryRouter></QueryClientProvider>)
  const button = await screen.findByRole('button', { name: 'Dismiss 3 alerts' })
  await act(async () => { window.dispatchEvent(new Event('odin:alerts-changed')) })
  await waitFor(() => expect(client.getQueryCache().find({ queryKey: ['alerts', 'list'], exact: false })?.state.status).toBe('error'))
  expect(button).toBeEnabled()
  fireEvent.click(button)
  await waitFor(() => expect(api.dismiss).toHaveBeenCalledTimes(3))
})

test('an open group retains expansion through a single surviving member', async () => {
  vi.mocked(api.list).mockResolvedValue(trio() as any)
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'Show 3 alerts' }))
  await refresh([mk(2, 11)])
  await screen.findByTitle('Mark read')
  await refresh([mk(4, 13), mk(2, 11)])
  await screen.findByText('x2')
  expect(screen.getByRole('button', { name: 'Hide 2 alerts' })).toHaveAttribute('aria-expanded', 'true')
  expect(screen.getAllByTitle('Mark read')).toHaveLength(2)
})

test.each(['read', 'dismiss'])('dashboard group %s patches Unread after switching tabs even if refresh fails', async action => {
  let release: () => void
  const call = action === 'read' ? api.markRead : api.dismiss
  vi.mocked(call).mockImplementationOnce(() => new Promise(resolve => { release = resolve }))
  vi.mocked(api.list).mockResolvedValueOnce(trio() as any).mockResolvedValueOnce(trio() as any)
    .mockRejectedValueOnce(new Error('offline'))
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/alerts?filter=dashboard']}>
    <Alerts />
  </MemoryRouter></QueryClientProvider>)
  const label = action === 'read' ? 'Mark 3 alerts read' : 'Dismiss 3 alerts'
  fireEvent.click(await screen.findByRole('button', { name: label }))
  fireEvent.click(screen.getByRole('button', { name: 'Unread' }))
  await screen.findByText('x3')
  await act(async () => release())
  expect(call).toHaveBeenCalledTimes(3)
  expect(api.list).toHaveBeenCalledTimes(3)
  expect(await screen.findByText(/no alerts/i)).toBeVisible()
})
