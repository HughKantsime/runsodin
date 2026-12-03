import { renderWithQueryClient } from '../../test/renderWithQueryClient'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { EditFilamentModal, EditSpoolModal } from './SpoolEditModals'
import { UseSpoolModal } from './SpoolModals'
import SpoolCard from './SpoolCard'
import { spools as spoolsApi } from '../../api/inventory'
import type { Spool } from '../../types'

vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'operator' }) }))
vi.mock('./PurchaseEvidenceModal', () => ({
  default: () => null,
  PurchaseFields: () => null,
  PURCHASE_CURRENCIES: ['USD'],
  validPurchaseDecimal: () => true,
  purchaseAudience: () => 'operator:1',
}))

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

function renderAddModal(onSave: (data: any) => void) {
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
  render(<QueryClientProvider client={client}><EditFilamentModal filament={null} onClose={() => {}} onSave={onSave} /></QueryClientProvider>)
}

describe('EditFilamentModal material details and multi-colour', () => {
  it('starts collapsed, sends all new fields on create, and displays them on edit', () => {
    const onSave = vi.fn()
    renderAddModal(onSave)

    const toggle = screen.getByRole('button', { name: /Material details/i })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByLabelText('Density (g/cm3)')).not.toBeInTheDocument()

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')

    fireEvent.change(screen.getByPlaceholderText('Bambu Lab, Polymaker, eSUN...'), { target: { value: 'SynthBrand' } })
    fireEvent.change(screen.getByPlaceholderText('Matte Black, Silk Gold...'), { target: { value: 'Dual Silk' } })
    fireEvent.change(screen.getByLabelText('Density (g/cm3)'), { target: { value: '1.24' } })
    fireEvent.change(screen.getByLabelText('Diameter (mm)'), { target: { value: '1.75' } })
    fireEvent.change(screen.getByLabelText('Net weight (g)'), { target: { value: '750' } })
    fireEvent.change(screen.getByLabelText('Empty spool weight (g)'), { target: { value: '180' } })
    fireEvent.change(screen.getByLabelText('Nozzle temperature, lowest (C)'), { target: { value: '195' } })
    fireEvent.change(screen.getByLabelText('Nozzle temperature, highest (C)'), { target: { value: '220' } })
    fireEvent.change(screen.getByLabelText('Bed temperature, lowest (C)'), { target: { value: '50' } })
    fireEvent.change(screen.getByLabelText('Bed temperature, highest (C)'), { target: { value: '65' } })
    fireEvent.change(screen.getByLabelText('Chamber temperature (C)'), { target: { value: '40' } })
    fireEvent.change(screen.getByLabelText('Drying temperature (C)'), { target: { value: '55' } })
    fireEvent.change(screen.getByLabelText('Drying time (hours)'), { target: { value: '6' } })
    fireEvent.change(screen.getByLabelText('Article number'), { target: { value: 'SKU-42' } })
    fireEvent.change(screen.getByLabelText('Finish'), { target: { value: 'Silk' } })
    fireEvent.change(screen.getByLabelText('Pattern'), { target: { value: 'Dual' } })
    fireEvent.change(screen.getByLabelText('Translucent'), { target: { value: 'true' } })
    fireEvent.change(screen.getByLabelText('Glow'), { target: { value: 'false' } })

    fireEvent.click(screen.getByRole('button', { name: 'Add colour' }))
    fireEvent.click(screen.getByRole('button', { name: 'Add colour' }))
    fireEvent.change(screen.getByLabelText('Colour 1 hex'), { target: { value: 'aa1122' } })
    fireEvent.change(screen.getByLabelText('Colour 2 hex'), { target: { value: 'bb3344' } })
    fireEvent.click(screen.getByLabelText('Side by side along the length'))

    fireEvent.click(screen.getByRole('button', { name: 'Add Filament' }))

    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({
      brand: 'SynthBrand',
      name: 'Dual Silk',
      density_g_cm3: 1.24,
      diameter_mm: 1.75,
      net_weight_g: 750,
      empty_spool_weight_g: 180,
      nozzle_temp_min_c: 195,
      nozzle_temp_max_c: 220,
      bed_temp_min_c: 50,
      bed_temp_max_c: 65,
      chamber_temp_c: 40,
      drying_temp_c: 55,
      drying_hours: 6,
      article_number: 'SKU-42',
      finish: 'Silk',
      pattern: 'Dual',
      translucent: true,
      glow: false,
      multi_color_hexes: ['AA1122', 'BB3344'],
      multi_color_direction: 'longitudinal',
    }))

    cleanup()

    const saved = onSave.mock.calls[0][0]
    renderWithQueryClient(<EditFilamentModal filament={{ id: 7, ...saved }} onClose={() => {}} onSave={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: /Material details/i }))
    expect(screen.getByLabelText('Density (g/cm3)')).toHaveValue(1.24)
    expect(screen.getByLabelText('Diameter (mm)')).toHaveValue(1.75)
    expect(screen.getByLabelText('Article number')).toHaveValue('SKU-42')
    expect(screen.getByLabelText('Colour 1 hex')).toHaveValue('AA1122')
    expect(screen.getByLabelText('Side by side along the length')).toBeChecked()
  })

  it('hides multi-colour controls on a catalogue row and omits multi_color_* from payload', () => {
    const onSave = vi.fn()
    renderWithQueryClient(
      <EditFilamentModal
        filament={{
          id: 9,
          brand: 'Bambu Lab',
          name: 'PLA Matte Red',
          material: 'PLA',
          catalogue_code: 'CAT-9',
        }}
        onClose={() => {}}
        onSave={onSave}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: /Material details/i }))
    expect(screen.queryByRole('button', { name: 'Add colour' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('One inside the other')).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Density (g/cm3)'), { target: { value: '1.24' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
    expect(onSave).toHaveBeenCalledTimes(1)
    const sent = onSave.mock.calls[0][0]
    expect(sent.density_g_cm3).toBe(1.24)
    expect(sent).not.toHaveProperty('multi_color_hexes')
    expect(sent).not.toHaveProperty('multi_color_direction')
  })

  it('clears the arrangement when fewer than two colours remain', () => {
    const onSave = vi.fn()
    renderWithQueryClient(<EditFilamentModal filament={{ brand: 'Fixture', name: 'Dual', material: 'PLA',
      multi_color_hexes: ['123456', 'ABCDEF'], multi_color_direction: 'coaxial' }} onClose={() => {}} onSave={onSave} />)
    fireEvent.click(screen.getByRole('button', { name: /Material details/i }))
    const arrangement = () => screen.queryByLabelText('One inside the other')
    expect(arrangement()).toBeChecked()
    fireEvent.change(screen.getByLabelText('Colour 2 hex'), { target: { value: '' } })
    expect(arrangement()).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Colour 2 hex'), { target: { value: '112233' } })
    expect(arrangement()).not.toBeChecked()
    fireEvent.click(arrangement()!)
    fireEvent.click(screen.getByLabelText('Remove colour 2'))
    expect(arrangement()).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Add colour' }))
    fireEvent.change(screen.getByLabelText('Colour 2 hex'), { target: { value: '445566' } })
    expect(arrangement()).not.toBeChecked()
    fireEvent.click(screen.getByLabelText('Remove colour 2'))
    fireEvent.click(screen.getByLabelText('Remove colour 1'))
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ multi_color_hexes: null, multi_color_direction: null }))
  })

  it('caps multi-colour swatches at 8', () => {
    renderAddModal(vi.fn())
    fireEvent.click(screen.getByRole('button', { name: /Material details/i }))
    const addBtn = screen.getByRole('button', { name: 'Add colour' })
    for (let i = 0; i < 8; i++) {
      fireEvent.click(addBtn)
      fireEvent.change(screen.getByLabelText(`Colour ${i + 1} hex`), { target: { value: '112233' } })
    }
    expect(addBtn).toBeDisabled()
    expect(screen.getByLabelText('One inside the other')).toBeInTheDocument()

    const details = document.getElementById('filament-material-details')!
    const grid = details.querySelector('.grid')!
    expect(grid).toHaveClass('grid-cols-1', 'sm:grid-cols-2')
  })
})

describe('UseSpoolModal and spools.use API client', () => {
  const baseSpool = {
    id: 12,
    filament_id: 5,
    filament_brand: 'Synth',
    filament_name: 'PLA Blue',
    remaining_weight_g: 500,
    remaining_length_mm: 167642,
    used_length_mm: 167642,
    can_use_by_length: true,
  }

  it('defaults to weight and sends the old weight body, and sends length_mm for metres', () => {
    const onUse = vi.fn()
    render(<UseSpoolModal spool={baseSpool} onClose={() => {}} onUse={onUse} />)

    expect(screen.getByLabelText('By weight (g)')).toBeChecked()
    expect(screen.getByLabelText('By length (m)')).not.toBeDisabled()
    expect(screen.getByText(/167\.6 m/)).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Weight Used (g)'), { target: { value: '42.5' } })
    fireEvent.change(screen.getByLabelText('Notes (optional)'), { target: { value: 'test print' } })
    fireEvent.click(screen.getByRole('button', { name: 'Record Usage' }))
    expect(onUse).toHaveBeenLastCalledWith({ id: 12, weight_used_g: 42.5, notes: 'test print' })

    fireEvent.click(screen.getByLabelText('By length (m)'))
    fireEvent.change(screen.getByLabelText('Length Used (m)'), { target: { value: '10' } })
    fireEvent.click(screen.getByRole('button', { name: 'Record Usage' }))
    const lengthCall = onUse.mock.calls[1][0]
    expect(lengthCall).toEqual({ id: 12, length_mm: 10000, notes: 'test print' })
    expect(lengthCall).not.toHaveProperty('weight_used_g')
  })

  it('disables length choice and shows guidance when density or diameter is missing', () => {
    const noSpecsSpool = { ...baseSpool, can_use_by_length: false, remaining_length_mm: null, used_length_mm: null }
    render(<UseSpoolModal spool={noSpecsSpool} onClose={() => {}} onUse={vi.fn()} />)
    expect(screen.getByLabelText('By length (m)')).toBeDisabled()
    expect(screen.getByText('Set density and diameter on this filament to enter a length.')).toBeInTheDocument()
  })

  it.each([false, true])('enables length for an unmeasured spool with stale cache = %s', stale => {
    const client = new QueryClient()
    if (stale) client.setQueryData(['filaments'], [{ id: 'lib_5', density_g_cm3: null, diameter_mm: null }])
    render(<QueryClientProvider client={client}>
      <UseSpoolModal spool={{ ...baseSpool, remaining_weight_g: null, remaining_length_mm: null, used_length_mm: null }}
        onClose={() => {}} onUse={vi.fn()} />
    </QueryClientProvider>)
    expect(screen.getByLabelText('By length (m)')).toBeEnabled()
  })

  it('spools.use API sends weight_used_g for weight and length_mm for length', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) })
    vi.stubGlobal('fetch', fetchMock)

    await spoolsApi.use({ id: 12, weight_used_g: 25, notes: 'w' })
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ weight_used_g: 25, notes: 'w' })

    await spoolsApi.use({ id: 12, length_mm: 10000, notes: 'l' })
    const secondBody = JSON.parse(fetchMock.mock.calls[1][1].body)
    expect(secondBody).toEqual({ length_mm: 10000, notes: 'l' })
    expect(secondBody).not.toHaveProperty('weight_used_g')
  })

  it('shows remaining length in metres beside remaining weight on spool card and edit modal', () => {
    const noop = () => {}
    render(
      <SpoolCard
        spool={{
          id: 1,
          filament_id: 5,
          filament_brand: 'Synth',
          filament_name: 'PLA',
          filament_material: 'PLA',
          status: 'active',
          initial_weight_g: 1000,
          remaining_weight_g: 500,
          percent_remaining: 50,
          remaining_length_mm: 167642,
        } as Spool}
        onLoad={noop}
        onUnload={noop}
        onUse={noop}
        onArchive={noop}
        onEdit={noop}
        onDry={noop}
      />,
    )
    expect(screen.getByText(/500g \/ 1000g · 167\.6 m/)).toBeInTheDocument()

    cleanup()
    renderWithQueryClient(
      <EditSpoolModal
        spool={{ id: 1, filament_id: 5, initial_weight_g: 1000, remaining_weight_g: 500, remaining_length_mm: 167642 }}
        onClose={noop}
        onSave={noop}
      />,
    )
    expect(within(screen.getByRole('dialog')).getByText(/167\.6 m remaining/)).toBeInTheDocument()
  })
})
