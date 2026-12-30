import { render, screen, fireEvent, waitFor, cleanup, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, afterEach, expect, test, vi } from 'vitest'
import Timelapses from './Timelapses'
import toast from 'react-hot-toast'
const api = vi.hoisted(() => ({ list: vi.fn(), restore: vi.fn(), detail: vi.fn(), remove: vi.fn(), release: vi.fn(), check: vi.fn(), edit: vi.fn(), receipt: vi.fn(), recheck: vi.fn(), allowed: true }))
vi.mock('../../api', async () => ({ auth: { me: vi.fn() }, printers: { list: vi.fn().mockResolvedValue([{ id: 9, name: 'Owned printer' }]) }, timelapses: { ...(await import('../../api/cameras')).timelapses, list: api.list, restore: api.restore, recheckFacts: api.recheck, detail: api.detail, delete: api.remove, release: api.release, checkMedia: api.check, edit: api.edit, editReceipt: api.receipt } }))
vi.mock('../../permissions', () => ({ canDo: (action: string) => api.allowed && action === 'printers.edit' }))
const row = { id: 17, printer_id: 9, printer_name: 'Owned printer', print_job_id: 212, print_name: null, status: 'ready', frame_count: 3 }
const user = { id: 3, username: 'Owned admin', role: 'admin', group_id: 1 }
function mount(principal: any = user) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } }); client.setQueryData(['auth', 'me'], principal)
  const view = render(<QueryClientProvider client={client}><MemoryRouter><Timelapses /></MemoryRouter></QueryClientProvider>)
  return { client, ...view }
}
beforeEach(() => { api.allowed = true; api.list.mockResolvedValue({ timelapses: [row], total: 49 }); api.detail.mockResolvedValue({ row, etag: '"exact-authorized-nonce"' }); api.remove.mockResolvedValue(undefined); api.check.mockResolvedValue(undefined) })
afterEach(() => { cleanup(); vi.useRealTimers(); api.remove.mockReset(); api.release.mockReset(); vi.clearAllMocks(); vi.unstubAllGlobals(); vi.restoreAllMocks() })
test('only cards with a picture load a lazy, versioned image above the text', async () => {
  api.list.mockResolvedValue({ timelapses: [
    { ...row, has_poster: true, poster_version: 'current' },
    { ...row, id: 18, has_poster: false },
  ], total: 2 })
  mount()
  const cards = await screen.findAllByRole('article')
  const image = cards[0].querySelector('img')!
  expect(image).toHaveAttribute('loading', 'lazy')
  expect(image).toHaveAttribute('alt', '')
  expect(image).toHaveAttribute('src', '/api/timelapses/17/poster?version=%22current%22')
  expect(cards[0].firstElementChild).toBe(image.parentElement)
  expect(image.parentElement).toHaveClass('aspect-video')
  expect(cards[1].querySelector('img')).toBeNull()
})
test('an unavailable picture leaves the recording usable and a new version can load', async () => {
  const item = { ...row, has_poster: true, poster_version: 'first' }
  api.list.mockResolvedValue({ timelapses: [item], total: 1 })
  const { client } = mount()
  const card = await screen.findByRole('article')
  const image = card.querySelector('img')!
  fireEvent.error(image)
  expect(card.querySelector('.aspect-video')).toBeNull()
  expect(screen.getByRole('button', { name: 'Play recording 17' })).toBeEnabled()
  await act(async () => { await client.invalidateQueries({ queryKey: ['timelapses'] }) })
  expect(card.querySelector('img')).toBeNull()
  api.list.mockResolvedValue({ timelapses: [{ ...item, poster_version: 'second' }], total: 1 })
  await act(async () => { await client.invalidateQueries({ queryKey: ['timelapses'] }) })
  await waitFor(() => expect(card.querySelector('img')).toHaveAttribute('src', '/api/timelapses/17/poster?version=%22second%22'))
  expect(card.querySelector('img')).toBeVisible()
})
test('reopening the list retries a failed picture with the same version', async () => {
  api.list.mockResolvedValue({ timelapses: [{ ...row, has_poster: true, poster_version: 'first' }], total: 1 })
  const { unmount } = mount()
  const card = await screen.findByRole('article')
  fireEvent.error(card.querySelector('img')!)
  expect(card.querySelector('.aspect-video')).toBeNull()
  unmount()
  mount()
  expect((await screen.findByRole('article')).querySelector('.aspect-video img')).toBeVisible()
})
test('only a recent ready recording missing its picture keeps the list polling', async () => {
  vi.useFakeTimers()
  try {
    vi.setSystemTime(new Date('2026-12-01T12:15:00Z'))
    const recent = { ...row, has_poster: false, completed_at: '2026-12-01T12:14:00' }
    const items = [
      { ...recent, status: 'capturing' }, { ...recent, status: 'encoding' },
      { ...recent, has_poster: true }, { ...recent, has_poster: undefined },
      { ...recent, completed_at: null }, { ...recent, completed_at: 'invalid' },
      { ...recent, completed_at: '2026-12-01T12:00:00Z' },
    ].map((item, id) => ({ ...item, id }))
    api.list.mockResolvedValue({ timelapses: items, total: items.length })
    const { client } = mount()
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(api.list).toHaveBeenCalledTimes(1)
    api.list.mockResolvedValue({ timelapses: [...items, recent], total: items.length + 1 })
    await act(async () => { await client.invalidateQueries({ queryKey: ['timelapses'] }) })
    expect(api.list).toHaveBeenCalledTimes(2)
    api.list.mockResolvedValue({ timelapses: items, total: items.length })
    await act(async () => { await vi.advanceTimersByTimeAsync(30000) })
    expect(api.list).toHaveBeenCalledTimes(3)
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(api.list).toHaveBeenCalledTimes(3)
  } finally { vi.useRealTimers() }
})
test('a browser clock behind the server still polls for a missing picture', async () => {
  vi.useFakeTimers()
  try {
    vi.setSystemTime(new Date('2026-12-01T12:15:00Z'))
    const ahead = { ...row, has_poster: false, completed_at: '2026-12-01T12:15:40' }
    api.list.mockResolvedValue({ timelapses: [ahead], total: 1 })
    mount()
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(api.list).toHaveBeenCalledTimes(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(30000) })
    expect(api.list).toHaveBeenCalledTimes(2)
  } finally { vi.useRealTimers() }
})
test.each(['removing', 'restoring'])('%s still refreshes every five seconds', async original => {
  vi.useFakeTimers()
  try {
    const item = { ...row, original, has_poster: false, completed_at: new Date().toISOString() }
    api.list.mockResolvedValue({ timelapses: [item], total: 1 })
    mount()
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(api.list).toHaveBeenCalledTimes(2)
  } finally { vi.useRealTimers() }
})
test.each(['classic', 'foundry'])('%s card shows the full print name with a secondary job number', async theme => {
  document.documentElement.dataset.theme = theme
  try {
    const name = 'Replacement mounting bracket ' + 'x'.repeat(160)
    api.list.mockResolvedValue({ timelapses: [{ ...row, print_name: name }], total: 1 })
    mount()
    const title = await screen.findByText(name)
    expect(screen.getByRole('heading', { name: 'Owned printer' })).toBeInTheDocument()
    expect(title).toHaveClass('whitespace-normal', '[overflow-wrap:anywhere]')
    expect(title).not.toHaveClass('truncate')
    expect(screen.getByText('Job #212')).toHaveClass('text-sm', 'text-[var(--brand-text-muted)]')
    expect(screen.getByText('Job #212').parentElement).toBe(title)
  } finally { delete document.documentElement.dataset.theme }
})
test.each(['classic', 'foundry'])('%s card keeps the original job line when print_name is null', async theme => {
  document.documentElement.dataset.theme = theme
  try {
    mount()
    const job = await screen.findByText('Job #212')
    expect(job.outerHTML).toBe('<p>Job #212</p>')
    expect(screen.getByRole('heading', { name: 'Owned printer' })).toBeInTheDocument()
  } finally { delete document.documentElement.dataset.theme }
})
test('card without a job or print name has no job line', async () => {
  api.list.mockResolvedValue({ timelapses: [{ ...row, print_job_id: null }], total: 1 })
  mount(); await screen.findByRole('heading', { name: 'Owned printer' })
  expect(screen.queryByText(/Job #/)).not.toBeInTheDocument()
})
test('filters and pagination use bounded list envelope; editor opens only explicitly', async () => {
  mount(); await screen.findByRole('button', { name: 'Play recording 17' })
  expect(screen.getByRole('link', { name: 'Back to Cameras' })).toHaveAttribute('href', '/cameras')
  fireEvent.click(screen.getByRole('button', { name: 'Next' })); await waitFor(() => expect(api.list).toHaveBeenLastCalledWith({ printer_id: undefined, status: undefined, limit: 24, offset: 24 }))
  fireEvent.change(screen.getByLabelText('Status filter'), { target: { value: 'failed' } }); await waitFor(() => expect(api.list).toHaveBeenLastCalledWith({ printer_id: undefined, status: 'failed', limit: 24, offset: 0 }))
  expect(await screen.findByRole('button', { name: 'Edit recording 17' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Confirm trim' })).not.toBeInTheDocument()
})
test('authorized detail exact ETag is retained for confirmation and duplicate-click guarded', async () => {
  let finish!: () => void; api.remove.mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve }))
  mount(); fireEvent.click(await screen.findByRole('button', { name: 'Delete recording 17' }))
  const confirm = await screen.findByRole('button', { name: 'Confirm deletion' }); fireEvent.click(confirm); fireEvent.click(confirm)
  expect(api.detail).toHaveBeenCalledWith(17, expect.any(AbortSignal)); expect(api.remove).toHaveBeenCalledTimes(1); expect(api.remove).toHaveBeenCalledWith(17, '"exact-authorized-nonce"', expect.any(AbortSignal))
  await act(async () => finish()); await waitFor(() => expect(screen.queryByRole('button', { name: 'Confirm deletion' })).not.toBeInTheDocument())
})
const more = { status: 503, code: 'timelapse_delete_continues' }
async function advance(ms: number) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms) })
}
async function beginDelete() {
  api.list.mockResolvedValue({ timelapses: [row, { ...row, id: 18 }], total: 49 })
  const view = mount()
  fireEvent.click(await screen.findByText('Delete recording 17'))
  const confirm = await screen.findByText('Confirm deletion')
  vi.useFakeTimers()
  await act(async () => { fireEvent.click(confirm) })
  return view
}

test.each(['wait', 'request'])('Stop during a %s keeps the confirmed version for Retry', async phase => {
  let finish!: (reason: unknown) => void
  api.remove.mockRejectedValueOnce(more)
  if (phase === 'request') api.remove.mockImplementationOnce(() => new Promise((_, reject) => { finish = reject }))
  await beginDelete()
  const calls = phase === 'request' ? 2 : 1
  if (phase === 'request') await advance(10000)
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Stop' })) })
  if (phase === 'request') {
    expect(api.remove.mock.calls[1][2].aborted).toBe(false)
    expect(screen.getByText('Confirm deletion')).toBeDisabled()
    expect(screen.queryByRole('alert')).toBeNull()
    await act(async () => finish(more))
  }
  await advance(30000)
  expect(api.remove).toHaveBeenCalledTimes(calls)
  expect(document.activeElement).toContainElement(screen.getByRole('alert'))
  expect(screen.getByRole('alert').textContent).toBe('Stopped. Part of this recording is already deleted. Press Retry deletion to continue where it stopped.')
  await act(async () => { fireEvent.click(screen.getByText('Retry deletion')) })
  expect(api.remove).toHaveBeenCalledTimes(calls + 1)
  expect(api.remove).toHaveBeenLastCalledWith(17, '"exact-authorized-nonce"', expect.any(AbortSignal))
  expect(api.detail).toHaveBeenCalledTimes(1)
  expect(screen.queryByRole('alertdialog')).toBeNull()
})

test.each([
  ['conflict', { status: 409 }, 'Some files are missing or have changed.', true],
  ['stale version', { status: 412 }, 'The recording changed.', true],
  ['refusal', { status: 503, detail: 'Timelapse retirement refused: manifest_limit' }, 'give support this code: manifest_limit.', false],
  ['network failure', new TypeError('Failed to fetch'), 'ODIN could not confirm the deletion.', false],
  ['unreadable response', { status: 502 }, 'ODIN could not confirm the deletion.', false],
] as const)('ends the repeat on %s', async (_, error, message, closed) => {
  api.remove.mockRejectedValueOnce(more).mockRejectedValueOnce(error)
  await beginDelete()
  await advance(40000)
  expect(api.remove).toHaveBeenCalledTimes(2)
  expect(screen.getByRole('alert')).toHaveTextContent(message)
  expect(!screen.queryByRole('alertdialog')).toBe(closed)
  // One refresh when the recording is partly deleted, one more when the dialog closes on the answer.
  expect(api.list).toHaveBeenCalledTimes(closed ? 3 : 2)
  if (!closed) expect(screen.getByText('Retry deletion')).toBeEnabled()
})

test.each(['unmount', 'printer', 'status', 'page', 'sign out', 'permission', 'Escape', 'backdrop', 'Cancel'])(
  '%s ends a waiting repeat', async action => {
    api.remove.mockRejectedValueOnce(more)
    const { client, unmount } = await beginDelete()
    expect(screen.getByRole('status')).toHaveTextContent('Step 2')
    if (action === 'unmount') { unmount(); mount() }
    if (action === 'printer') fireEvent.change(screen.getByLabelText('Printer filter'), { target: { value: '9' } })
    if (action === 'status') fireEvent.change(screen.getByLabelText('Status filter'), { target: { value: 'failed' } })
    if (action === 'page') fireEvent.click(screen.getByText('Next'))
    if (action === 'sign out') client.setQueryData(['auth', 'me'], null)
    if (action === 'permission') api.allowed = false
    if (action === 'Escape') fireEvent.keyDown(document, { key: 'Escape' })
    if (action === 'backdrop') fireEvent.click(screen.getByRole('alertdialog'))
    if (action === 'Cancel') fireEvent.click(screen.getByText('Cancel'))
    await advance(30000)
    expect(api.remove).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })

test('closing during a repeat lets the request finish and prevents another delete meanwhile', async () => {
  let finish!: (reason: unknown) => void
  api.remove.mockRejectedValueOnce(more).mockImplementationOnce(() => new Promise((_, reject) => { finish = reject }))
  await beginDelete()
  await advance(10000)
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(screen.queryByRole('alertdialog')).toBeNull()
  expect(api.remove.mock.calls[1][2].aborted).toBe(false)
  expect(screen.getByText('Delete recording 18')).toBeDisabled()
  await act(async () => finish(more))
  await advance(30000)
  expect(api.remove).toHaveBeenCalledTimes(2)
  expect(screen.queryByRole('alert')).toBeNull()
  expect(screen.getByText('Delete recording 18')).toBeEnabled()
})

test.each(['Stop', 'Escape'])('%s during a request that finishes the delete', async action => {
  let finish!: () => void
  api.remove.mockRejectedValueOnce(more).mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve }))
  await beginDelete()
  await advance(10000)
  if (action === 'Stop') fireEvent.click(screen.getByText('Stop'))
  else fireEvent.keyDown(document, { key: 'Escape' })
  await act(async () => finish())
  await advance(30000)
  expect(screen.queryByRole('alertdialog')).toBeNull()
  expect(screen.queryByRole('alert')).toBeNull()
  expect(api.remove).toHaveBeenCalledTimes(2)
  expect(api.list).toHaveBeenCalledTimes(3)
})

test('closing during a request that then fails refreshes the list', async () => {
  let fail!: (reason: unknown) => void
  api.remove.mockRejectedValueOnce(more).mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
  await beginDelete()
  await advance(10000)
  fireEvent.keyDown(document, { key: 'Escape' })
  await act(async () => fail({ status: 412 }))
  expect(api.list).toHaveBeenCalledTimes(3)
  expect(screen.getByText('Delete recording 18')).toBeEnabled()
})

test('losing the administrator role ends a waiting repeat at once', async () => {
  api.remove.mockRejectedValueOnce(more)
  const { client } = await beginDelete()
  const admin = client.getQueryData<any>(['auth', 'me'])
  await act(async () => { client.setQueryData(['auth', 'me'], { ...admin, role: 'operator' }) })
  await advance(1)
  expect(screen.queryByRole('alertdialog')).toBeNull()
  await act(async () => { client.setQueryData(['auth', 'me'], admin) })
  await advance(30000)
  expect(api.remove).toHaveBeenCalledTimes(1)
})

test('switching to phone width closes a repeating release without aborting its current request', async () => {
  let resize!: () => void, finish!: (reason: unknown) => void
  const media = { matches: false, addEventListener: (_: string, callback: () => void) => { resize = callback } }
  vi.stubGlobal('matchMedia', (query: string) => query.includes('pointer: coarse') ? media : { matches: false })
  try {
    const attention = { ...row, needs_attention: true, leftovers: [{ relative_path: 'unknown.mp4' }] }
    api.list.mockResolvedValue({ timelapses: [attention], total: 1 })
    api.detail.mockResolvedValue({ row: attention, etag: '"verified"' })
    api.release.mockRejectedValueOnce(more).mockImplementationOnce(() => new Promise((_, reject) => { finish = reject }))
    mount()
    fireEvent.click(await screen.findByText('Release recording 17'))
    const confirm = await screen.findByText('Confirm release')
    vi.useFakeTimers()
    await act(async () => { fireEvent.click(confirm) })
    await advance(10000)
    expect(api.release).toHaveBeenCalledTimes(2)
    act(() => { media.matches = true; resize() })
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(api.release.mock.calls[1][2].aborted).toBe(false)
    await act(async () => finish(more))
    act(() => { media.matches = false; resize() })
    await advance(30000)
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(api.release).toHaveBeenCalledTimes(2)
    expect(api.remove).not.toHaveBeenCalled()
  } finally { vi.unstubAllGlobals() }
})

test('the first pending request blocks closing and the repeat blocks other recordings', async () => {
  let finish!: (reason: unknown) => void
  api.remove.mockImplementationOnce(() => new Promise((_, reject) => { finish = reject }))
  await beginDelete()
  expect(screen.getByText('Cancel')).toBeDisabled()
  fireEvent.keyDown(document, { key: 'Escape' })
  fireEvent.click(screen.getByRole('alertdialog'))
  expect(screen.getByText('Confirm deletion')).toBeDisabled()
  await act(async () => finish(more))
  const other = screen.getByText('Delete recording 18')
  expect(other).toBeDisabled()
  fireEvent.click(other)
  expect(api.detail).toHaveBeenCalledTimes(1)
  await advance(10000)
  expect(api.remove).toHaveBeenCalledTimes(2)
  expect(api.remove.mock.calls.map(call => call[0])).toEqual([17, 17])
})

test('stale412 refreshes list without retry; next confirmation must load new detail', async () => {
  api.remove.mockRejectedValueOnce(Object.assign(new Error('stale'), { status: 412 }))
  mount(); fireEvent.click(await screen.findByRole('button', { name: 'Delete recording 17' })); fireEvent.click(await screen.findByRole('button', { name: 'Confirm deletion' }))
  await screen.findByText(/recording changed/); expect(api.remove).toHaveBeenCalledTimes(1); expect(screen.queryByRole('button', { name: 'Retry deletion' })).not.toBeInTheDocument()
  api.detail.mockResolvedValueOnce({ row, etag: '"new-authorized-nonce"' }); fireEvent.click(screen.getByRole('button', { name: 'Delete recording 17' })); fireEvent.click(await screen.findByRole('button', { name: 'Confirm deletion' }))
  await waitFor(() => expect(api.remove).toHaveBeenLastCalledWith(17, '"new-authorized-nonce"', expect.any(AbortSignal)))
})
test('ambiguous failure keeps original token for explicit retry', async () => {
  api.remove.mockRejectedValueOnce(new Error('lost response'))
  mount(); fireEvent.click(await screen.findByRole('button', { name: 'Delete recording 17' })); fireEvent.click(await screen.findByRole('button', { name: 'Confirm deletion' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Retry deletion' })); await waitFor(() => expect(api.remove).toHaveBeenCalledTimes(2))
  expect(api.remove.mock.calls.map(call => call[1])).toEqual(['"exact-authorized-nonce"', '"exact-authorized-nonce"'])
})
test('cache-only account switch removes old rows/player/modal and aborts old pending detail', async () => {
  let finish!: (value: any) => void; api.detail.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const { client } = mount(); fireEvent.click(await screen.findByRole('button', { name: 'Play recording 17' })); expect(screen.getByLabelText('Recording player')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Delete recording 17' })); const signal = api.detail.mock.calls[0][1]
  api.list.mockResolvedValue({ timelapses: [], total: 0 }); client.setQueryData(['auth', 'me'], { ...user, id: 4, username: 'Other user' })
  await waitFor(() => expect(screen.queryByLabelText('Recording player')).not.toBeInTheDocument()); await waitFor(() => expect(signal.aborted).toBe(true))
  await act(async () => finish({ row, etag: '"old"' })); expect(screen.queryByRole('button', { name: 'Confirm deletion' })).not.toBeInTheDocument(); expect(api.remove).not.toHaveBeenCalled()
  await waitFor(() => expect(screen.queryByText('Recording 17: ready, 3 frames')).not.toBeInTheDocument())
})
test('viewer cannot delete and a refused playback offers a retry', async () => {
  const { container } = mount({ ...user, role: 'viewer' })
  fireEvent.click(await screen.findByRole('button', { name: 'Play recording 17' }))
  expect(screen.queryByRole('button', { name: 'Delete recording 17' })).not.toBeInTheDocument()
  const first = container.querySelector('video')!
  await act(async () => { fireEvent.error(first) })
  const restarted = container.querySelector('video')!
  expect(restarted).not.toBe(first)
  expect(restarted).toHaveAttribute('src', first.getAttribute('src'))
  expect(screen.queryByRole('alert')).toBeNull()

  fireEvent.error(restarted)
  expect(await screen.findByRole('alert')).toHaveTextContent('Could not play this recording')
  expect(container.querySelector('video')).toBe(restarted)
  fireEvent.click(screen.getByRole('button', { name: 'Retry playback' }))
  const retry = container.querySelector('video')!
  expect(retry).not.toBe(restarted)
  expect(screen.queryByRole('alert')).toBeNull()
  await act(async () => { fireEvent.error(retry) })
  expect(container.querySelector('video')).not.toBe(retry)
  expect(container.querySelector('video')).toBeInTheDocument()
  expect(screen.queryByRole('alert')).toBeNull()
  expect(api.check).toHaveBeenCalledTimes(3)
})
test('a busy recording shows the check error without restarting playback', async () => {
  const message = 'This recording is busy right now. Try again in a moment.'
  api.check.mockRejectedValueOnce(new Error(message))
  const { container } = mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Play recording 17' }))
  const video = container.querySelector('video')!
  fireEvent.error(video)
  expect(await screen.findByRole('alert')).toHaveTextContent(message)
  expect(container.querySelector('video')).toBe(video)
})
test.each(['close', 'replace', 'switch owner', 'unmount'])('%s aborts a pending playback check and ignores late success', async action => {
  let finish!: () => void
  api.check.mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve }))
  const { client, container, unmount } = mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Play recording 17' }))
  const video = container.querySelector('video')!
  fireEvent.error(video)
  const signal = api.check.mock.calls[0][1]
  expect(signal.aborted).toBe(false)
  if (action === 'close') fireEvent.click(screen.getByRole('button', { name: 'Close player' }))
  if (action === 'replace') fireEvent.click(screen.getByRole('button', { name: 'Retry playback' }))
  if (action === 'switch owner') client.setQueryData(['auth', 'me'], { ...user, id: 4 })
  if (action === 'unmount') unmount()
  await waitFor(() => expect(signal.aborted).toBe(true))
  const replacement = container.querySelector('video')
  if (action === 'replace') expect(replacement).toBeInTheDocument()
  else expect(replacement).toBeNull()
  await act(async () => finish())
  expect(container.querySelector('video')).toBe(replacement)
  expect(screen.queryByRole('alert')).toBeNull()
})
test('unknown lifetime detail refusal remains visible and never sends deletion', async () => {
  api.detail.mockRejectedValueOnce(new Error('This recording has no verified lifetime precondition. Deletion is unavailable.'))
  mount(); fireEvent.click(await screen.findByRole('button', { name: 'Delete recording 17' })); await screen.findByText(/no verified lifetime precondition/); expect(api.remove).not.toHaveBeenCalled()
})
test('list errors expose manual retry', async () => {
  api.list.mockRejectedValueOnce(new Error('unavailable')); mount(); fireEvent.click(await screen.findByRole('button', { name: 'Retry list' })); await screen.findByRole('button', { name: 'Play recording 17' })
})

test('a download started while a playback check is pending ends that check and still downloads', async () => {
  let finishPlayback!: () => void, finishDownload!: () => void
  api.check.mockImplementationOnce(() => new Promise<void>(resolve => { finishPlayback = resolve }))
    .mockImplementationOnce(() => new Promise<void>(resolve => { finishDownload = resolve }))
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  const { container } = mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Play recording 17' }))
  fireEvent.error(container.querySelector('video')!)
  const playbackSignal = api.check.mock.calls[0][1]
  fireEvent.click(screen.getByRole('button', { name: 'Download recording 17' }))
  expect(playbackSignal.aborted).toBe(true)
  expect(container.querySelector('video')).toBeNull()
  const downloadSignal = api.check.mock.calls[1][1]
  // The playback check answers late, before the download's own check: it must not restart the player or cancel the download.
  await act(async () => finishPlayback())
  expect(container.querySelector('video')).toBeNull()
  expect(downloadSignal.aborted).toBe(false)
  await act(async () => finishDownload())
  expect(click).toHaveBeenCalledTimes(1)
  expect(screen.queryByRole('alert')).toBeNull()
  click.mockRestore()
})
test('download admission errors are visible and never initiate a download', async () => {
  api.check.mockRejectedValueOnce(new Error('Media unavailable (503). Historical recordings without verified lifetime provenance are refused.'))
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  mount(); fireEvent.click(await screen.findByRole('button', { name: 'Download recording 17' })); await screen.findByText(/Media unavailable/)
  expect(click).not.toHaveBeenCalled(); click.mockRestore()
})
test('cache-only owner switch aborts download preflight and ignores old success', async () => {
  let finish!: () => void; api.check.mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve }))
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  const { client } = mount(); fireEvent.click(await screen.findByRole('button', { name: 'Download recording 17' }))
  const signal = api.check.mock.calls[0][1]; api.list.mockResolvedValue({ timelapses: [], total: 0 }); client.setQueryData(['auth', 'me'], { ...user, id: 4 })
  await waitFor(() => expect(signal.aborted).toBe(true)); await act(async () => finish()); expect(click).not.toHaveBeenCalled(); click.mockRestore()
})
test('old detail failure after cancelling into playback cannot overwrite new selection', async () => {
  let fail!: (err: Error) => void; api.detail.mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject }))
  mount(); fireEvent.click(await screen.findByRole('button', { name: 'Delete recording 17' })); fireEvent.click(screen.getByRole('button', { name: 'Play recording 17' }))
  await act(async () => fail(new Error('old detail error'))); expect(screen.getByLabelText('Recording player')).toBeInTheDocument(); expect(screen.queryByText('old detail error')).not.toBeInTheDocument()
})

test('real page close/reopen after committed lost ACK cannot bypass reload and never resubmits automatically', async () => {
  let operation = ''
  api.edit.mockImplementationOnce(async (_id, _kind, _body, _etag, id) => {
    operation = id
    api.detail.mockResolvedValue({ row: { ...row, duration_seconds: .1 }, etag: '"committed-new-version"' })
    throw new Error('lost ACK after committed edit')
  })
  api.receipt.mockImplementation(async () => ({ operation_id: operation, phase: 'complete', result_tid: 17, result_nonce: 'committed-new-version', frame_count: 3, duration_seconds: .1, playback_available: true }))
  mount(); fireEvent.click(await screen.findByRole('button', { name: 'Edit recording 17' }))
  await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm trim' })).toBeEnabled())
  fireEvent.change(screen.getByLabelText('End seconds (exclusive)'), { target: { value: '.1' } })
  fireEvent.click(screen.getByRole('button', { name: 'Confirm trim' })); await screen.findByText(/no automatic retry/)
  fireEvent.click(screen.getByRole('button', { name: 'Close editor' }))
  fireEvent.click(screen.getByRole('button', { name: 'Edit recording 17' }))
  await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm trim' })).toBeDisabled())
  expect(api.edit).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('button', { name: 'Reload and review' }))
  await screen.findByText(/Edit completed/); await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm trim' })).toBeEnabled())
  expect(api.edit).toHaveBeenCalledTimes(1)
  expect(api.receipt).toHaveBeenCalledWith(17, operation, expect.any(AbortSignal))
})


test.each(['classic', 'foundry'])('restart re-check in %s uses session API, displays results and pages only on click', async theme => {
  document.documentElement.dataset.theme = theme
  api.recheck.mockResolvedValueOnce({ results: [{ timelapse_id: 17, status: 're-admitted', changed: true }, { timelapse_id: 18, status: 'refused', reason: 'digest_mismatch' }], next_after_id: 100 })
  api.recheck.mockResolvedValueOnce({ results: [{ timelapse_id: 101, status: 're-admitted', changed: false }], next_after_id: null })
  mount({ ...user, group_id: null })
  const button = await screen.findByRole('button', { name: 'Re-check videos after a restart' })
  expect(screen.getByText(/up to 100 ready recordings per click/)).toBeInTheDocument()
  expect(api.recheck).not.toHaveBeenCalled()
  fireEvent.click(button); fireEvent.click(button)
  await screen.findByText('Recording 17: Re-admitted')
  expect(screen.getByText('Recording 18: Refused — digest_mismatch')).toBeInTheDocument()
  expect(api.recheck).toHaveBeenCalledTimes(1)
  expect(api.recheck).toHaveBeenCalledWith({ all_ready: true }, 0, expect.any(AbortSignal))
  fireEvent.click(screen.getByRole('button', { name: 'Re-check next 100 videos' }))
  await screen.findByText('Recording 101: Re-admitted (already verified)')
  expect(api.recheck).toHaveBeenLastCalledWith({ all_ready: true }, 100, expect.any(AbortSignal))
  expect(screen.queryByRole('button', { name: 'Re-check next 100 videos' })).not.toBeInTheDocument()
  delete document.documentElement.dataset.theme
})

test.each([{ ...user, role: 'viewer', group_id: null }, { ...user, role: 'operator', group_id: null }, user])('restart re-check is hidden for non-superadmins: %j', async principal => {
  mount(principal); await screen.findByRole('button', { name: 'Play recording 17' })
  expect(screen.queryByRole('button', { name: 'Re-check videos after a restart' })).not.toBeInTheDocument()
  expect(api.recheck).not.toHaveBeenCalled()
})

test('restart re-check failure stays visible and never retries automatically', async () => {
  api.recheck.mockRejectedValueOnce(new Error('Re-check refused (403)'))
  mount({ ...user, group_id: null }); fireEvent.click(await screen.findByRole('button', { name: 'Re-check videos after a restart' }))
  await screen.findByText(/Some videos may already have been re-admitted/)
  expect(api.recheck).toHaveBeenCalledTimes(1)
  expect(screen.getByRole('button', { name: 'Re-check videos after a restart' })).toBeEnabled()
})

test('account switch aborts restart re-check and hides late results', async () => {
  let finish!: (value: any) => void
  api.recheck.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const { client } = mount({ ...user, group_id: null })
  fireEvent.click(await screen.findByRole('button', { name: 'Re-check videos after a restart' }))
  const signal = api.recheck.mock.calls[0][2]
  client.setQueryData(['auth', 'me'], { ...user, id: 4, username: 'Other admin', group_id: null })
  await waitFor(() => expect(signal.aborted).toBe(true))
  await act(async () => finish({ results: [{ timelapse_id: 17, status: 're-admitted', changed: true }], next_after_id: null }))
  expect(screen.queryByText('Recording 17: Re-admitted')).not.toBeInTheDocument()
})

test('restart re-check reports an empty ready page', async () => {
  api.recheck.mockResolvedValueOnce({ results: [], next_after_id: null })
  mount({ ...user, group_id: null }); fireEvent.click(await screen.findByRole('button', { name: 'Re-check videos after a restart' }))
  await screen.findByText('No ready recordings to re-check.')
})


test('failed recordings offer deletion and a conflict requires a new confirmation for release', async () => {
  const failed = { ...row, status: 'failed' }
  const attention = { ...failed, needs_attention: true, attention_reason: 'Some files are missing or have changed.' }
  api.list.mockResolvedValueOnce({ timelapses: [failed], total: 1 }).mockResolvedValue({ timelapses: [attention], total: 1 })
  api.detail.mockResolvedValueOnce({ row: failed, etag: '"first"' }).mockResolvedValue({
    row: { ...attention, leftovers: [{ relative_path: 'frames_test/frame_000001.jpg', reason: 'missing' }] }, etag: '"second"',
  })
  api.remove.mockRejectedValueOnce(Object.assign(new Error('changed'), { status: 409 }))
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Delete recording 17' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Confirm deletion' }))
  expect(await screen.findByText('Needs attention.')).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Retry deletion' })).toBeNull()
  fireEvent.click(await screen.findByRole('button', { name: 'Release recording 17' }))
  expect(await screen.findByText('frames_test/frame_000001.jpg (missing)')).toBeVisible()
  expect(api.release).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Confirm release' }))
  await waitFor(() => expect(api.release).toHaveBeenCalledWith(17, '"second"', expect.any(AbortSignal)))
})

test.each([
  ['a new recording with the same number', { created_at: '2026-12-01T00:00:00Z' }],
  ['a recording released or repaired meanwhile', {}],
])('an old list never offers to remove %s', async (_, change) => {
  api.list.mockResolvedValue({ timelapses: [{ ...row, needs_attention: true, attention_reason: 'A frame is missing.' }], total: 1 })
  api.detail.mockResolvedValue({ row: { ...row, ...change }, etag: '"second"' })
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Release recording 17' }))
  expect(await screen.findByText(/The recording changed/)).toBeVisible()
  expect(screen.queryByRole('button', { name: /Confirm/ })).toBeNull()
  expect(api.remove).not.toHaveBeenCalled()
})

test('operators see why a recording needs attention without a release action', async () => {
  api.list.mockResolvedValue({ timelapses: [{ ...row, needs_attention: true, attention_reason: 'A frame is missing.' }], total: 1 })
  mount({ ...user, role: 'operator' })
  expect(await screen.findByText(/A frame is missing/)).toBeVisible()
  expect(screen.queryByRole('button', { name: /Release recording/ })).toBeNull()
})

test('shows the verification date only on archived recordings', async () => {
  api.list.mockResolvedValue({ timelapses: [row, { ...row, id: 18, archived_at: '2026-11-15T12:00:00Z' }], total: 2 })
  mount()
  expect(await screen.findByText(/Copied to archive.*2026/)).toBeInTheDocument()
})

test.each(['operator', 'viewer'])('archive-only recording for %s', async role => {
  api.list.mockResolvedValue({ timelapses: [{ ...row, original: 'removed', archive_version: 'exact',
    archived_at: '2026-12-17T00:00:00Z' }], total: 1 })
  mount({ ...user, role })
  await screen.findByText(/In archive only/)
  const bringBack = screen.queryByRole('button', { name: 'Bring back from archive' })
  if (role === 'viewer') return expect(bringBack).toBeNull()
  expect(screen.getByRole('button', { name: /Edit recording/ })).toBeDisabled()
  expect(screen.getByText(/Bring this recording back/)).toBeInTheDocument()
  fireEvent.click(bringBack!)
  expect(api.restore).toHaveBeenCalledWith(17, '"exact"', expect.any(AbortSignal))
})

test.each(['present', 'removed'])('checks playback failure and refreshes a cached %s row', async original => {
  api.list.mockResolvedValue({ timelapses: [{ ...row, original, archive_version: 'exact' }], total: 1 })
  api.check.mockRejectedValueOnce(new Error('The archive folder is offline.'))
  const { container } = mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Play recording 17' }))
  const video = container.querySelector('video')!
  expect(video.getAttribute('src')).toBe('/api/timelapses/17/stream' + (original === 'present' ? '' : '?version=%22exact%22'))
  fireEvent.error(video)
  expect(await screen.findByRole('alert')).toHaveTextContent('archive folder is offline')
  expect(api.check).toHaveBeenCalledWith(17, expect.any(AbortSignal), original === 'present' ? undefined : '"exact"')
  await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2))
})

test.each(['removing', 'restoring'])('shows progress for %s', async original => {
  api.list.mockResolvedValue({ timelapses: [{ ...row, original, archive_version: 'exact',
    archive_reason: 'There is not enough space.' }], total: 1 })
  mount()
  expect(await screen.findByText(original === 'removing' ? /Freeing space/ : /Bringing this recording back/)).toBeInTheDocument()
  if (original === 'restoring') expect(screen.getByText(/not enough space/)).toHaveTextContent(/try again/i)
  expect(screen.getByRole('button', { name: /Edit recording/ })).toBeDisabled()
  expect(screen.queryByRole('button', { name: /Bring back from archive/ })).toBeNull()
})

test.each([200, 409])('confirming a moved folder requires explicit permission and handles HTTP %i', async status => {
  const folder = { timelapse_id: 17, folder: '/data/timelapses', version: 'a'.repeat(64) }
  api.recheck.mockResolvedValueOnce({ results: [{ timelapse_id: 17, status: 'refused', reason: 'root_changed' }],
    folders: [folder], next_after_id: null })
  const fetch = vi.fn().mockResolvedValue(Response.json(status === 200 ? { confirmed: true }
    : { detail: 'Someone already confirmed this folder. Reload the page.' }, { status }))
  vi.stubGlobal('fetch', fetch)
  try {
    mount({ ...user, group_id: null })
    fireEvent.click(await screen.findByText('Re-check videos after a restart'))
    const confirm = await screen.findByRole('button', { name: 'Confirm moved folder' })
    expect(confirm).toBeDisabled()
    const check = screen.getByRole('checkbox', { name: /I moved or restored \/data\/timelapses for recording 17.*automatic cleanup/ })
    fireEvent.click(check)
    expect(fetch).not.toHaveBeenCalled()
    fireEvent.click(confirm)
    await screen.findByText(status === 200 ? /Folder confirmed/ : /Someone already confirmed this folder. Reload/)
    expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/timelapses/confirm-folder', expect.objectContaining({
      method: 'POST', credentials: 'include', body: JSON.stringify({ timelapse_id: 17, version: folder.version }),
    }))
    if (status === 409) expect(confirm).toBeDisabled()
    else expect(confirm).not.toBeInTheDocument()
  } finally { vi.unstubAllGlobals() }
})

test.each(['admin', 'operator'])('only an eligible failed recording offers Retry video for %s and refreshes after admission', async role => {
  const failed = { ...row, status: 'failed', can_retry_video: true }
  api.list.mockResolvedValue({ timelapses: [failed, { ...failed, id: 18, can_retry_video: false },
    { ...failed, id: 19, status: 'ready' }], total: 3 })
  let finish!: (response: Response) => void
  const fetch = vi.fn(() => new Promise<Response>(resolve => { finish = resolve }))
  vi.stubGlobal('fetch', fetch)
  mount({ ...user, role })
  const retry = await screen.findByRole('button', { name: 'Retry video' })
  expect(retry.closest('article')).toHaveTextContent('Recording 17')
  fireEvent.click(retry)
  expect(retry).toBeDisabled()
  expect(fetch).toHaveBeenCalledWith('/api/timelapses/17/retry-video', expect.objectContaining({ method: 'POST', credentials: 'include' }))
  const queued = { ...failed, status: 'capturing', can_retry_video: false }
  api.list.mockResolvedValue({ timelapses: [queued], total: 1 })
  finish(Response.json(queued, { status: 202 }))
  expect(await screen.findByText(/Recording 17: capturing/)).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Retry video' })).toBeNull()
  expect(fetch).toHaveBeenCalledTimes(1)
})

test.each([
  ['busy', 'This recording is busy. Try again in a few minutes.'],
  ['not_retryable', 'This video cannot be retried.'],
])('explains a %s video retry refusal and hides the action without permission', async (detail, message) => {
  api.list.mockResolvedValue({ timelapses: [{ ...row, status: 'failed', can_retry_video: true }], total: 1 })
  const error = vi.spyOn(toast, 'error').mockReturnValue('toast')
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ detail }, { status: 409 })))
  const { client } = mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Retry video' }))
  await waitFor(() => expect(error).toHaveBeenCalledWith(message))
  act(() => { client.setQueryData(['auth', 'me'], { ...user, role: 'viewer' }) })
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Retry video' })).toBeNull())
  expect(await screen.findByRole('article')).toHaveTextContent('Recording 17')
  api.allowed = false
  act(() => { client.setQueryData(['auth', 'me'], user) })
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Delete recording 17' })).toBeNull())
  expect(screen.queryByRole('button', { name: 'Retry video' })).toBeNull()
})
