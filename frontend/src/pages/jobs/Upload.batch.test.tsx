import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import Upload from './Upload'

const api = vi.hoisted(() => ({ schedule: vi.fn(), update: vi.fn() }))
vi.mock('../../api', () => ({ models: api, printFiles: {}, printers: {}, getApprovalSetting: vi.fn() }))
vi.mock('../../permissions', () => ({ getCurrentUser: () => ({ role: 'operator' }), canDo: () => true }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: () => false }) }))

const requests: RequestStub[] = []
class RequestStub extends EventTarget {
  upload = new EventTarget()
  withCredentials = false
  status = 0
  responseText = ''
  open = vi.fn()
  abort = vi.fn(() => this.dispatchEvent(new Event('abort')))
  getResponseHeader = vi.fn((_name: string): string | null => null)
  body: FormData
  send(body: FormData) { this.body = body; requests.push(this) }
  async reply(status = 200, data = {}, retryAfter?: string) {
    this.status = status
    this.responseText = JSON.stringify(data)
    this.getResponseHeader.mockImplementation(name => name.toLowerCase() === 'retry-after' ? retryAfter ?? null : null)
    await act(async () => { this.dispatchEvent(new Event('load')) })
  }
}

function Location() { return <span data-testid="location">{useLocation().pathname}</span> }
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false }, mutations: { retry: false } } })
  client.setQueryData(['printers'], [{ id: 7, name: 'Printer', is_active: true }])
  const view = render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/upload']}>
    <Upload /><Location />
  </MemoryRouter></QueryClientProvider>)
  const input = view.container.querySelector<HTMLInputElement>('input[type=file]')!
  async function select(names: string[], drop = false) {
    const files = names.map(name => new File(['G28'], name))
    await act(async () => {
      if (drop) fireEvent.drop(input.parentElement!, { dataTransfer: { files } })
      else fireEvent.change(input, { target: { files } })
    })
    return files
  }
  return { ...view, select, input }
}

function checkRequest(index: number, file: File, target?: string) {
  const request = requests[index]
  expect(request.open).toHaveBeenCalledExactlyOnceWith('POST', '/api/print-files/upload')
  expect(request.withCredentials).toBe(true)
  // Server folders are separate imports. Local multipart uploads have no folder field.
  expect([...request.body.keys()]).toEqual(target ? ['file', 'target_printer_id'] : ['file'])
  expect(request.body.get('file')).toBe(file)
  expect(request.body.get('target_printer_id')).toBe(target ?? null)
}
const names = ['a.3mf', 'b.GCODE', 'c.bgcode']
const rows = () => within(screen.getByRole('list')).getAllByRole('listitem')
const button = (name: string) => screen.getByRole('button', { name })

beforeEach(() => {
  vi.stubGlobal('XMLHttpRequest', RequestStub)
  api.update.mockResolvedValue({})
  api.schedule.mockResolvedValue({ status: 'pending' })
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
  requests.length = 0
})

it.each([false, true])('keeps single-file multipart and immediate review (drop %s)', async drop => {
  const { select, input } = mount()
  if (drop) fireEvent.change(screen.getByLabelText('Target printer (optional)'), { target: { value: '7' } })
  const [file] = await select([names[0]], drop)
  checkRequest(0, file, drop ? '7' : undefined)
  await requests[0].reply(200, { id: 1, model_id: 3, filename: file.name })
  expect(await screen.findByRole('button', { name: 'Quick Print' })).toBeEnabled()
  expect(screen.queryByRole('list')).toBeNull()
  expect(input.multiple).toBe(true)
})

it.each([false, true])('sends the entire selection in order with the same printer (drop %s)', async drop => {
  const { select, container } = mount()
  fireEvent.change(screen.getByLabelText('Target printer (optional)'), { target: { value: '7' } })
  const files = await select(names, drop)
  expect(rows()).toHaveLength(3)
  expect(screen.getByText(/Leaving this page/)).toBeVisible()
  const live = container.querySelectorAll('[aria-live="polite"]')
  expect(live).toHaveLength(1)
  expect(rows()[0]).toHaveTextContent('3 bytes')
  for (const [index, file] of files.entries()) {
    expect(requests).toHaveLength(index + 1)
    checkRequest(index, file, '7')
    const xhr = requests[index]
    act(() => { xhr.upload.dispatchEvent(new ProgressEvent('progress', { lengthComputable: true, loaded: 2, total: 5 })) })
    expect(screen.getByRole('progressbar', { name: new RegExp(file.name) })).toHaveAttribute('aria-valuenow', '40')
    expect(live[0]).toHaveTextContent(file.name + ' — Uploading')
    act(() => { xhr.upload.dispatchEvent(new ProgressEvent('progress', { lengthComputable: true, loaded: 999, total: 1000 })) })
    expect(rows()[index]).toHaveTextContent('Uploading')
    act(() => { xhr.upload.dispatchEvent(new Event('load')) })
    expect(live[0]).toHaveTextContent(file.name + ' — Checking')
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(requests).toHaveLength(index + 1)
    await xhr.reply(200, { id: index, filename: file.name, duplicate: index === 0 ? { id: 9 } : null })
    expect(live[0]).toHaveTextContent(file.name + ' — Done')
  }
  expect(within(rows()[0]).getByText('Duplicate')).toBeVisible()
  expect(screen.getByText('3 uploaded, 0 failed, 0 skipped')).toBeVisible()
  expect(api.schedule).not.toHaveBeenCalled()
  fireEvent.click(button('Upload more'))
  expect(container.querySelector('input[type=file]')).toBeEnabled()
})

it('rejects 26 files before sending any, and accepts 25', async () => {
  const { select } = mount()
  const files = Array.from({ length: 26 }, (_, i) => i + '.3mf')
  await select(files, true)
  expect(requests).toHaveLength(0)
  expect(screen.getByRole('alert')).toHaveTextContent('25')
  await select(files.slice(1))
  expect(rows()).toHaveLength(25)
  expect(requests).toHaveLength(1)
})

it('skips unsupported files, shows server failures and continues past non-busy conflicts', async () => {
  const { select } = mount()
  const files = await select(['notes.txt', ...names], true)
  expect(rows()[0]).toHaveTextContent('Not a print file')
  checkRequest(0, files[1])
  await requests[0].reply(409, { detail: 'Name already taken' })
  expect(rows()[1]).toHaveTextContent(/Failed.*Name already taken/)
  checkRequest(1, files[2])
  await act(async () => { requests[1].dispatchEvent(new Event('error')) })
  checkRequest(2, files[3])
  await requests[2].reply()
  expect(screen.getByText('1 uploaded, 2 failed, 1 skipped')).toBeVisible()
})

it('finishes an all-invalid drop without sending anything and lets the keyboard reach Upload more', async () => {
  const user = userEvent.setup()
  const { select, container } = mount()
  const longName = 'notes'.repeat(30) + '.txt'
  await select([longName, 'photo.jpg'], true)
  expect(requests).toHaveLength(0)
  expect(screen.getByText('0 uploaded, 0 failed, 2 skipped')).toBeVisible()
  await user.tab()
  expect(screen.getByTitle(longName)).toHaveFocus()
  await user.tab()
  await user.tab()
  expect(button('Upload more')).toHaveFocus()
  await user.keyboard('{Enter}')
  expect(container.querySelector('input[type=file]')).toBeEnabled()
})

it.each([
  [429, '3MF analysis is busy', '2', 2000],
  [409, 'Another upload is in progress; retry this upload', '3', 3000],
  [429, 'Too many requests', undefined, 5000],
] as const)('waits on %i %s and gives up after five attempts', async (status, detail, header, ms) => {
  vi.useFakeTimers()
  const { select } = mount()
  const files = await select(names.slice(0, 2))
  expect(rows()).toHaveLength(2)
  for (let i = 0; i < 5; i++) {
    checkRequest(i, files[0])
    await requests[i].reply(status, header ? { detail } : { error: detail }, header)
    if (i < 4) {
      await act(() => vi.advanceTimersByTimeAsync(ms - 1))
      expect(requests).toHaveLength(i + 1)
      await act(() => vi.advanceTimersByTimeAsync(1))
    }
  }
  expect(rows()[0]).toHaveTextContent(detail)
  checkRequest(5, files[1])
  await requests[5].reply()
  expect(screen.getByText('1 uploaded, 1 failed, 0 skipped')).toBeVisible()
})

it('resumes after a dated Retry-After, then sends the next file only after success', async () => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
  const { select } = mount()
  const files = await select(names.slice(0, 2))
  await requests[0].reply(429, { detail: 'Busy' }, 'Thu, 01 Jan 2026 00:00:04 GMT')
  await act(() => vi.advanceTimersByTimeAsync(3999))
  expect(requests).toHaveLength(1)
  await act(() => vi.advanceTimersByTimeAsync(1))
  expect(requests).toHaveLength(2)
  checkRequest(1, files[0])
  await requests[1].reply()
  checkRequest(2, files[1])
  await requests[2].reply()
  expect(screen.getByText('2 uploaded, 0 failed, 0 skipped')).toBeVisible()
})

it('stops after the current file and counts the remaining files as skipped', async () => {
  const { select } = mount()
  await select(names)
  fireEvent.click(button('Stop'))
  expect(requests[0].abort).not.toHaveBeenCalled()
  await requests[0].reply()
  expect(requests).toHaveLength(1)
  expect(screen.getByText('1 uploaded, 0 failed, 2 skipped')).toBeVisible()
  expect(rows()[2]).toHaveTextContent('Skipped')
})

it('removes only the chosen waiting row even with matching filenames', async () => {
  const { select } = mount()
  const files = await select([names[0], names[1], names[1]])
  fireEvent.click(within(rows()[1]).getByRole('button', { name: /Remove/ }))
  expect(rows()).toHaveLength(2)
  await requests[0].reply()
  checkRequest(1, files[2])
  await requests[1].reply()
  expect(screen.getByText('2 uploaded, 0 failed, 0 skipped')).toBeVisible()
})

it('reviews one result at a time and preserves edits, queue status and the list on return', async () => {
  const { select } = mount()
  await select(names.slice(0, 2))
  expect(rows()).toHaveLength(2)
  await requests[0].reply(200, { id: 2, filename: names[0], model_id: 42, is_new_model: true, quantity_per_bed: 2,
    objects: [{ name: 'Left', checked: true }, { name: 'Right', checked: true }] })
  await requests[1].reply(400, { detail: 'Unreadable file' })
  const review = () => fireEvent.click(within(rows()[0]).getByRole('button', { name: /Review/ }))
  review()
  expect(screen.getByRole('heading', { name: names[0] })).toBeVisible()
  expect(button('Schedule Now')).toBeEnabled()
  fireEvent.click(screen.getByLabelText('Left'))
  fireEvent.click(button('Quick Print'))
  expect(await screen.findByRole('button', { name: 'Queued!' })).toBeDisabled()
  fireEvent.click(button('Back to uploads'))
  expect(api.update).toHaveBeenCalledWith(42, { quantity_per_bed: 1 })
  expect(rows()[1]).toHaveTextContent('Unreadable file')
  review()
  expect(screen.getByLabelText('Left')).not.toBeChecked()
  expect(button('Queued!')).toBeDisabled()
  fireEvent.click(button('Back to uploads'))
  fireEvent.click(button('View in Library'))
  expect(screen.getByTestId('location')).toHaveTextContent('/models')
})

it.each([false, true])('leaving ends the batch, including a retry delay (%s)', async retry => {
  vi.useFakeTimers()
  const { select, unmount } = mount()
  await select(names)
  expect(rows()).toHaveLength(3)
  if (retry) await requests[0].reply(429, { detail: 'Busy' })
  unmount()
  if (!retry) expect(requests[0].abort).toHaveBeenCalledOnce()
  await vi.advanceTimersByTimeAsync(10000)
  expect(requests).toHaveLength(1)
})
