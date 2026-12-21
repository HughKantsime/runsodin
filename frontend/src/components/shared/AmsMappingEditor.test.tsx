import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import AmsMappingEditor, { useAmsMapping } from './AmsMappingEditor'
import wire from '../../test-fixtures/ams-file-source-wire.json'
import type { ArchiveAmsPreview } from '../../types/archive'
const preview = wire.preview as ArchiveAmsPreview
afterEach(cleanup)

function Harness({ context = 'file8:printer1', stored = wire.stored, submit = vi.fn(), preview: filePreview = preview }) {
  const selection = useAmsMapping(filePreview, context, stored)
  return <><AmsMappingEditor preview={filePreview} {...selection} />
    <button disabled={!selection.value} onClick={() => submit(selection.value)}>Save</button></>
}

test.each(['classic', 'foundry'])('%s rejects saved and new unavailable ACE targets', theme => {
  document.documentElement.dataset.themeFamily = theme
  try {
    const file: ArchiveAmsPreview = {
      required: [{ slot: 1, material: 'PLA', color: '#ffffff' }], confirm_suggestions: true, suggested_mapping: [],
      available: (['runout', 'empty', 'unreported', 'ready'] as const).map((device_status, index) => ({
        slot: index + 1, material: 'PLA', color: 'PLA', color_hex: index ? '000000' : '6558B1', spool_id: null, device_status,
      })),
    }
    const submit = vi.fn()
    render(<Harness preview={file} stored={[0]} submit={submit} />)
    const target = (n: number) => screen.getByRole(theme === 'foundry' ? 'button' : 'option', { name: new RegExp(`(ACE · |Slot )${n} `) })
    for (const n of [1, 2, 3]) expect(target(n)).toBeDisabled()
    expect(target(1)).toHaveAccessibleName(/Ran out/)
    expect(target(1)).not.toHaveAccessibleName(/6558B1/)
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
    if (theme === 'foundry') fireEvent.click(target(4))
    else fireEvent.change(screen.getByRole('combobox'), { target: { value: '4' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(submit).toHaveBeenCalledWith([{ source_slot: 1, target_slot: 4 }])
  } finally { document.documentElement.dataset.themeFamily = 'classic' }
})

test.each(['classic', 'foundry'])('edits a saved H3C position and shows both colours in %s', theme => {
  document.documentElement.dataset.themeFamily = theme
  try {
    const file = { ...preview, required: [{ ...preview.required[0], diameter: 0.4, tool: 'standard', selection_note: 'Position 4 is the lowest position with the same exact colour.', eligible: [1, 4], different_colors: [1] }],
      available: [{ ...preview.available[0], material: 'PETG', color_hex: 'FF0000' }, preview.available[1],
        { ...preview.available[0], slot: 8, material: 'TPU' }],
      rack_mapping: [{ source_slot: 4, target_slot: 4 }] }
    const submit = vi.fn()
    render(<Harness preview={file} stored={[-1, -1, -1, 0]} submit={submit} />)
    const picker = screen.getByLabelText('Filament 4 position')
    expect(picker).toHaveValue('1')
    expect(screen.queryByText(/lowest position/)).toBeNull()
    expect(screen.getByText('Sliced for a 0.4 mm standard tool')).toBeInTheDocument()
    expect(screen.getByText('Filament 4 · PETG · #FFFFFF')).toBeInTheDocument()
    expect(screen.getByText('Position 1 · PETG · #FF0000', { selector: 'div' })).toBeInTheDocument()
    for (const [label, color] of [['Filament 4 · PETG · #FFFFFF', '#FFFFFF'], ['Position 1 · PETG · #FF0000', '#FF0000']]) {
      expect(screen.getByText(label, { selector: 'div' }).querySelector('[aria-hidden="true"]')).toHaveStyle({ backgroundColor: color })
    }
    expect(within(picker).queryByRole('option', { name: 'Position 1 · PETG · #FF0000' })).toBeInTheDocument()
    expect(screen.getByText('Colour differs')).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: /Position 8/ })).toBeNull()
    fireEvent.change(picker, { target: { value: '4' } })
    expect(screen.queryByText('Colour differs')).toBeNull()
    expect(screen.getByText('Position 4 is the lowest position with the same exact colour.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(submit).toHaveBeenCalledWith([{ source_slot: 4, target_slot: 4 }])
  } finally { document.documentElement.dataset.themeFamily = 'classic' }
})

test('an externally fed H3C position says so on the option and on the position line', () => {
  const file = { ...preview, required: [{ ...preview.required[0], eligible: [1, 8] }],
    available: [{ ...preview.available[0], material: 'PETG', color_hex: 'FF0000', externally_fed: false },
      { ...preview.available[0], slot: 8, material: 'PETG', color_hex: '000000', externally_fed: true }],
    rack_mapping: [{ source_slot: 4, target_slot: 1 }] }
  const submit = vi.fn()
  render(<Harness preview={file} stored={null as unknown as number[]} submit={submit} />)
  const picker = screen.getByLabelText('Filament 4 position')
  expect(within(picker).getByRole('option', { name: 'Position 8 · PETG · #000000 · externally fed' })).toBeInTheDocument()
  expect(within(picker).getByRole('option', { name: 'Position 1 · PETG · #FF0000' })).toBeInTheDocument()
  expect(screen.getByText('Position 1 · PETG · #FF0000', { selector: 'div' })).toBeInTheDocument()
  expect(screen.queryByText(/externally fed/, { selector: 'div' })).toBeNull()
  fireEvent.change(picker, { target: { value: '8' } })
  const line = screen.getByText('Position 8 · PETG · #000000 · externally fed', { selector: 'div' })
  expect(line.querySelector('[aria-hidden="true"]')).toHaveStyle({ backgroundColor: '#000000' })
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect(submit).toHaveBeenCalledWith([{ source_slot: 4, target_slot: 8 }])
})

test('restores sparse source four and sends the file ID, skipping unused entries', () => {
  const submit = vi.fn()
  render(<Harness submit={submit} />)
  expect(screen.getByLabelText('Filament 4 AMS slot')).toHaveValue('4')
  expect(screen.queryByLabelText('Filament 1 AMS slot')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect(submit).toHaveBeenCalledWith([{ source_slot: 4, target_slot: 4 }])
})

test('context change discards a previous selection and disabling omits the mapping', () => {
  const view = render(<Harness />)
  fireEvent.change(screen.getByLabelText('Filament 4 AMS slot'), { target: { value: '' } })
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
  view.rerender(<Harness context="file8:printer2" />)
  expect(screen.getByLabelText('Filament 4 AMS slot')).toHaveValue('4')
  fireEvent.click(screen.getByRole('checkbox'))
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
})

test('Foundry maps actual available slot tiles through the same selection callback', () => {
  document.documentElement.dataset.themeFamily = 'foundry'
  try {
    const submit = vi.fn()
    render(<Harness submit={submit} />)
    expect(screen.getByRole('group', { name: 'Filament 4 AMS slot' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /AMS 1 · 4/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(submit).toHaveBeenCalledWith([{ source_slot: 4, target_slot: 4 }])
  } finally { cleanup(); document.documentElement.dataset.themeFamily = 'classic' }
})

test('Foundry S1 mapping labels ACE colours and refuses flagged tiles even in a held plan', () => {
  document.documentElement.dataset.themeFamily = 'foundry'
  const onChange = vi.fn()
  try {
    render(<AmsMappingEditor planned preview={{ required: [{ slot: 1, material: 'PLA', color: '#ffffff' }],
      available: [{ slot: 2, material: 'PLA', color: 'PLA', color_hex: '6558B1', do_not_feed: true, spool_id: null }],
      suggested_mapping: [], confirm_suggestions: true }} mapping={[]} enabled={false} valid={false}
      onChange={onChange} onEnabledChange={vi.fn()} />)
    const target = screen.getByRole('button', { name: /ACE · 2.*PLA #6558B1.*Do not feed/ })
    expect(target).toBeDisabled()
    fireEvent.click(target)
    expect(onChange).not.toHaveBeenCalled()
    expect(screen.getByText(/Plan the trays now/)).toBeInTheDocument()
  } finally { cleanup(); document.documentElement.dataset.themeFamily = 'classic' }
})

test.each(['classic', 'foundry'])('%s offers only reported HT options from the preview and selects physical slot 17', family => {
  document.documentElement.dataset.themeFamily = family
  const onChange = vi.fn()
  const props = { preview, mapping: [], enabled: true, valid: false, onChange, onEnabledChange: vi.fn() }
  try {
    const view = render(<AmsMappingEditor {...props} />)
    expect(screen.queryByText(/AMS HT/)).not.toBeInTheDocument()
    view.rerender(<AmsMappingEditor {...props} preview={{ ...preview, available: [{ ...preview.available[0], slot: 17 }] }} />)
    if (family === 'classic') {
      expect(screen.getByRole('option', { name: /AMS HT 1/ })).toHaveValue('17')
      fireEvent.change(screen.getByLabelText('Filament 4 AMS slot'), { target: { value: '17' } })
    } else {
      fireEvent.click(screen.getByRole('button', { name: /AMS HT 1/ }))
    }
    expect(onChange).toHaveBeenCalledWith([{ source_slot: 4, target_slot: 17 }])
  } finally { document.documentElement.removeAttribute('data-theme-family') }
})

test.each(['classic', 'foundry'])('shows the dispatch warning only for a known nozzle mismatch and allows saving in %s', theme => {
  document.documentElement.dataset.themeFamily = theme
  const submit = vi.fn()
  const file: ArchiveAmsPreview = {
    ...preview, required: [{ ...preview.required[0], extruder: 1 }],
    available: [{ ...preview.available[0], nozzle: 'left' }, { ...preview.available[1], nozzle: 'right' },
      { ...preview.available[0], slot: 5 }],
  }
  try {
    const view = render(<Harness preview={file} submit={submit} />)
    const warning = 'AMS slot 4 feeds the right nozzle, but filament 4 in this file prints on the left nozzle.'
    expect(screen.getByRole('status').textContent).toBe(warning)
    expect(screen.getByRole('status')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(submit).toHaveBeenCalledWith([{ source_slot: 4, target_slot: 4 }])
    const option = (name: RegExp) => screen.getByRole(theme === 'foundry' ? 'button' : 'option', { name })
    expect(option(/Right nozzle/)).toBeInTheDocument()
    if (theme === 'foundry') fireEvent.click(option(/Left nozzle/))
    else fireEvent.change(screen.getByRole('combobox'), { target: { value: '1' } })
    expect(screen.queryByRole('status')).toBeNull()
    if (theme === 'foundry') fireEvent.click(option(/AMS 2 · 1/))
    else fireEvent.change(screen.getByRole('combobox'), { target: { value: '5' } })
    expect(screen.queryByRole('status')).toBeNull()
    view.rerender(<Harness preview={{ ...file, required: preview.required }} context="unknown source" />)
    expect(screen.queryByRole('status')).toBeNull()
  } finally { document.documentElement.dataset.themeFamily = 'classic' }
})
