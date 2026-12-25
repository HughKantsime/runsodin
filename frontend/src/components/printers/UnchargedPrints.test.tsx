import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import toast, { Toaster } from 'react-hot-toast'
import FilamentSlotEditor from './FilamentSlotEditor'

vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'operator' }) }))

const observed = 'a'.repeat(32)
const slot = { id: 1, slot_number: 2, material_type: 'PLA', assigned_spool_id: null, color_hex: null,
  remaining: null, spool_confirmed: false, observed_state: observed }
const spool = { id: 18, filament_brand: 'Example', filament_name: 'Silk', filament_material: 'PLA',
  filament_color_hex: 'abcdef', remaining_weight_g: 820, initial_weight_g: 1000 }
const path = '/api/printers/4/slots/2/'
const conflict = 'The tray changed. Nothing was assigned or charged.'
const assign = path + 'assign?spool_id=18&confirmed=true'
const chargeRequest = assign + '&charge_earlier_state=' + observed

afterEach(() => {
  cleanup()
  toast.remove()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  document.documentElement.dataset.themeFamily = 'classic'
})

function setup(count: number, grams: number | null, {
  sealed = false, stale = false, charged = count, offered = count, current = observed, pauseAt = '',
  initial = {} as { assigned_spool_id?: number | null; observed_state?: string },
} = {}) {
  let resume!: () => void
  const requests = vi.spyOn(globalThis, 'fetch').mockImplementation(async url => {
    if (url === pauseAt) await new Promise<void>(resolve => { resume = resolve })
    if (url === path + 'sealed-matches') return Response.json(sealed ? [spool] : [])
    if (url === path + 'uncharged-prints') return Response.json({ count, grams, observed_state: current })
    if (stale) return Response.json({ detail: conflict }, { status: 409 })
    if (url === chargeRequest) return Response.json({ success: true,
      offered_archive_ids: [128, 129].slice(0, offered), charged_archive_ids: [128, 129].slice(0, charged) })
    return Response.json({ success: true })
  })
  const client = new QueryClient()
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const onSave = vi.fn()
  const editor = (tray: typeof initial) => <QueryClientProvider client={client}>
    <FilamentSlotEditor slot={{ ...slot, ...tray }} printerId={4} spools={sealed ? [] : [spool]} allFilaments={[]} onSave={onSave} />
    <Toaster />
  </QueryClientProvider>
  const view = render(editor(initial))
  const urls = () => requests.mock.calls.map(([url]) => url)
  return { requests, urls, invalidate, onSave, resume: () => resume(),
    poll: () => view.rerender(editor({ ...slot, observed_state: 'b'.repeat(32) })) }
}

async function pick() {
  fireEvent.click(screen.getByTestId('filament-slot'))
  fireEvent.click(await screen.findByRole('button', { name: /Silk/ }))
}

it.each(['classic', 'foundry'])('names an unassigned tray and explains the consequence in %s', theme => {
  document.documentElement.dataset.themeFamily = theme
  setup(0, 0)
  expect(screen.getByText('No spool assigned')).toBeVisible()
  expect(screen.queryByText('Remaining unknown')).toBeNull()
  fireEvent.click(screen.getByTestId('filament-slot'))
  expect(screen.getByText('Prints from this tray are not charged to a spool until one is assigned.')).toBeVisible()
})

it.each([
  { count: 0, grams: 0, charge: false, sealed: false },
  { count: 0, grams: null, charge: false, sealed: false },
  { count: 2, grams: 34.5, charge: true, sealed: true },
  { count: 1, grams: null, charge: false, sealed: false },
])('counts before one confirmed assignment with count=$count, grams=$grams and charge=$charge', async ({ count, grams, charge, sealed }) => {
  const { requests, urls, invalidate, onSave } = setup(count, grams, { sealed })
  await pick()
  const reads = [path + 'sealed-matches', path + 'uncharged-prints']
  if (count) {
    const dialog = await screen.findByRole('dialog', { name: 'Charge earlier prints?' })
    expect(dialog).toHaveTextContent(count === 1 ? '1 finished print fed' : '2 finished prints fed')
    if (grams == null) expect(dialog).not.toHaveTextContent('slicer')
    else expect(dialog).toHaveTextContent("(34.5 g by the slicer's figures)")
    expect(urls()).toEqual(reads)
    expect(onSave).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: charge ? 'Charge to this spool' : 'Leave in the queue' }))
  }
  await waitFor(() => expect(onSave).toHaveBeenCalledWith({
    color: 'Example Silk', color_hex: 'abcdef', filament_type: 'PLA', assigned_spool_id: 18,
  }))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(urls()).toEqual([...reads, charge ? chargeRequest : assign])
  expect(requests.mock.calls[2][1]?.method).toBe('POST')
  expect(requests.mock.calls[2][1]?.body).toBeUndefined()
  if (charge) for (const key of ['settlement-queue', 'archive-accounting-summary', 'spools']) {
    expect(invalidate).toHaveBeenCalledWith({ queryKey: [key] })
  }
})

it.each([{ ...slot, assigned_spool_id: 17 }, { ...slot, observed_state: undefined }])(
  'skips the count for bound or unobserved trays', async initial => {
    const { urls, onSave } = setup(1, 12, { initial })
    await pick()
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(urls()).toEqual([path + 'sealed-matches', assign])
  })

it('does not offer a count from a different observation', async () => {
  const { urls, onSave } = setup(2, 30, { current: 'b'.repeat(32) })
  await pick()
  await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
  expect(urls()).toEqual([path + 'sealed-matches', path + 'uncharged-prints', assign])
})

function dismiss(action: string) {
  if (action === 'Escape') fireEvent.keyDown(document, { key: action })
  else if (action === 'backdrop') fireEvent.click(screen.getByRole('dialog').firstElementChild!)
  else fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
}

it.each(['Escape', 'backdrop', 'Cancel'])('%s returns to the spool list without writing', async action => {
  const { urls, onSave } = setup(2, 30)
  await pick()
  await screen.findByRole('dialog', { name: 'Charge earlier prints?' })
  dismiss(action)
  expect(await screen.findByRole('button', { name: /Silk/ })).toBeVisible()
  expect(urls()).toEqual([path + 'sealed-matches', path + 'uncharged-prints'])
  expect(onSave).not.toHaveBeenCalled()
})

it.each([
  { action: 'Escape', count: 2 },
  { action: 'backdrop', count: 2 },
  { action: 'Cancel', count: 0 },
])('$action dismisses a pending count and ignores its result', async ({ action, count }) => {
  const { urls, onSave, resume } = setup(count, null, { pauseAt: path + 'uncharged-prints' })
  await pick()
  expect(urls()).toEqual([path + 'sealed-matches', path + 'uncharged-prints'])
  dismiss(action)
  expect(screen.queryByRole('dialog')).toBeNull()
  fireEvent.click(screen.getByTestId('filament-slot'))
  await act(async () => resume())
  expect(screen.getByRole('button', { name: /Silk/ })).toBeVisible()
  expect(urls()).toEqual([path + 'sealed-matches', path + 'uncharged-prints', path + 'sealed-matches'])
  expect(onSave).not.toHaveBeenCalled()
})

it.each([assign, chargeRequest])('blocks dismissal until %s finishes', async pauseAt => {
  const { urls, onSave, resume } = setup(pauseAt === assign ? 0 : 2, null, { pauseAt })
  await pick()
  if (pauseAt === chargeRequest) fireEvent.click(await screen.findByRole('button', { name: 'Charge to this spool' }))
  await waitFor(() => expect(urls()).toContain(pauseAt))
  for (const action of ['Escape', 'backdrop', 'Cancel']) {
    dismiss(action)
    expect(screen.getByRole('dialog')).toBeVisible()
  }
  expect(onSave).not.toHaveBeenCalled()
  await act(async () => resume())
  expect(onSave).toHaveBeenCalledTimes(1)
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('keeps the observation captured before polling replaced the slot', async () => {
  const { requests, poll, onSave } = setup(2, 30)
  await pick()
  await screen.findByRole('dialog', { name: 'Charge earlier prints?' })
  poll()
  fireEvent.click(screen.getByRole('button', { name: 'Charge to this spool' }))
  await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
  expect(requests.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url]) => url)).toEqual([chargeRequest])
})

it.each([1, 2])('reports partial charges after closing even if only %i remained eligible', async offered => {
  vi.stubGlobal('matchMedia', () => ({ matches: false }))
  setup(2, 30, { charged: 1, offered })
  await pick()
  fireEvent.click(await screen.findByRole('button', { name: 'Charge to this spool' }))
  expect(await screen.findByRole('status')).toHaveTextContent('1 of 2 earlier prints were charged. The rest stay in the queue.')
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('shows an assignment error without another write', async () => {
  const { urls, onSave } = setup(2, 30, { stale: true })
  await pick()
  fireEvent.click(await screen.findByRole('button', { name: 'Charge to this spool' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(conflict)
  expect(screen.getByRole('button', { name: /Silk/ })).toBeVisible()
  expect(onSave).not.toHaveBeenCalled()
  expect(urls()).toEqual([path + 'sealed-matches', path + 'uncharged-prints', chargeRequest])
})
