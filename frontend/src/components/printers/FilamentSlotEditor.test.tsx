import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import FilamentSlotEditor from './FilamentSlotEditor'
import { FilamentSlotsPanel } from './PrinterPanels'
import { printers } from '../../api'
import { getCurrentUser } from '../../permissions'
vi.mock('../../api', () => ({ printers: { assignSlotSpool: vi.fn(), sealedMatches: vi.fn().mockResolvedValue([]), confirmTrayIdentity: vi.fn() }, spools: { create: vi.fn() } }))
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: vi.fn(() => ({ role: 'admin' })) }))
afterEach(cleanup)
const slot = { id: 1, slot_number: 1, color_hex: 'FFFFFF', material_type: 'PLA', remaining: 50, assigned_spool_id: null, spool_confirmed: false }
for (const mode of ['hover', 'drag']) for (const dismiss of ['Escape', 'Cancel', 'backdrop']) {
  it(`portals and dismisses via ${dismiss} while card is ${mode}`, () => {
    const parentClick = vi.fn()
    const view = render(<div data-testid="card" style={{ filter: 'brightness(1.1)', transform: mode === 'drag' ? 'scale(.95)' : '' }} onClick={parentClick}>
      <FilamentSlotEditor slot={slot} allFilaments={[]} spools={[]} printerId={1} onSave={vi.fn()} />
    </div>)
    fireEvent.mouseEnter(screen.getByTestId('card'))
    fireEvent.click(view.container.querySelector('.cursor-pointer')!)
    parentClick.mockClear()
    const dialog = screen.getByRole('dialog')
    expect(dialog.parentElement).toBe(document.body)
    fireEvent.pointerDown(dialog)
    fireEvent.dragStart(dialog)
    if (dismiss === 'Escape') fireEvent.keyDown(document, { key: 'Escape' })
    else if (dismiss === 'Cancel') fireEvent.click(screen.getByText('Cancel'))
    else fireEvent.click(dialog.firstElementChild!)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(parentClick).not.toHaveBeenCalled()
  })
}


it('shows runout instead of the previous spool on a Classic printer card and detail panel', () => {
  const empty = { ...slot, device_status: 'runout', color: 'Old purple', remaining_weight: 340,
    do_not_feed: true, do_not_feed_note: 'Feed fault' }
  const { container } = render(<><FilamentSlotEditor slot={empty} allFilaments={[]} spools={[]} printerId={1} onSave={vi.fn()} />
    <FilamentSlotsPanel printer={{ filament_slots: [empty] } as any} /></>)
  expect(screen.getAllByText('Ran out')).toHaveLength(2)
  expect(screen.getAllByText('Last loaded: PLA')).toHaveLength(2)
  expect(screen.queryByText('Old purple')).toBeNull()
  expect(screen.getAllByTitle('Feed fault')).toHaveLength(2)
  expect(container.querySelector('.f-slot, .f-slot-button, svg')).toBeNull()
  expect(container).not.toHaveTextContent('340')
  fireEvent.click(screen.getByTestId('filament-slot'))
  expect(screen.getByRole('dialog')).toBeInTheDocument()
})

it('keeps the Foundry tile on both runout surfaces', () => {
  document.documentElement.dataset.themeFamily = 'foundry'
  try {
    const ranOut = { ...slot, device_status: 'runout', material_type: 'PLA_CF' }
    const { container } = render(<><FilamentSlotEditor slot={ranOut} allFilaments={[]} spools={[]} printerId={1} onSave={vi.fn()} />
      <FilamentSlotsPanel printer={{ filament_slots: [ranOut] } as any} /></>)
    expect(container.querySelectorAll('.f-slot[data-slot-state="runout"]')).toHaveLength(2)
    expect(screen.getAllByText('Last loaded: PLA-CF')).toHaveLength(2)
  } finally { document.documentElement.dataset.themeFamily = 'classic' }
})

it('renders flagged tray fields and confirms the bound spool using the observed state', async () => {
  vi.mocked(printers.confirmTrayIdentity).mockResolvedValue({ spool_id: 56, replayed: false })
  const onSave = vi.fn()
  render(<FilamentSlotEditor slot={{ ...slot, assigned_spool_id: 56, remaining: null,
    color: 'Elegoo Rapid PETG', material_type: 'PETG', spool_change_pending: true, observed_state: 'a'.repeat(32), preset: 'preset: Bambu PETG HF' }}
    allFilaments={[]} spools={[]} printerId={1} onSave={onSave} />)
  expect(screen.getByText('Slot 1: spool may have changed?').parentElement).toHaveClass('col-span-full', 'min-w-0')
  expect(screen.getByText('Remaining unknown')).toBeInTheDocument()
  fireEvent.click(screen.getByText('Same spool'))
  await waitFor(() => expect(printers.confirmTrayIdentity).toHaveBeenCalledWith(1, 1,
    { observed_state: 'a'.repeat(32), decision: 'same' }))
  await waitFor(() => expect(onSave).toHaveBeenCalledWith({}))
  expect(screen.queryByText('Slot 1: spool may have changed?')).not.toBeInTheDocument()
})

it('clamps material to two lines and truncates the preset to one with full title tooltips', () => {
 const material = 'Support for PLA and PETG with a very long material name'
 const preset = 'BambuPETGVeryLongUnbrokenPresetNameForNarrowCards'
 render(<FilamentSlotEditor slot={{ ...slot, color: material, preset: `preset: ${preset}`, remaining: null }} allFilaments={[]} spools={[]} printerId={1} onSave={vi.fn()} />)
 for (const text of [material, 'Remaining unknown']) {
  const label = screen.getByTitle(text)
  expect(label).toHaveTextContent(text)
  expect(label).toHaveClass('line-clamp-2', 'overflow-hidden', 'w-full', 'min-w-0', '[overflow-wrap:anywhere]')
 }
 const presetLabel = screen.getByTitle(`preset: ${preset}`)
 expect(presetLabel).toHaveTextContent(`preset: ${preset}`)
 expect(presetLabel).toHaveClass('truncate', 'overflow-hidden', 'w-full', 'min-w-0')
 expect(presetLabel).not.toHaveClass('line-clamp-2')
 expect(screen.getByTitle(material)).not.toContainElement(screen.getByTitle(`preset: ${preset}`))
 expect(screen.getByTestId('filament-slot')).toHaveClass('min-w-0', 'overflow-hidden')
})

it('Foundry edits through the existing picker and keeps spool candidates out of Loaded state', async () => {
 document.documentElement.dataset.themeFamily = 'foundry'
 try {
  render(<FilamentSlotEditor slot={slot} apiType="bambu" allFilaments={[]} spools={[{ id: 7, filament_brand: 'Review', filament_name: 'PLA', filament_color_hex: '123456', filament_material: 'PLA', remaining_weight_g: 0, initial_weight_g: 1000 }]} printerId={1} onSave={vi.fn()} />)
  fireEvent.click(screen.getByTestId('filament-slot'))
  expect(screen.getByText('AMS 1 · 1')).toBeInTheDocument()
  expect(screen.getByText('Spool 7')).toBeInTheDocument()
  expect(screen.getByText('Remaining 0 g')).toBeInTheDocument()
  expect(screen.getAllByText('Loaded')).toHaveLength(1)
 } finally { cleanup(); document.documentElement.dataset.themeFamily = 'classic' }
})

it.each(['classic', 'foundry'])('shows the feed badge and requires confirmation in %s', theme => {
  document.documentElement.dataset.themeFamily = theme
  const onSave = vi.fn()
  render(<FilamentSlotEditor slot={{ ...slot, do_not_feed: true, do_not_feed_note: 'Feed test failed' }} allFilaments={[]} spools={[]} printerId={1} onSave={onSave} />)
  expect(screen.getByText('Do not feed')).toHaveAttribute('title', 'Feed test failed')
  fireEvent.click(screen.getByTestId('filament-slot'))
  fireEvent.change(screen.getByLabelText('Feed restriction note'), { target: { value: 'Feed test passed' } })
  fireEvent.click(screen.getByText('Allow feeding'))
  expect(onSave).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('Confirm allow feeding'))
  expect(onSave).toHaveBeenCalledWith({ do_not_feed: false, do_not_feed_note: 'Feed test passed' })
  document.documentElement.dataset.themeFamily = 'classic'
})

it.each(['classic', 'foundry'])('sets a feed restriction only after confirmation in %s', theme => {
  document.documentElement.dataset.themeFamily = theme
  const onSave = vi.fn()
  render(<FilamentSlotEditor slot={slot} allFilaments={[]} spools={[]} printerId={1} onSave={onSave} />)
  fireEvent.click(screen.getByTestId('filament-slot'))
  fireEvent.change(screen.getByLabelText('Feed restriction note'), { target: { value: 'Feed fault' } })
  fireEvent.click(screen.getByText('Do not feed'))
  expect(onSave).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('Confirm do not feed'))
  expect(onSave).toHaveBeenCalledWith({ do_not_feed: true, do_not_feed_note: 'Feed fault' })
  document.documentElement.dataset.themeFamily = 'classic'
})


it('shows restrictions to operators but hides the admin toggle', () => {
  vi.mocked(getCurrentUser).mockReturnValue({ role: 'operator', username: 'fixture' })
  const onSave = vi.fn()
  render(<FilamentSlotEditor slot={{ ...slot, do_not_feed: true }} allFilaments={[]} spools={[]} printerId={1} onSave={onSave} />)
  fireEvent.click(screen.getByTestId('filament-slot'))
  expect(screen.getByText('Do not feed')).toBeInTheDocument()
  expect(screen.queryByRole('switch')).not.toBeInTheDocument()
  expect(onSave).not.toHaveBeenCalled()
})

it.each(['classic', 'fjord', 'foundry'])('labels an external feed and keeps its picker available in %s', theme => {
  document.documentElement.dataset.themeFamily = theme
  const props = { rack: true, allFilaments: [], spools: [], printerId: 1, onSave: vi.fn() }
  try {
    const view = render(<FilamentSlotEditor {...props} slot={slot} />)
    expect(screen.queryByText('External feed')).toBeNull()
    view.rerender(<FilamentSlotEditor {...props} slot={{ ...slot, externally_fed: true,
      filament_type: 'TPU', material_type: null, color_hex: '000000', remaining: null }} />)
    expect(screen.getByTestId('filament-slot')).toHaveTextContent('TPU')
    expect(screen.getByText('External feed')).toBeVisible()
    fireEvent.click(screen.getByTestId('filament-slot'))
    expect(screen.getByRole('dialog')).toBeVisible()
  } finally { document.documentElement.dataset.themeFamily = 'classic' }
})

it.each([true, false])('shows matching sealed stock first only when available (%s)', async hasMatch => {
  const match = { id: 7, filament_brand: 'Example', filament_name: 'Silk', filament_material: 'PLA',
    filament_color_hex: '123456', color_name: 'Ocean', storage_location: 'Top shelf' }
  vi.mocked(printers.sealedMatches).mockResolvedValueOnce(hasMatch ? [match] : [])
  const ordinary = { ...match, id: 6, filament_name: 'Basic', remaining_weight_g: 700, initial_weight_g: 1000 }
  const onSave = vi.fn()
  render(<FilamentSlotEditor slot={slot} spools={[ordinary, { ...ordinary, ...match }]} allFilaments={[]}
    printerId={2} onSave={onSave} />)
  fireEvent.click(screen.getByTestId('filament-slot'))
  await waitFor(() => expect(printers.sealedMatches).toHaveBeenCalledWith(2, 1))
  const dialog = within(screen.getByRole('dialog'))
  if (hasMatch) {
    const heading = await dialog.findByRole('heading', { name: 'Sealed stock that matches' })
    const first = dialog.getByRole('button', { name: '#7 · Example · Silk · Ocean · Top shelf' })
    expect(heading.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    const ordinaryButton = dialog.getByRole('button', { name: /Example Basic/ })
    expect(first.compareDocumentPosition(ordinaryButton) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(dialog.getAllByRole('button', { name: /Silk/ })).toHaveLength(1)
    expect(printers.assignSlotSpool).not.toHaveBeenCalled()
    fireEvent.click(first)
    await waitFor(() => expect(printers.assignSlotSpool).toHaveBeenCalledWith(2, 1, 7))
    await waitFor(() => expect(onSave).toHaveBeenCalledWith({
      assigned_spool_id: 7, color: 'Example Silk', color_hex: '123456', filament_type: 'PLA',
    }))
  } else {
    expect(dialog.queryByText('Sealed stock that matches')).toBeNull()
    expect(dialog.getByRole('button', { name: /Example Silk/ })).toBeInTheDocument()
  }
})

it('displays the refreshed slot balance after a sealed pick with no weight fields', async () => {
  document.documentElement.dataset.themeFamily = 'foundry'
  try {
    const match = { id: 7, filament_brand: 'Example', filament_name: 'Silk', filament_material: 'PLA',
      filament_color_hex: '123456', color_name: 'Ocean', storage_location: 'Top shelf' }
    vi.mocked(printers.sealedMatches).mockResolvedValueOnce([match])
    const props = { printerId: 2, spools: [], allFilaments: [], onSave: vi.fn() }
    const view = render(<FilamentSlotEditor {...props} slot={slot} />)
    fireEvent.click(screen.getByTestId('filament-slot'))
    fireEvent.click(await screen.findByRole('button', { name: /Example · Silk · Ocean/ }))
    await waitFor(() => expect(props.onSave).toHaveBeenCalledTimes(1))
    view.rerender(<FilamentSlotEditor {...props} slot={{ ...slot, assigned_spool_id: match.id,
      remaining: 100, remaining_weight: 1000 }} />)
    expect(screen.getByTestId('filament-slot')).toHaveTextContent('Remaining 1000 g')
  } finally { document.documentElement.dataset.themeFamily = 'classic' }
})

it.each(['classic', 'foundry'])('labels the printer slot only while its nozzle is known in %s', theme => {
  document.documentElement.dataset.themeFamily = theme
  try {
    const props = { allFilaments: [], spools: [], printerId: 1, apiType: 'bambu', onSave: vi.fn() }
    const view = render(<FilamentSlotEditor {...props} slot={{ ...slot, nozzle: 'left' }} />)
    expect(screen.getByText('Left nozzle')).toBeVisible()
    view.rerender(<FilamentSlotEditor {...props} slot={{ ...slot, nozzle: 'right' }} />)
    expect(screen.getByText('Right nozzle')).toBeVisible()
    view.rerender(<FilamentSlotEditor {...props} slot={{ ...slot, nozzle: null }} />)
    expect(screen.queryByText(/nozzle/i)).toBeNull()
  } finally { document.documentElement.dataset.themeFamily = 'classic' }
})

it.each([
  { grams: 300, flag: true, warning: true },
  { grams: 50, flag: false, warning: false },
  { grams: 50, flag: undefined, warning: true },
  { grams: 50, flag: null, warning: true },
])('shows the picker warning at $grams g with is_low_stock=$flag when appropriate', async ({ grams, flag, warning }) => {
  const spool = { id: 7, filament_brand: 'Review', filament_name: 'PLA', filament_color_hex: '123456',
    filament_material: 'PLA', remaining_weight_g: grams, initial_weight_g: 1000, is_low_stock: flag }
  render(<FilamentSlotEditor slot={slot} allFilaments={[]} spools={[spool]} printerId={1} onSave={vi.fn()} />)
  fireEvent.click(screen.getByTestId('filament-slot'))
  const option = await screen.findByRole('button', { name: /Review PLA/ })
  expect(!!option.querySelector('circle[stroke="var(--status-warning)"]')).toBe(warning)
})
