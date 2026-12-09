// B217 c: used length is shown beside remaining length on the spool card, the spool modals and the
// scan view, and only when the server derived it (the filament has a density and a diameter).
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { printers, spools } from '../../api'
import QRScannerModal from './QRScannerModal'
import SpoolCard from './SpoolCard'
import { EditSpoolModal } from './SpoolEditModals'
import { UseSpoolModal } from './SpoolModals'
import { usedLengthText } from './spoolLength'
import type { Spool } from '../../types'

vi.mock('../../api/inventory', async () => {
  const actual = await vi.importActual<typeof import('../../api/inventory')>('../../api/inventory')
  return { ...actual, customFields: { list: vi.fn().mockResolvedValue([]) } }
})
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ id: 1, role: 'operator', group_id: null }) }))
vi.mock('./PurchaseEvidenceModal', () => ({
  default: () => null,
  PurchaseFields: () => null,
  PURCHASE_CURRENCIES: ['USD'],
  validPurchaseDecimal: () => true,
  purchaseAudience: () => 'operator:1',
}))

afterEach(() => { cleanup(); vi.restoreAllMocks() })

const noop = () => {}
// 1000 g roll, 750 g left: 251.5 m remaining and 83.8 m used at 1.24 g/cm3 and 1.75 mm.
const withLength = {
  id: 1, filament_id: 5, filament_brand: 'Synth', filament_name: 'PLA Blue', filament_material: 'PLA', status: 'active',
  initial_weight_g: 1000, remaining_weight_g: 750, percent_remaining: 75,
  can_use_by_length: true, remaining_length_mm: 251463, used_length_mm: 83821,
}
// The same roll on a filament without density or diameter: the server sends no lengths.
const withoutLength = { ...withLength, can_use_by_length: false, remaining_length_mm: null, used_length_mm: null }

function mount(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}
function card(spool: unknown) {
  return <SpoolCard spool={spool as Spool} onLoad={noop} onUnload={noop} onUse={noop} onArchive={noop} onEdit={noop} onDry={noop} />
}

describe('used length beside remaining length', () => {
  it('formats metres to one decimal and is empty without a value', () => {
    expect(usedLengthText({ used_length_mm: 83821 })).toBe(' · 83.8 m used')
    expect(usedLengthText({ used_length_mm: 0 })).toBe(' · 0.0 m used')
    expect(usedLengthText({ used_length_mm: null })).toBe('')
    expect(usedLengthText({})).toBe('')
  })

  it('spool card', () => {
    mount(card(withLength))
    expect(screen.getByText('750g / 1000g · 251.5 m · 83.8 m used')).toBeInTheDocument()
    cleanup()
    mount(card(withoutLength))
    expect(screen.getByText('750g / 1000g')).toBeInTheDocument()
    expect(screen.queryByText(/m used/)).not.toBeInTheDocument()
  })

  it('edit spool modal', () => {
    mount(<EditSpoolModal spool={withLength} onClose={noop} onSave={noop} />)
    expect(within(screen.getByRole('dialog')).getByText(/251\.5 m remaining · 83\.8 m used/)).toBeInTheDocument()
    cleanup()
    mount(<EditSpoolModal spool={withoutLength} onClose={noop} onSave={noop} />)
    expect(within(screen.getByRole('dialog')).queryByText(/m used/)).not.toBeInTheDocument()
  })

  it('use spool modal', () => {
    mount(<UseSpoolModal spool={withLength} onClose={noop} onUse={noop} />)
    expect(screen.getByText('Current: 750g · 251.5 m remaining · 83.8 m used')).toBeInTheDocument()
    cleanup()
    mount(<UseSpoolModal spool={withoutLength} onClose={noop} onUse={noop} />)
    expect(screen.getByText('Current: 750g remaining')).toBeInTheDocument()
    expect(screen.queryByText(/m used/)).not.toBeInTheDocument()
  })

  it.each([
    ['with density and diameter', { remaining_length_mm: 251463, used_length_mm: 83821 }, /750g · 251\.5 m · 83\.8 m used/],
    ['without density or diameter', { remaining_length_mm: null, used_length_mm: null }, /750g$/],
  ])('scan view %s', async (_name, lengths, expected) => {
    vi.spyOn(printers, 'list').mockResolvedValue([])
    vi.spyOn(spools, 'lookup').mockResolvedValue({
      id: 87, qr_code: 'SPL-87', brand: 'Synth', name: 'PLA Blue', material: 'PLA', color_hex: null,
      remaining_weight: 750, initial_weight: 1000, custom_fields: {}, ...lengths,
    } as any)
    mount(<QRScannerModal isOpen onClose={noop} />)
    fireEvent.change(await screen.findByPlaceholderText(/SPL-/i), { target: { value: 'SPL-87' } })
    fireEvent.click(screen.getByRole('button', { name: /look up/i }))
    const line = (await screen.findByText('PLA Blue')).parentElement!.querySelector('.text-sm')!
    expect(line.textContent?.trim()).toMatch(expected)
    if (lengths.used_length_mm == null) expect(line).not.toHaveTextContent('m used')
  })
})
