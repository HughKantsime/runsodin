import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { printers } from '../../api'
import { printers as requests } from '../../api/printers'
import { fetchAPI } from '../../api/client'
import PowerBlockerCard from './PowerBlockerCard'

vi.mock('../../api', () => ({ printers: {
  powerBlockers: vi.fn(), blockedPlugState: vi.fn(), attestPower: vi.fn(),
  dispatchRecovery: vi.fn().mockResolvedValue({ state: 'no_retained_claim' }),
} }))
vi.mock('../../api/client', () => ({ fetchAPI: vi.fn() }))
vi.mock('../../permissions', () => ({ canDo: () => false }))

const item = {
  redacted: false as const, operation: 'a', command: 'OFF' as const, automatic: true, seconds_remaining: 0,
  command_started_at: '2026-12-14T14:02:00Z', revision: 2,
  can_attest: true, blocks_dispatch: true,
}
function mount() {
  const client = new QueryClient()
  render(<QueryClientProvider client={client}><PowerBlockerCard printerId={7} /></QueryClientProvider>)
  return client
}
afterEach(() => { cleanup(); onlineManager.setOnline(true); vi.clearAllMocks(); vi.unstubAllGlobals() })

it('warns about delayed commands, requires the exact phrase and clears just one block', async () => {
  vi.mocked(printers.powerBlockers).mockResolvedValueOnce([item, { redacted: true, reason: 'other_organisation' }])
    .mockResolvedValue([{ redacted: true, reason: 'other_organisation' }])
  vi.mocked(printers.blockedPlugState).mockResolvedValue({ state: 'unreadable' })
  vi.mocked(printers.attestPower).mockResolvedValue({ status: 'cleared' })
  mount()
  expect(await screen.findByText(/ODIN may have sent Power OFF/i)).toBeInTheDocument()
  expect(await screen.findByText(/could not read the plug/)).toBeInTheDocument()
  expect(screen.queryByText(/This ODIN server/)).toBeNull()
  expect(screen.queryByText(/nothing to recover/i)).toBeNull()
  fireEvent.click(screen.getByText('Clear this block'))
  expect(screen.getByText(/A delayed copy/)).toBeInTheDocument()
  expect(screen.getByText(/I restarted every ODIN server/)).toBeInTheDocument()
  const confirm = screen.getByRole('button', { name: 'Confirm and clear' })
  const input = screen.getByRole('textbox')
  fireEvent.change(input, { target: { value: 'checked' } })
  expect(confirm).toBeDisabled()
  fireEvent.change(input, { target: { value: 'CHECKED' } })
  fireEvent.click(confirm)
  expect(await screen.findByText(/Block cleared/)).toBeInTheDocument()
  expect(printers.attestPower).toHaveBeenCalledWith(7, 'a', 2, 'CHECKED')
  expect(screen.getByText(/another organisation/)).toBeInTheDocument()
})
it('shows the wait and prevents read or clear for non-administrators', async () => {
  vi.mocked(printers.powerBlockers).mockResolvedValue([{ ...item, can_attest: false, seconds_remaining: 200 }])
  mount()
  expect(await screen.findByText(/Ask an administrator/)).toBeInTheDocument()
  expect(screen.getByText(/Wait 3 min 20 s/)).toBeInTheDocument()
  expect(screen.queryByText('Clear this block')).toBeNull()
  expect(printers.blockedPlugState).not.toHaveBeenCalled()
})
it('offers no confirmation on phones', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: true }))
  vi.mocked(printers.powerBlockers).mockResolvedValue([item])
  vi.mocked(printers.blockedPlugState).mockResolvedValue({ state: 'on' })
  mount()
  expect(await screen.findByText(/on a computer/)).toBeInTheDocument()
  expect(screen.queryByText('Clear this block')).toBeNull()
})

const second = { ...item, operation: 'b', revision: 3 }
const key = ['power-blockers', 7]

async function open() {
  vi.mocked(printers.powerBlockers).mockResolvedValue([item, second])
  vi.mocked(printers.blockedPlugState).mockResolvedValue({ state: 'on' })
  const client = mount()
  const button = (await screen.findAllByText('Clear this block'))[0]
  button.focus()
  fireEvent.click(button)
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'CHECKED' } })
  return client
}

it('keeps the submitted operation, revision and phrase when an offline request resumes', async () => {
  const client = await open()
  vi.mocked(printers.attestPower).mockResolvedValue({ status: 'cleared' })
  onlineManager.setOnline(false)
  fireEvent.click(screen.getByText('Confirm and clear'))
  await waitFor(() => expect(client.getMutationCache().getAll()[0].state.isPaused).toBe(true))
  client.setQueryData(key, [second])
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  await act(async () => {}) // Let the old selection clear before the next click.
  fireEvent.click(screen.getByText('Clear this block'))
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'CH' } })
  onlineManager.setOnline(true)
  await waitFor(() => expect(printers.attestPower).toHaveBeenCalledWith(7, 'a', 2, 'CHECKED'))
  await waitFor(() => expect(client.isMutating()).toBe(0))
  expect(screen.getByRole('textbox')).toHaveValue('CH')
})

it('dates the reading and reads again on request and on opening the dialog', async () => {
  vi.mocked(printers.powerBlockers).mockResolvedValue([item])
  vi.mocked(printers.blockedPlugState).mockResolvedValueOnce({ state: 'on' })
    .mockResolvedValueOnce({ state: 'off' }).mockResolvedValue({ state: 'on' })
  mount()
  await screen.findByText(/plug reports ON/)
  expect(screen.queryByText(/right now/)).toBeNull()
  expect(screen.getByText(/read at \d\d:\d\d/i)).toBeInTheDocument()
  fireEvent.click(screen.getByText('Read again'))
  await screen.findByText(/plug reports OFF/)
  fireEvent.click(screen.getByText('Clear this block'))
  expect(await within(screen.getByRole('dialog')).findByText(/plug reports ON/)).toBeInTheDocument()
  expect(printers.blockedPlugState).toHaveBeenCalledTimes(3)
})

it.each(['ready', 'replaced'])('removes a server wait when the row is %s', async change => {
  const client = await open()
  const waiting = { ...item, seconds_remaining: 217, wait_message: 'This server is still waiting.' }
  vi.mocked(printers.powerBlockers).mockResolvedValue([waiting])
  vi.mocked(printers.attestPower).mockRejectedValueOnce(Object.assign(new Error('Wait a little longer.'), {
    status: 409, detail: { code: 'too_young', seconds_remaining: 217, message: waiting.wait_message },
  }))
  fireEvent.click(screen.getByText('Confirm and clear'))
  const wait = await screen.findByText(/Wait 3 min 37 s/)
  expect(wait).toHaveTextContent(waiting.wait_message)
  await waitFor(() => expect(wait).toHaveFocus())
  client.setQueryData(key, [change === 'ready' ? item : second])
  await waitFor(() => expect(screen.queryByText(/Wait 3 min/)).toBeNull())
  expect(screen.queryByText(/Wait a little longer/)).toBeNull()
  expect(screen.getByText('Clear this block')).toBeEnabled()
})

it('shows one server refusal without a countdown until the next wait arrives', async () => {
  const client = await open()
  const message = 'ODIN cannot measure the wait on this server.'
  vi.mocked(printers.powerBlockers).mockResolvedValue([{ ...item, seconds_remaining: null, wait_message: message }])
  vi.mocked(printers.attestPower).mockRejectedValueOnce(Object.assign(new Error(message), {
    status: 409, detail: { code: 'clock_unavailable', message },
  }))
  fireEvent.click(screen.getByText('Confirm and clear'))
  await waitFor(() => expect(client.isMutating()).toBe(0))
  expect(await screen.findByText(message)).toHaveFocus()
  expect(screen.queryByText(/Wait .* min/)).toBeNull()
  expect(screen.getByText('Clear this block')).toBeDisabled()
  client.setQueryData(key, [{ ...item, seconds_remaining: 47 }])
  expect(await screen.findByText(/Wait 0 min 47 s/)).toBeInTheDocument()
  expect(screen.queryByText(message)).toBeNull()
  client.setQueryData(key, [{ ...item, seconds_remaining: 300 }])
  expect(await screen.findByText(/Wait 5 min 0 s/)).toBeInTheDocument()
})

it('moves focus to the result when the refetch removes the confirmed block', async () => {
  await open()
  vi.mocked(printers.powerBlockers).mockResolvedValue([second])
  vi.mocked(printers.attestPower).mockResolvedValue({ status: 'cleared' })
  fireEvent.click(screen.getByText('Confirm and clear'))
  const result = await screen.findByText(/Block cleared/)
  await waitFor(() => expect(screen.getAllByText('Clear this block')).toHaveLength(1))
  expect(result).toHaveFocus()
})

it.each(['wait', 'phone', 'revision'])('discards the dialog and phrase on a change to %s', async change => {
  const listeners = new Set<() => void>()
  const media = { matches: false, addEventListener: (_: string, handler: () => void) => listeners.add(handler),
    removeEventListener: (_: string, handler: () => void) => listeners.delete(handler) }
  vi.stubGlobal('matchMedia', () => media)
  const client = await open()
  const resize = (phone: boolean) => act(() => { media.matches = phone; listeners.forEach(fn => fn()) })
  if (change === 'phone') resize(true)
  else client.setQueryData(key, [change === 'wait' ? { ...item, seconds_remaining: 10 } : { ...item, revision: 4 }])
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  if (change === 'phone') resize(false)
  else client.setQueryData(key, [item])
  const button = (await screen.findAllByRole('button', { name: 'Clear this block' }))[0]
  await waitFor(() => expect(button).toBeEnabled())
  expect(screen.queryByRole('dialog')).toBeNull()
  fireEvent.click(button)
  expect(screen.getByRole('textbox')).toHaveValue('')
})

it('ignores Escape and disables Cancel during confirmation', async () => {
  await open()
  let finish!: () => void
  vi.mocked(printers.attestPower).mockImplementationOnce(() => new Promise(resolve => {
    finish = () => resolve({ status: 'cleared' })
  }))
  fireEvent.click(screen.getByText('Confirm and clear'))
  await waitFor(() => expect(printers.attestPower).toHaveBeenCalled())
  try {
    expect(screen.getByText('Cancel')).toBeDisabled()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.getByRole('textbox')).toHaveValue('CHECKED')
  } finally { finish() }
})

it('encodes both operation paths and submits the listed revision', async () => {
  await requests.blockedPlugState(7, 'a/b?#')
  await requests.attestPower(7, 'a/b?#', 2, 'CHECKED')
  expect(fetchAPI).toHaveBeenCalledWith('/printers/7/plug/blockers/a%2Fb%3F%23/plug-state', { quiet: true })
  expect(fetchAPI).toHaveBeenCalledWith('/printers/7/plug/blockers/a%2Fb%3F%23/attest', expect.objectContaining({
    body: JSON.stringify({ confirm: 'CHECKED', revision: 2 }),
  }))
})
