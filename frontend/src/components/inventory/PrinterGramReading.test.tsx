import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import wire from '../../test-fixtures/printer-tray-grams-wire.json'
import FilamentSlotEditor from '../printers/FilamentSlotEditor'
import SlotTile from '../foundry/SlotTile'
import SpoolCard from './SpoolCard'

vi.mock('./PurchaseEvidenceModal', () => ({ default: () => null }))
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'admin' }) }))

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  delete document.documentElement.dataset.themeFamily
})

it.each(['classic', 'foundry', 'fjord'])('shows the counts and age on the slot and spool in %s', family => {
  document.documentElement.dataset.themeFamily = family
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-11-21T12:07:00Z'))
  const noop = () => {}
  const spool = { ...wire.spool, status: 'active', qr_code: 'SPL-56', filament_name: 'Test PLA' }
  const views = (disagrees: boolean) => {
    const reading = { ...wire.slot.printer_reading, disagrees }
    return <>
      <FilamentSlotEditor slot={{ ...wire.slot, printer_reading: reading }} rack printerId={1} allFilaments={[]} spools={[]} onSave={noop} />
      <SpoolCard spool={{ ...spool, printer_reading: reading } as any} onLoad={noop} onUnload={noop}
        onUse={noop} onArchive={noop} onEdit={noop} onDry={noop} />
    </>
  }
  const view = render(views(true))
  expect(screen.getAllByText(/^Printer reports 963 g/)).toHaveLength(2)
  expect(screen.getAllByText('7 minutes ago')).toHaveLength(2)
  expect(screen.getAllByText('Counts differ. ODIN shows 40 g and the printer reports 963 g.')).toHaveLength(2)
  view.rerender(views(false))
  expect(screen.queryByText(/^Counts differ/)).toBeNull()
  expect(screen.getAllByText(/^Printer reports 963 g/)).toHaveLength(2)
})


it('renders the printer count, age and disagreement on the Foundry SlotTile', () => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-11-21T12:07:00Z'))
  render(<SlotTile slot={wire.slot} />)
  expect(screen.getByText(/^Printer reports 963 g/)).toBeVisible()
  expect(screen.getByText('7 minutes ago')).toBeVisible()
  expect(screen.getByText('Counts differ. ODIN shows 40 g and the printer reports 963 g.')).toBeVisible()
})

it.each(['classic', 'foundry', 'fjord'])('labels a saved slot the printer no longer reports in %s', family => {
  document.documentElement.dataset.themeFamily = family
  const slot = { ...wire.slot, reported_by_printer: false }
  render(<>
    <FilamentSlotEditor slot={slot} printerId={1} allFilaments={[]} spools={[]} onSave={() => {}} />
    <SlotTile slot={slot} variant="compact" />
  </>)
  expect(screen.getAllByText('Not reported by the printer')).toHaveLength(2)
  expect(screen.queryByText('Loaded')).toBeNull()
})
