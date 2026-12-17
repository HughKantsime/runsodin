import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import TimelapseArchive from './TimelapseArchive'

const principal = vi.hoisted(() => ({ role: 'admin', group_id: null as number | null }))
vi.mock('../../permissions', () => ({ getCurrentUser: () => principal }))
function show(folder = 'ready', overrides = {}) {
  const fetch = vi.fn(async (_url: string, init: RequestInit = {}) => Response.json({
    folder, enabled: false, eligible: 2, eligible_bytes: 321, days: 14, verified: 2, bytes: 321, waiting: 1, failed: 1,
    reasons: ['The archive is full.'], kept: 3, delete_pending: 4, last_run: null,
    ...overrides, ...JSON.parse(String(init.body || '{}')),
  }))
  vi.stubGlobal('fetch', fetch)
  render(<QueryClientProvider client={new QueryClient()}><TimelapseArchive /></QueryClientProvider>)
  return fetch
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); principal.group_id = null })
it('hides installation settings from organization admins', () => {
  principal.group_id = 1
  expect(show()).not.toHaveBeenCalled()
})
it('explains setup when no folder is configured', async () => {
  show('not_set')
  expect(await screen.findByText(/ODIN_TIMELAPSE_ARCHIVE_DIR/)).toBeTruthy()
  expect(screen.queryByRole('checkbox')).toBeNull()
  expect(screen.getByText(/4 copies waiting to be deleted/i)).toBeTruthy()
})
it('shows the queue and saves the age and switch together', async () => {
  const fetch = show()
  expect(await screen.findByText(/The archive is full/)).toBeTruthy()
  expect(screen.getByText(/4 copies waiting to be deleted/i)).toBeTruthy()
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '0' } })
  fireEvent.click(screen.getByRole('button', { name: /Save/ }))
  await waitFor(() => expect(fetch.mock.calls[1]?.[1]?.method).toBe('PUT'))
  expect(JSON.parse(String(fetch.mock.calls[1][1]?.body))).toEqual({ enabled: true, days: 0 })
})
it('asks before saving on the same disk and only sends confirmation once checked', async () => {
  const fetch = show()
  const toggle = await screen.findByRole('checkbox')
  fireEvent.click(toggle)
  const save = screen.getByRole('button', { name: /Save/ })
  fetch.mockResolvedValueOnce(Response.json({ detail: {
    code: 'same_disk', message: 'The archive is on the same disk. Check the network drive.',
  } }, { status: 409 }))
  fireEvent.click(save)
  const confirm = await screen.findByRole('checkbox', { name: /same disk/i })
  expect(save).toHaveProperty('disabled', true)
  fireEvent.click(confirm)
  fireEvent.click(save)
  await screen.findByText('Archive settings saved.')
  expect(screen.queryByRole('checkbox', { name: /same disk/i })).toBeNull()
  const bodies = fetch.mock.calls.filter(([, init]) => init?.method === 'PUT').map(([, init]) => JSON.parse(String(init?.body)))
  expect(bodies).toEqual([{ enabled: true, days: 14 }, { enabled: true, days: 14, same_disk: true }])
})
it('never offers a same disk override for other refusals', async () => {
  const fetch = show()
  fireEvent.click(await screen.findByRole('checkbox'))
  fetch.mockResolvedValueOnce(Response.json({ detail: 'Cannot save safely.' }, { status: 409 }))
  fireEvent.click(screen.getByRole('button', { name: /Save/ }))
  expect(await screen.findByText('Cannot save safely.')).toBeTruthy()
  expect(screen.getAllByRole('checkbox')).toHaveLength(1)
})

it('requires confirmation with the current number and size before freeing space', async () => {
  const fetch = show()
  fireEvent.click(await screen.findByRole('checkbox', { name: /Copy finished/ }))
  fireEvent.click(screen.getByRole('switch', { name: /Remove the original/ }))
  const save = screen.getByRole('button', { name: /Save archive/ })
  expect(save).toBeDisabled()
  const confirm = screen.getByRole('checkbox', { name: /2 recordings.*321 bytes/ })
  expect(confirm).toHaveAccessibleName(/only copy.*backups.*no videos.*24 hours/i)
  fireEvent.click(confirm)
  fireEvent.click(save)
  await screen.findByText('Archive settings saved.')
  expect(JSON.parse(String(fetch.mock.calls[1][1]?.body))).toMatchObject({ remove_original: true })
})

it('lists files only on request and offers no deletion', async () => {
  const fetch = show()
  const inspect = await screen.findByRole('button', { name: /Check for files/ })
  expect(fetch).toHaveBeenCalledTimes(1)
  fetch.mockResolvedValueOnce(Response.json({ count: 1, files: ['2026/unknown.mp4'] }))
  fireEvent.click(inspect)
  expect(await screen.findByText('2026/unknown.mp4')).toBeInTheDocument()
  expect(screen.getByText(/1 file without a recording/)).toBeInTheDocument()
  expect(fetch.mock.calls[1][0]).toContain('/config/timelapse-archive/unlisted')
  expect(screen.queryByRole('button', { name: /delete/i })).toBeNull()
})

it.each(['eligible', 'eligible_bytes'])('hides removal without %s and separates restore checks', async key => {
  show('ready', { [key]: undefined, checking: 4 })
  await screen.findByRole('checkbox', { name: /Copy finished/ })
  expect(screen.queryByRole('switch')).toBeNull()
  expect(screen.getByText(/Checking recordings after a database restore/).parentElement).toHaveTextContent('4')
})

it('lets an administrator retry after a disk cannot free space', async () => {
  show('ready', { enabled: true, remove_original: true, removal_paused: true })
  expect(await screen.findByText(/paused removal/i)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /Save archive settings/ })).toBeEnabled()
})
