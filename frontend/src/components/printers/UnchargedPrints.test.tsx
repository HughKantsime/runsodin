import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import FilamentSlotEditor from './FilamentSlotEditor'

vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'operator' }) }))

const observed = 'a'.repeat(32)
const slot = { id: 1, slot_number: 2, material_type: 'PLA', assigned_spool_id: null, color_hex: null,
  remaining: null, spool_confirmed: false, observed_state: observed }
const spool = { id: 18, filament_brand: 'Example', filament_name: 'Silk', filament_material: 'PLA',
  filament_color_hex: 'abcdef', remaining_weight_g: 820, initial_weight_g: 1000 }
const path = '/api/printers/4/slots/2/'
const conflict = 'Tray observation changed; refresh before confirming'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  document.documentElement.dataset.themeFamily = 'classic'
})

function setup(count: number, grams: number | null, sealed = false, stale = false) {
  const requests = vi.spyOn(globalThis, 'fetch').mockImplementation(async url => {
    if (url === path + 'sealed-matches') return Response.json(sealed ? [spool] : [])
    if (url === path + 'uncharged-prints') return Response.json({ count, grams, observed_state: observed })
    if (stale && url === path + 'confirm-identity') return Response.json({ detail: conflict }, { status: 409 })
    return Response.json({ success: true })
  })
  const client = new QueryClient()
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const onSave = vi.fn()
  render(<QueryClientProvider client={client}>
    <FilamentSlotEditor slot={slot} printerId={4} spools={sealed ? [] : [spool]} allFilaments={[]} onSave={onSave} />
  </QueryClientProvider>)
  return { requests, invalidate, onSave }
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
  { count: 2, grams: 34.5, charge: true, sealed: true },
  { count: 1, grams: null, charge: false, sealed: false },
])('assigns then confirms with count=$count and charge=$charge', async ({ count, grams, charge, sealed }) => {
  const { requests, invalidate, onSave } = setup(count, grams, sealed)
  fireEvent.click(screen.getByTestId('filament-slot'))
  fireEvent.click(await screen.findByRole('button', { name: /Silk/ }))
  if (count) {
    const dialog = await screen.findByRole('dialog', { name: 'Charge earlier prints?' })
    expect(dialog).toHaveTextContent(count === 1 ? '1 finished print fed' : '2 finished prints fed')
    if (grams == null) expect(dialog).not.toHaveTextContent('slicer')
    else expect(dialog).toHaveTextContent("(34.5 g by the slicer's figures)")
    expect(requests.mock.calls.some(([url]) => url === path + 'confirm-identity')).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: charge ? 'Charge to this spool' : 'Leave in the queue' }))
  }
  await waitFor(() => expect(onSave).toHaveBeenCalled())
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(requests.mock.calls.map(([url]) => url)).toEqual(['sealed-matches', 'assign?spool_id=18',
    'uncharged-prints', 'confirm-identity'].map(name => path + name))
  expect(requests.mock.calls[1][1]?.method).toBe('POST')
  expect(requests.mock.calls[3][1]?.method).toBe('POST')
  expect(JSON.parse(String(requests.mock.calls[3][1]?.body))).toEqual({
    observed_state: observed, decision: 'same', charge_earlier: charge,
  })
  if (charge) for (const key of ['settlement-queue', 'archive-accounting-summary', 'spools']) {
    expect(invalidate).toHaveBeenCalledWith({ queryKey: [key] })
  }
})

it('keeps the assignment and shows the server error when confirmation conflicts', async () => {
  const { requests, onSave } = setup(0, 0, false, true)
  fireEvent.click(screen.getByTestId('filament-slot'))
  fireEvent.click(await screen.findByRole('button', { name: /Silk/ }))
  expect(await screen.findByRole('alert')).toHaveTextContent(conflict)
  expect(screen.getByRole('dialog')).toBeVisible()
  expect(onSave).toHaveBeenCalledWith({})
  expect(requests.mock.calls.filter(([url]) => String(url).includes('/assign'))).toHaveLength(1)
})
