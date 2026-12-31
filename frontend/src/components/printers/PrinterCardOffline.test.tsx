import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render as rtlRender, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import PrinterCard from './PrinterCard'
import FeedingNotice from './FeedingNotice'
import { ManagedPrinter } from '../foundry/PrinterSurfaces'
import FoundryPrinterCard from '../foundry/PrinterCard'
import { MemoryRouter } from 'react-router-dom'
import type { Printer } from '../../types/printer'
import { ActiveJobPanel, FilamentSlotsPanel, PrinterInfoPanel } from './PrinterPanels'
import displayCases from '../../../../tests/fixtures/display_state_cases.json'
import { printerStatusCases } from '../../test/printerStatusCases'
import { needsYou } from '../../utils/fleetCounts'
import { isOnline } from '../../utils/shared'
import { printJobs } from '../../api'
vi.mock('../../permissions', () => ({ canDo: () => false, canAccessPage: () => false, getCurrentUser: () => null }))
beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(new Date('2026-10-11T12:00:00Z')) })
afterEach(() => { delete document.documentElement.dataset.themeFamily; cleanup(); vi.restoreAllMocks(); vi.useRealTimers() })
const printer = {
 id: 199, name: 'Synthetic offline printer', nickname: null, model: null,
 is_active: true, api_type: null, api_host: null, has_api_key: false,
 camera_url: null, bed_temp: null, bed_target_temp: null, nozzle_temp: null,
 nozzle_target_temp: null, gcode_state: 'OFFLINE', print_stage: 'Offline',
 lights_on: null, fan_speed: null, filament_slots: [], tags: [], machine_type: null,
 last_seen: '2026-10-11T11:59:59Z',
}
const props = { allFilaments: [], spools: [], onDelete: vi.fn(), onToggleActive: vi.fn(), onUpdateSlot: vi.fn(), onEdit: vi.fn(), onSyncAms: vi.fn() }

it.each(['RUNNING', 'PAUSE'])('shows no feeding notice for a P3C during %s', gcode_state => {
 const report = { api_type: 'bambu', model: 'P3C', gcode_state, filament_slots: [{ slot_number: 1 }],
   feeding_state: 'unsupported' as const, feeding_slot: null, feeding_observed_at: null }
 expect(render(<FeedingNotice printer={report} />).container).toBeEmptyDOMElement()
})

describe.each(['classic', 'foundry'])('%s feeding status', family => {
 const missing = 'Feeding slot not reported by this printer'
 const external = 'Feeding from the external spool'
 const slots = [1, 2].map(id => ({ id, slot_number: id, filament_type: id === 1 ? 'PLA' : 'PETG', remaining: 80 }))

 it.each(['card', 'panel'])('uses the reported source on the %s', surface => {
   document.documentElement.dataset.themeFamily = family
   function ui(feeding_state?: Printer['feeding_state'], gcode_state = 'RUNNING', api_type = 'bambu', filament_slots = slots) {
     const row = { ...printer, api_type, gcode_state, filament_slots, feeding_state, feeding_slot: feeding_state === 'ams_slot' ? 2 : null }
     if (surface === 'panel') return <FilamentSlotsPanel printer={row} />
     return family === 'classic' ? <PrinterCard printer={row} {...props} />
       : <MemoryRouter><FoundryPrinterCard printer={row as Printer} /></MemoryRouter>
   }
   const view = render(ui('ams_slot'))
   if (family === 'foundry') {
     const tiles = view.container.querySelectorAll('[data-slot-state]')
     expect(tiles[0]).not.toHaveAttribute('data-slot-state', 'feeding')
     expect(tiles[1]).toHaveAttribute('data-slot-state', 'feeding')
   } else {
     expect(screen.getByText('Feeding now').parentElement).toHaveTextContent('PETG')
     view.rerender(ui('ams_slot', 'RUNNING', 'moonraker'))
     expect(screen.getByText('Feeding now').parentElement).toHaveTextContent('PETG')
   }
   view.rerender(ui('external_spool'))
   expect(screen.getByText(external)).toBeVisible()
   expect(screen.queryByText('Feeding now')).toBeNull()
   expect(view.container.querySelector('[data-slot-state="feeding"]')).toBeNull()
   for (const word of ['RUNNING', 'PAUSE']) {
     view.rerender(ui('unknown', word))
     expect(screen.getByText(missing)).toHaveAttribute('title', 'ODIN shows the feeding slot only when the printer reports it')
     expect(screen.queryByText(external)).toBeNull()
   }
   for (const quiet of [ui('none'), ui(), ui('unknown', 'IDLE'), ui('unknown', 'OFFLINE'),
     ui('unknown', 'RUNNING', 'moonraker'), ui('unknown', 'PAUSE', 'bambu', []), ui('external_spool', 'IDLE', 'bambu', [])]) {
     view.rerender(quiet)
     expect(screen.queryByText(missing)).toBeNull()
     expect(screen.queryByText(external)).toBeNull()
     expect(screen.queryByText('Feeding now')).toBeNull()
     expect(view.container.querySelector('[data-slot-state="feeding"]')).toBeNull()
   }
 })
})

it('shows the next opening or the outside-hours line only when unavailable', () => {
 const card = (availability: Printer['availability']) => <PrinterCard printer={{ ...printer, availability }} {...props} />
 const opening = new Date()
 opening.setHours(18, 15, 0, 0)
 const view = render(card({ available: false, until: opening.toISOString() }))
 expect(screen.getByText('Available from 18:15')).toBeVisible()
 view.rerender(card({ available: false, until: null }))
 expect(screen.getByText('Outside available hours')).toBeVisible()
 view.rerender(card({ available: true, until: opening.toISOString() }))
 expect(screen.queryByText(/Available from|Outside available hours/)).toBeNull()
 view.rerender(card(null))
 expect(screen.queryByText(/Available from|Outside available hours/)).toBeNull()
})

it.each(['classic', 'foundry'])('shows a known issue only while offline on the %s card and panel', family => {
 document.documentElement.dataset.themeFamily = family
 const status = (connection_issue?: Printer['connection_issue'], gcode_state = 'OFFLINE') => {
   const row = { ...printer, api_type: 'bambu', connection_issue, gcode_state }
   return <><PrinterCard printer={row} {...props} /><PrinterInfoPanel printer={row} /></>
 }
 const view = render(status('auth'))
 expect(screen.getAllByText('Offline: sign-in refused')).toHaveLength(2)
 view.rerender(status('no_free_slot'))
 expect(screen.getAllByText('Offline: no free connection')).toHaveLength(2)
 view.rerender(status())
 expect(screen.getByTestId('printer-status').textContent).toBe('Offline')
 expect(screen.queryByText(/^Offline:/)).toBeNull()
 view.rerender(status('auth', 'IDLE'))
 expect(screen.queryByText(/^Offline:/)).toBeNull()
 expect(screen.getByTestId('printer-status')).toHaveTextContent(family === 'foundry' ? 'Ready' : 'Online')
})

it.each(['classic', 'fjord', 'foundry'])('explains the planning limit once on the %s Printers card', family => {
 document.documentElement.dataset.themeFamily = family
 vi.spyOn(printJobs, 'list').mockResolvedValue([])
 function card(hours: number | null, connection_issue?: Printer['connection_issue'], online = false) {
   const row = { ...printer, connection_issue, planning_skipped_hours: hours, gcode_state: online ? 'IDLE' : 'OFFLINE' }
   const controls = <PrinterCard printer={row} {...props} />
   return family === 'foundry' ? <MemoryRouter><ManagedPrinter printer={row as Printer}>{controls}</ManagedPrinter></MemoryRouter> : controls
 }
 const view = render(card(1, 'auth'))
 expect(screen.getByTestId('printer-status')).toHaveTextContent('Offline: sign-in refused')
 const line = screen.getByText('Planning skips this printer: offline for more than 1 hour.')
 expect(line).toBeVisible()
 expect(line.closest('details')).toBeNull()
 expect(line).toHaveAttribute('role', 'status')
 view.rerender(card(72, 'no_free_slot'))
 expect(screen.getByTestId('printer-status')).toHaveTextContent('Offline: no free connection')
 expect(screen.getByText('Planning skips this printer: offline for more than 72 hours.')).toBeVisible()
 view.rerender(card(null))
 expect(screen.getByTestId('printer-status')).toHaveTextContent('Offline')
 expect(screen.queryByText(/Planning skips/)).toBeNull()
 view.rerender(card(72, null, true))
 expect(screen.queryByText(/Planning skips/)).toBeNull()
})

it('shows persisted offline immediately and restores after a persisted valid report', () => {
 const view = render(<PrinterCard printer={printer} {...props} />)
 expect(screen.getByTestId('printer-status')).toHaveTextContent('Offline')
 view.rerender(<PrinterCard printer={{ ...printer, gcode_state: 'IDLE', print_stage: 'Idle', last_seen: '2026-10-11T12:00:00Z' }} {...props} />)
 expect(screen.getByTestId('printer-status')).toHaveTextContent('Online')
})
describe.each(['classic', 'fjord'])('%s printer card', family => {
 it.each(printerStatusCases)('shows $footer in the footer for $name', ({ report, footer, badgeState }) => {
  document.documentElement.dataset.themeFamily = family
  render(<PrinterCard printer={{ ...printer, ...report }} {...props} />)
  const label = screen.getByTestId('printer-status')
  expect(label).toHaveTextContent(footer)
  expect(label.parentElement).toHaveAttribute('data-printer-state', badgeState)
  if (footer === 'Paused') {
   expect(label).toHaveClass('text-[var(--status-warning)]')
   expect(label.previousElementSibling).toHaveClass('bg-[var(--status-warning)]')
   expect(label.parentElement).not.toHaveTextContent(/Error|Printing/)
  }
  if (footer === 'Error') {
   expect(label).toHaveClass('text-[var(--status-failed)]')
   expect(label.previousElementSibling).toHaveClass('bg-[var(--status-failed)]')
  }
 })
})
it.each(displayCases)('preserves the Classic footer attribute for $api_type $gcode_state', report => {
 document.documentElement.dataset.themeFamily = 'classic'
 render(<PrinterCard printer={{ ...printer, ...report }} {...props} />)
 expect(screen.getByTestId('printer-status').parentElement).toHaveAttribute('data-printer-state', report.classic_footer)
})
it.each(printerStatusCases)('shows the Foundry label and fleet attention category for $name', ({ report, foundry }) => {
 document.documentElement.dataset.themeFamily = 'foundry'
 const current = { ...printer, ...report } as Printer
 render(<PrinterCard printer={current} {...props} />)
 const badge = screen.getByTestId('printer-status')
 expect(badge).toHaveTextContent(foundry)
 expect(badge.dataset.status === 'needsYou').toBe(isOnline(current) && needsYou(current))
 if (foundry === report.gcode_state) expect(badge).toHaveAttribute('data-status', 'neutral')
})
it.each(['compact', 'full'] as const)('shows linked notices and restores the fault badge on the %s Foundry card', slotVariant => {
 document.documentElement.dataset.themeFamily = 'foundry'
 const notice = { code: '05010400_00030002', severity: 'info', message: 'Lubricate the rods',
   wiki_url: 'https://e.bambulab.com/index.php?e=0501040000030002&d=094&s=device_hms&lang=en' }
 const idle = { ...printer, api_type: 'bambu', gcode_state: 'FINISH', hms_errors: JSON.stringify([notice]) } as Printer
 const card = (p: Printer) => <MemoryRouter><FoundryPrinterCard printer={p} slotVariant={slotVariant} /></MemoryRouter>
 const view = render(card(idle))
 expect(screen.getByRole('heading', {name: 'Printer notices'})).toBeVisible()
 expect(screen.getByText(notice.message)).toBeVisible()
 expect(screen.getByRole('link', {name: 'Bambu troubleshooting'})).toHaveAttribute('href', notice.wiki_url)
 expect(screen.getByText('Ready')).toHaveAttribute('data-status', 'ready')
 view.rerender(card({...idle, hms_errors: JSON.stringify([notice, {severity:'error', code:'fault'}])}))
 expect(screen.getByText('Needs you')).toHaveAttribute('data-status', 'needsYou')
 expect(screen.getByText(notice.message)).toBeVisible()
})

it('expires a silent printer at the heartbeat boundary regardless of retained print state', () => {
 render(<PrinterCard printer={{ ...printer, gcode_state: 'RUNNING', last_seen: '2026-10-11T11:58:30Z' }} {...props} />)
 expect(screen.getByTestId('printer-status')).toHaveTextContent('Offline')
})
it('shows active print progress and remaining time on the printer card', () => {
 render(<PrinterCard printer={{ ...printer, gcode_state: 'RUNNING', mc_percent: 37, mc_remaining_time: 125 }} {...props} />)
 expect(screen.getByRole('progressbar', { name: 'Print progress' })).toHaveAttribute('aria-valuenow', '37')
 expect(screen.getByText('2h 5m left')).toBeInTheDocument()
})
it('does not present stale progress as an active print while offline', () => {
 render(<PrinterCard printer={{ ...printer, mc_percent: 37, mc_remaining_time: 125 }} {...props} />)
 expect(screen.queryByRole('progressbar', { name: 'Print progress' })).not.toBeInTheDocument()
 expect(screen.queryByText('2h 5m left')).not.toBeInTheDocument()
})
it.each([
 { display: 'Class project', file: 'printer-file.3mf', expected: 'Class project' },
 { display: null, file: 'printer-file.3mf', expected: 'printer-file.3mf' },
 { display: '   ', file: 'printer-file.3mf', expected: 'printer-file.3mf' },
 { display: null, file: null, expected: 'Unnamed print' },
 { display: null, file: 'odin-dispatch-abcd-1234.gcode', expected: 'Unnamed print' },
])('resolves the active print name from display name and printer file: $expected', ({ display, file, expected }) => {
 render(<PrinterCard printer={{ ...printer, gcode_state: 'RUNNING', current_print_display_name: display, gcode_file: file }} {...props} />)
 expect(screen.getByText(expected)).toBeInTheDocument()
})
it('shares measured progress with the camera current-job panel and hides it when heartbeat expires', () => {
 const active = { ...printer, gcode_state: 'PAUSE', mc_percent: 0, mc_remaining_time: 59.6 }
 const view = render(<ActiveJobPanel printer={active} />)
 expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '0')
 expect(screen.getByText('1h 0m left')).toBeInTheDocument()
 view.rerender(<ActiveJobPanel printer={{ ...active, last_seen: '2026-10-11T11:58:30Z' }} />)
 expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
 expect(screen.queryByText('Current Job')).not.toBeInTheDocument()
})
it('does not invent progress when active printer telemetry is absent', () => {
 render(<PrinterCard printer={{ ...printer, gcode_state: 'RUNNING' }} {...props} />)
 expect(screen.getByText('Progress unknown')).toBeInTheDocument()
 expect(screen.getByText('Time remaining unknown')).toBeInTheDocument()
 expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
})
it('renders H2D badge, dual nozzle temperatures and external-spool zero measurements', () => {
 render(<PrinterCard printer={{ ...printer, machine_type: 'H2D', gcode_state: 'IDLE', nozzle_temp: 210, nozzle_target_temp: 220, h2d_nozzles: { nozzle_1: { temp: 190, target: 200 } }, external_spools: { left: { color: '#ff0000', material: 'PLA', remain_percent: 0 }, right: { color: '#00ff00', material: 'PETG', remain_percent: 75 } } }} {...props} />)
 expect(screen.getByText('H2D')).toBeInTheDocument()
 expect(screen.getByTitle('Left Nozzle')).toHaveTextContent('L 210°/220°')
 expect(screen.getByTitle('Right Nozzle')).toHaveTextContent('R 190°/200°')
 expect(screen.getByText('Ext-L')).toBeInTheDocument()
 expect(screen.getByText('Ext-R')).toBeInTheDocument()
 expect(screen.getByText('0%')).toBeInTheDocument()
 expect(screen.getByText('75%')).toBeInTheDocument()
})
it('does not expose light controls when printer editing is denied', () => {
 render(<PrinterCard printer={{ ...printer, api_type: 'bambu', gcode_state: 'IDLE', lights_on: false }} {...props} />)
 expect(screen.queryByRole('button', { name: 'Turn lights on' })).not.toBeInTheDocument()
})
it('does not expose active printer speed controls when printer editing is denied', () => {
 render(<PrinterCard printer={{ ...printer, api_type: 'bambu', gcode_state: 'RUNNING' }} {...props} />)
 expect(screen.queryByTitle('Silent')).not.toBeInTheDocument()
 expect(screen.queryByRole('slider', { name: 'Print speed mode' })).not.toBeInTheDocument()
})

function render(ui: Parameters<typeof rtlRender>[0]) {
 const client = new QueryClient({defaultOptions:{queries:{retry:false}}})
 return rtlRender(ui, {wrapper:({children})=><QueryClientProvider client={client}>{children}</QueryClientProvider>})
}
vi.mock('../../api/printerMaintenance',()=>({printerMaintenance:{get:vi.fn().mockResolvedValue({state:'ok',note:'',set_by:null,set_by_name:null,set_at:null})}}))

it.each([['RUNNING', 'Printing'], ['PAUSED', 'Needs you'], ['IDLE', 'Ready'], ['OFFLINE', 'Offline']])('uses the shared Foundry badge for %s on the printers page card', (state, label) => {
 document.documentElement.dataset.themeFamily = 'foundry'
 render(<PrinterCard printer={{ ...printer, gcode_state: state }} {...props} />)
 expect(screen.getByTestId('printer-status')).toHaveTextContent(label)
 expect(screen.getByTestId('printer-status')).toHaveClass('foundry-status')
})

it.each(['classic', 'foundry'])('shows the H3C rack and its ODIN slot on the %s card', family => {
 document.documentElement.dataset.themeFamily = family
 const rows = [{ nozzle_id: 23, position: 8, side: 'rack', type: 'HT01', diameter: 0.4, present: true, mounted: true, virtual_slot_id: 248 }]
 const rackPrinter = { ...printer, api_type: 'bambu', model: 'H3C', gcode_state: 'RUNNING', feeding_slot: 8, installed_nozzles: rows, filament_slots: [{ id: 8, slot_number: 8, filament_type: 'PETG', color_hex: '112233', remaining: 80, rack_filament: { id: 248, type: 'TPU' } }] }
 render(family === 'classic' ? <PrinterCard printer={rackPrinter} {...props} /> : <MemoryRouter><FoundryPrinterCard printer={rackPrinter as Printer} /></MemoryRouter>)
 expect(screen.queryByText(/Experimental/i)).not.toBeInTheDocument()
 expect(screen.getByRole('region', { name: 'Nozzle rack' })).toHaveTextContent('Position 8 · TPU 2.85 mm (HT01) · 0.4 mm')
 expect(screen.queryByText(/No AMS connected|AMS status unknown/)).not.toBeInTheDocument()
 expect(screen.getAllByText(/\bPETG\b/)).toHaveLength(1)
 expect(screen.getAllByText(/Hand-fed at the tool: TPU/)).toHaveLength(1)
 expect(screen.getByRole('region', { name: 'Nozzle rack' })).toHaveTextContent('In use · In the tool head')
 const row = screen.getByRole('listitem')
 expect(row).toHaveTextContent('PETG')
 if (family === 'classic') {
   expect(row.querySelector('[aria-label="80% remaining"]')).toBeInTheDocument()
   expect(row.querySelector('circle[stroke="#112233"]')).toBeInTheDocument()
 } else {
   expect(row).toHaveTextContent('80%')
   expect(row).toHaveTextContent('#112233')
 }
})


it('shows all nine synced Foundry positions before a nozzle report', () => {
 const slots = Array.from({length: 9}, (_, i) => ({ slot_number: i + 1, filament_type: 'PLA', remaining: i + 10, color_hex: 'AE835B' }))
 render(<MemoryRouter><FoundryPrinterCard printer={{...printer, model: 'H3C', api_type: 'bambu', filament_slots: slots} as Printer} /></MemoryRouter>)
 const rows = screen.getAllByRole('listitem')
 expect(rows).toHaveLength(9)
 rows.forEach((row, i) => {
   expect(row).toHaveTextContent(`Position ${i + 1}`)
   expect(row).toHaveTextContent('PLA')
   expect(row).toHaveTextContent(`${i + 10}%`)
 })
})

it.each(['classic', 'foundry'])('shows the synthetic P3C and its mounted tool in %s', family => {
 const synthetic = {
   id: 9, name: 'Synthetic', model: 'P3C', api_type: 'bambu', support_level: 'experimental',
   gcode_state: 'RUNNING', feeding_state: 'unsupported' as const, feeding_slot: null, feeding_observed_at: null,
   ams_humidity: { level: 2, percent: 36 },
   ams_drying: [{ unit: 0, status: 'drying' as const, minutes_left: 200, target_temp_c: 65, filament: 'PETG' }],
   installed_nozzles: Array.from({ length: 7 }, (_, i) => ({
     side: 'rack', position: i + 1, nozzle_id: i + 16, mounted: i === 3, diameter: 0.4,
   })),
   filament_slots: Array.from({ length: 7 }, (_, i) => ({ id: i + 1, slot_number: i + 1, filament_type: i % 2 ? 'PLA' : 'PETG', color_hex: `11223${i}` })),
 }
 const rackPrinter = { ...printer, ...synthetic }
 render(family === 'classic' ? <PrinterCard printer={rackPrinter} {...props} /> : <MemoryRouter><FoundryPrinterCard printer={rackPrinter as Printer} /></MemoryRouter>)
 const rack = screen.getByRole('region', { name: 'Nozzle rack' })
 const rows = rack.querySelectorAll('li')
 expect(screen.queryByText('Feeding slot not reported by this printer')).toBeNull()
 expect(screen.queryByText('Feeding now')).toBeNull()
 expect(rows).toHaveLength(7)
 rows.forEach((row, i) => {
   expect(row).toHaveTextContent(`Position ${i + 1}`)
   expect(row).toHaveTextContent(i % 2 ? 'PLA' : 'PETG')
   if (family === 'classic') expect(row.querySelector(`circle[stroke="#11223${i}"]`)).toBeInTheDocument()
   else expect(row).toHaveTextContent(`#11223${i}`)
 })
 expect(rack).toHaveTextContent('Humidity level 2 · 36%')
 expect(screen.getByText(/Drying, 3 h 20 min left/)).toBeInTheDocument()
 expect(rack.querySelectorAll('li')[3]).toHaveTextContent('In the tool head')
 expect(screen.getByText('Experimental')).toBeInTheDocument()
 expect(screen.getByText(/monitor the P3C.*cannot send prints/)).toBeInTheDocument()
 expect(screen.queryByTestId('experimental-opt-in')).not.toBeInTheDocument()
})

it('shows drying on a printer detail panel even before the slot list arrives', () => {
 render(<FilamentSlotsPanel printer={{ ...printer, ams_drying: [{ unit: 0, status: 'cooling' }] }} />)
 expect(screen.getByRole('status')).toHaveTextContent('AMS 1 · Cooling after drying')
})
