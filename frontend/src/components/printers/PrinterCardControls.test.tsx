import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { PrintControls, PrintControlsProvider } from './PrintControls'
import EmergencyStop from './EmergencyStop'
import PrinterCard from './PrinterCard'
import { MemoryRouter } from 'react-router-dom'
import FoundryPrinterCard from '../foundry/PrinterCard'
import NeedsYouBanner from '../foundry/NeedsYouBanner'
import PrinterRows, { Fleet } from '../foundry/PrinterRows'
import { ManagedPrinter, ManagedRows, PrinterDetailOverview } from '../foundry/PrinterSurfaces'
import faultSource from './FaultActions.tsx?raw'

const state = vi.hoisted(() => ({ user: { id: 3, username: 'synthetic', role: 'operator', group_id: 1 } as any, allowed: true, alertsPage: false, alerts: vi.fn(), prints: vi.fn(), fetch: vi.fn(), lights: vi.fn(), speed: vi.fn() }))
vi.mock('../../permissions', () => ({ canDo: () => state.allowed, canAccessPage: () => state.alertsPage, getCurrentUser: () => state.user }))
vi.mock('../../api', async (original) => ({ ...await original<any>(), fetchAPI: state.fetch, printers: { toggleLights: state.lights, setSpeed: state.speed }, alerts: { list: state.alerts }, printJobs: { list: state.prints } }))
const printer = {
 id: 199, org_id: 1, name: 'Synthetic control', nickname: null, model: null, is_active: true,
 api_type: 'bambu', api_host: '192.0.2.1', has_api_key: true, camera_url: null,
 bed_temp: 60, bed_target_temp: 60, nozzle_temp: 210, nozzle_target_temp: 220,
 gcode_state: 'RUNNING', print_stage: 'Printing', lights_on: false,
 filament_slots: [], tags: [], machine_type: null, last_seen: new Date().toISOString(),
}
const props = { allFilaments: [], spools: [], onDelete: vi.fn(), onToggleActive: vi.fn(), onUpdateSlot: vi.fn(), onEdit: vi.fn(), onSyncAms: vi.fn() }
beforeEach(() => {
 state.user = { id: 3, username: 'synthetic', role: 'operator', group_id: 1 }; state.allowed = true
 state.alertsPage = false; state.alerts.mockReset().mockResolvedValue([]); state.prints.mockReset().mockResolvedValue([])
 state.lights.mockReset().mockResolvedValue({ lights_on: true }); state.speed.mockReset().mockResolvedValue({ success: true })
})
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals() })

it.each(['Classic', 'Foundry', 'Foundry row', 'Foundry detail'])('%s links an admin to recovery on the printer', card => {
 state.user.role = 'admin'
 const target = { ...printer, dispatch_needs_recovery: true }
 render(<MemoryRouter>{card === 'Classic' ? <PrinterCard printer={target} {...props} />
   : card === 'Foundry' ? <ManagedPrinter printer={target as any}>{null}</ManagedPrinter>
   : card === 'Foundry row' ? <ManagedRows printers={[target as any]} />
   : <PrinterDetailOverview printer={target as any} />}</MemoryRouter>)
 const link = screen.getByRole('link', { name: 'Dispatch recovery panel' })
 expect(link).toHaveAttribute('href', '/printers/199#dispatch-recovery')
 expect(link.closest('details')).toBeNull()
})

it.each(['card', 'rows'])('hides recovery by default on standalone Foundry %s', surface => {
 state.user.role = 'admin'
 const target = { ...printer, dispatch_needs_recovery: true }
 render(<MemoryRouter>{surface === 'card' ? <FoundryPrinterCard printer={target as any} />
   : <PrinterRows printers={[target as any]} />}</MemoryRouter>)
 expect(screen.queryByText('Dispatch recovery panel')).toBeNull()
})

it('keeps recovery off Foundry dashboard cards and rows', () => {
 state.user.role = 'admin'
 const target = { ...printer, dispatch_needs_recovery: true }
 render(<MemoryRouter><Fleet printers={[target as any]} /></MemoryRouter>)
 expect(screen.queryByText('Dispatch recovery panel')).toBeNull()
})

function selectSpeed(level = 3) {
 fireEvent.change(screen.getByRole('slider', { name: 'Print speed mode' }), { target: { value: String(level) } })
 fireEvent.click(screen.getByRole('button', { name: 'Apply speed' }))
}

it.each(['permission', 'viewer', 'foreign-shared', 'offline', 'expired', 'wrong-protocol', 'no-connection', 'unknown-owner'])('hides mutations for %s while retaining temperature readings', (reason) => {
 let target: any = { ...printer, last_seen: new Date().toISOString() }
 if (reason === 'permission') state.allowed = false
 if (reason === 'viewer') state.user.role = 'viewer'
 if (reason === 'foreign-shared') target = { ...target, org_id: 2, shared: true }
 if (reason === 'offline') target.gcode_state = 'OFFLINE'
 if (reason === 'expired') target.last_seen = new Date(Date.now() - 120000).toISOString()
 if (reason === 'wrong-protocol') target.api_type = 'moonraker'
 if (reason === 'no-connection') target.has_api_key = false
 if (reason === 'unknown-owner') delete target.org_id
 render(<PrinterCard printer={target} {...props} />)
 expect(screen.queryByRole('button', { name: 'Turn lights on' })).not.toBeInTheDocument()
 expect(screen.queryByRole('slider', { name: 'Print speed mode' })).not.toBeInTheDocument()
 expect(screen.getByText(/210°/)).toBeInTheDocument()
 expect(state.lights).not.toHaveBeenCalled(); expect(state.speed).not.toHaveBeenCalled()
})

it.each([{ role: 'operator', group_id: 1, org_id: 1 }, { role: 'admin', group_id: null, org_id: 2 }, { role: 'operator', group_id: 1, org_id: null }])('allows the backend owner/global/unscoped contract %j', async ({ role, group_id, org_id }) => {
 state.user = { ...state.user, role, group_id }
 render(<PrinterCard printer={{ ...printer, org_id, last_seen: new Date().toISOString() }} {...props} />)
 fireEvent.click(screen.getByRole('button', { name: 'Turn lights on' }))
 await waitFor(() => expect(state.lights).toHaveBeenCalledExactlyOnceWith(199))
 expect(await screen.findByRole('status')).toHaveTextContent('Command accepted; printer confirmation pending')
})

it('sends speed once and preserves physical confirmation as pending', async () => {
 render(<PrinterCard printer={{ ...printer, last_seen: new Date().toISOString() }} {...props} />)
 selectSpeed()
 expect(state.speed).toHaveBeenCalledExactlyOnceWith(199, 3)
 expect(await screen.findByRole('status')).toHaveTextContent('Command accepted; printer confirmation pending')
})

it.each(['lights', 'speed'])('shows unconfirmed %s receipt without claiming execution', async (action) => {
 state[action].mockResolvedValue(undefined)
 render(<PrinterCard printer={{ ...printer, last_seen: new Date().toISOString() }} {...props} />)
 if (action === 'lights') fireEvent.click(screen.getByRole('button', { name: 'Turn lights on' })); else selectSpeed()
 expect(await screen.findByRole('status')).toHaveTextContent('Command not confirmed')
})

it.each(['lights', 'speed'])('catches failed %s responses without exposing their contents', async (action) => {
 state[action].mockRejectedValue(new Error('synthetic-private-marker'))
 render(<PrinterCard printer={{ ...printer, last_seen: new Date().toISOString() }} {...props} />)
 if (action === 'lights') fireEvent.click(screen.getByRole('button', { name: 'Turn lights on' })); else selectSpeed()
 expect(await screen.findByRole('status')).toHaveTextContent('Command not confirmed')
 expect(screen.queryByText(/synthetic-private-marker/)).not.toBeInTheDocument()
})

it.each(['permission', 'role', 'heartbeat'])('rechecks %s at click even without rerender', (reason) => {
 vi.useFakeTimers(); vi.setSystemTime(new Date('2026-10-11T12:00:00Z'))
 render(<PrinterCard printer={{ ...printer, last_seen: '2026-10-11T11:59:59Z' }} {...props} />)
 fireEvent.change(screen.getByRole('slider', { name: 'Print speed mode' }), { target: { value: '3' } })
 const button = screen.getByRole('button', { name: 'Apply speed' })
 if (reason === 'permission') state.allowed = false
 if (reason === 'role') state.user.role = 'viewer'
 if (reason === 'heartbeat') vi.setSystemTime(new Date('2026-10-11T12:02:00Z'))
 fireEvent.click(button)
 expect(state.speed).not.toHaveBeenCalled()
})

it('prevents duplicate or overlapping controls while a command is pending', async () => {
 let resolve: any
 state.lights.mockImplementation(() => new Promise(r => { resolve = r }))
 render(<PrinterCard printer={{ ...printer, last_seen: new Date().toISOString() }} {...props} />)
 const light = screen.getByRole('button', { name: 'Turn lights on' })
 fireEvent.click(light); fireEvent.click(light); selectSpeed()
 expect(state.lights).toHaveBeenCalledTimes(1); expect(state.speed).not.toHaveBeenCalled()
 await act(async () => resolve({ lights_on: true }))
 expect(screen.getByRole('status')).toHaveTextContent('Command accepted')
})

it.each(['unmount', 'principal', 'printer'])('ignores command completion after %s changes', async (change) => {
 let resolve: any
 state.speed.mockImplementation(() => new Promise(r => { resolve = r }))
 const view = render(<PrinterCard printer={{ ...printer, last_seen: new Date().toISOString() }} {...props} />)
 selectSpeed()
 if (change === 'unmount') view.unmount()
 if (change === 'principal') { state.user = { ...state.user, id: 4 }; view.rerender(<PrinterCard printer={printer} {...props} />) }
 if (change === 'printer') view.rerender(<PrinterCard printer={{ ...printer, id: 200 }} {...props} />)
 await act(async () => resolve({ success: true }))
 expect(screen.queryByText(/Command accepted/)).not.toBeInTheDocument()
})

it('keeps idle light control available while hiding idle speed control', () => {
 render(<PrinterCard printer={{ ...printer, gcode_state: 'IDLE', last_seen: new Date().toISOString() }} {...props} />)
 expect(screen.getByRole('button', { name: 'Turn lights on' })).toBeInTheDocument()
 expect(screen.queryByRole('slider', { name: 'Print speed mode' })).not.toBeInTheDocument()
})
it('provides a discrete speed slider and shows only the printer-reported percentage', () => {
 render(<PrinterCard printer={{ ...printer, speed_level: 2, speed_percent: 100, last_seen: new Date().toISOString() }} {...props} />)
 expect(screen.getByRole('slider', { name: 'Print speed mode' })).toHaveValue('2')
 expect(screen.getByText('Last reported speed: 100%')).toBeInTheDocument()
})
it.each([1,2,3,4])('applies protocol mode %s only after explicit Apply, without changing reported telemetry', async level => {
 render(<PrinterCard printer={{ ...printer, speed_level: 2, speed_percent: 100, last_seen: new Date().toISOString() }} {...props} />)
 fireEvent.change(screen.getByRole('slider', { name: 'Print speed mode' }), { target: { value: String(level) } })
 expect(state.speed).not.toHaveBeenCalled()
 fireEvent.click(screen.getByRole('button', { name: 'Apply speed' }))
 expect(state.speed).toHaveBeenCalledExactlyOnceWith(199, level)
 expect(await screen.findByRole('status')).toHaveTextContent('Command accepted; printer confirmation pending')
 expect(screen.getByText('Last reported speed: 100%')).toBeInTheDocument()
 expect(screen.getByText('Last reported mode: Standard')).toBeInTheDocument()
})
it('keeps absent observations unknown and requires explicit Apply for its selected default', async () => {
 render(<PrinterCard printer={{ ...printer, last_seen: new Date().toISOString() }} {...props} />)
 expect(screen.getByText('Reported speed unknown')).toBeInTheDocument()
 expect(screen.getByText('Printer speed mode unknown')).toBeInTheDocument()
 expect(state.speed).not.toHaveBeenCalled()
 fireEvent.click(screen.getByRole('button', { name: 'Apply speed' }))
 expect(state.speed).toHaveBeenCalledExactlyOnceWith(199, 2)
 expect(await screen.findByRole('status')).toHaveTextContent('Command accepted')
 expect(screen.getByText('Reported speed unknown')).toBeInTheDocument()
})
it('shows measured zero and read-only reported speed to a viewer', () => {
 state.user.role = 'viewer'
 render(<PrinterCard printer={{ ...printer, speed_level: 1, speed_percent: 0, last_seen: new Date().toISOString() }} {...props} />)
 expect(screen.getByText('Last reported speed: 0%')).toBeInTheDocument()
 expect(screen.getByText('Last reported mode: Silent')).toBeInTheDocument()
 expect(screen.queryByRole('slider')).not.toBeInTheDocument()
})
it.each(['principal','printer'])('does not reuse a selected draft after %s changes', change => {
 const view = render(<PrinterCard printer={{ ...printer, last_seen: new Date().toISOString() }} {...props} />)
 fireEvent.change(screen.getByRole('slider'), { target: { value: '4' } })
 if (change === 'principal') state.user = { ...state.user, id: 4 }
 view.rerender(<PrinterCard printer={{ ...printer, id: change === 'printer' ? 200 : 199, last_seen: new Date().toISOString() }} {...props} />)
 expect(screen.getByRole('slider')).toHaveValue('2')
 expect(state.speed).not.toHaveBeenCalled()
})

function render(ui: Parameters<typeof rtlRender>[0]) {
 const client = new QueryClient({defaultOptions:{queries:{retry:false}}})
 return rtlRender(ui, {wrapper:({children})=><QueryClientProvider client={client}>{children}</QueryClientProvider>})
}
vi.mock('../../api/printerMaintenance',()=>({printerMaintenance:{get:vi.fn().mockResolvedValue({state:'ok',note:'',set_by:null,set_by_name:null,set_at:null})}}))

it('wraps status and speed rows with readable secondary text and a card-sized slot grid', () => {
 render(<PrinterCard printer={printer} {...props} />)
 expect(screen.getByTestId('filament-slot-grid')).toHaveClass('filament-slot-grid', 'min-w-0')
 expect(screen.getByText('Progress unknown').parentElement).toHaveClass('flex-wrap', 'text-[var(--brand-text-secondary)]')
 for (const text of ['Time remaining unknown', 'Reported speed unknown', 'Printer speed mode unknown', 'Data']) {
  expect(screen.getByText(text)).toHaveClass('text-[var(--brand-text-secondary)]')
 }
 expect(screen.getByText('Ludicrous').parentElement).toHaveClass('flex-wrap', 'gap-x-3', 'text-[var(--brand-text-secondary)]')
})

it.each([['bambu', 'PREPARE'], ['moonraker', 'HEATING'], ['moonraker', 'ONPAUSE']])(
 'hides print commands for %s %s while the controls poll still reports RUNNING', async (api_type, gcode_state) => {
  const polled = { ...printer, api_type, last_seen: new Date().toISOString() }
  state.fetch.mockResolvedValue([polled])
  const view = render(<PrintControlsProvider><PrinterCard printer={polled} {...props} /></PrintControlsProvider>)
  expect(await screen.findByRole('button', { name: 'Pause' })).toBeVisible()
  view.rerender(<PrintControlsProvider><PrinterCard printer={{ ...polled, gcode_state }} {...props} /></PrintControlsProvider>)
  expect(screen.queryByRole('button', { name: /^(Pause|Resume|Stop|Apply speed)$/ })).toBeNull()
 })

it.each([false, true])('gates a firmware-paused CC2 on experimental opt-in (%s)', async enabled => {
 const target = { ...printer, api_type: 'elegoo_cc2', experimental_actions_enabled: enabled,
   gcode_state: 'PAUSED', display_state: 'printing', last_seen: new Date().toISOString() }
 state.fetch.mockReset().mockImplementation(async path => path === '/printers' ? [target] : { success: true })
 render(<PrintControlsProvider><PrintControls printer={target} /></PrintControlsProvider>)
 if (enabled) {
  fireEvent.click(await screen.findByRole('button', { name: 'Resume' }))
  expect(state.fetch).toHaveBeenCalledWith('/printers/199/resume', { method: 'POST' })
 } else {
  expect(await screen.findByText(/A platform administrator can enable/)).toBeVisible()
  expect(screen.queryByRole('button')).toBeNull()
 }
})

it('keeps controls for a raw running print with an attention display state', async () => {
 const target = { ...printer, display_state: 'needs_attention', last_seen: new Date().toISOString() }
 state.fetch.mockResolvedValue([target])
 render(<PrintControlsProvider><PrinterCard printer={target} {...props} /></PrintControlsProvider>)
 expect(await screen.findByRole('button', { name: 'Pause' })).toBeVisible()
 expect(screen.getByRole('button', { name: 'Stop' })).toBeVisible()
})

it.each([['RUNNING', 'Pause', 'amber'], ['PAUSE', 'Resume', 'green']])('uses contrasting button colours for %s prints', async (gcode_state, action, color) => {
 const target = { ...printer, gcode_state, last_seen: new Date().toISOString() }
 state.fetch.mockResolvedValue([target])
 render(<PrintControlsProvider><PrinterCard printer={target} {...props} /></PrintControlsProvider>)
 const card = within(screen.getByTestId('printer-card'))
 expect(await card.findByRole('button', { name: action })).toHaveClass('text-white', `bg-${color}-700`, `hover:bg-${color}-800`)
 const stop = card.getByRole('button', { name: 'Stop' })
 expect(stop).toHaveClass('text-white', 'bg-red-700', 'hover:bg-red-800')
 fireEvent.click(stop)
 const confirm = card.getByRole('button', { name: 'Confirm Stop' })
 expect(confirm).toHaveClass('text-white', 'bg-red-700', 'hover:bg-red-800')
 expect(confirm).not.toHaveClass('animate-pulse')
})

it.each(['Classic', 'Foundry'].flatMap(card => [
 ['viewer', 'Pause, Resume and Stop need the operator role.'],
 ['list error', 'Printer status unavailable. Controls will return when ODIN can reach the server.'],
 ['operator', 'Your role is not allowed to control prints. An administrator can change this in Settings.'],
 ['admin', 'Your role is not allowed to control prints. An administrator can change this in Settings.'],
].map(([scenario, reason]) => ({ card, scenario, reason }))))(
 '$card explains $scenario for an active printer only', async ({ card, scenario, reason }) => {
 const target = { ...printer, last_seen: new Date().toISOString() }
 if (scenario !== 'list error') {
   state.user.role = scenario
   state.allowed = scenario === 'viewer'
 }
 if (scenario === 'list error') state.fetch.mockRejectedValue(new Error('Synthetic list failure'))
 else state.fetch.mockResolvedValue([target])
 const surface = (p: typeof target) => <PrintControlsProvider><MemoryRouter>{card === 'Classic'
   ? <PrinterCard printer={p} {...props} /> : <FoundryPrinterCard printer={p as any} />}</MemoryRouter></PrintControlsProvider>
 const view = render(surface(target))
 expect(await screen.findByText(reason)).toBeVisible()
 expect(screen.queryByRole('button', { name: /^(Pause|Resume|Stop)$/ })).toBeNull()
 view.rerender(surface({ ...target, gcode_state: 'IDLE' }))
 expect(screen.queryByText(reason)).toBeNull()
 expect(screen.queryByRole('button', { name: /^(Pause|Resume|Stop)$/ })).toBeNull()
})

it('stays empty across successful polls that omit a printing printer', async () => {
 vi.useFakeTimers()
 state.fetch.mockReset().mockResolvedValue([])
 const view = render(<PrintControlsProvider><PrintControls printer={printer} /></PrintControlsProvider>)
 await act(async () => {})
 expect(view.container).toBeEmptyDOMElement()
 await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
 expect(state.fetch).toHaveBeenCalledTimes(2)
 expect(view.container).toBeEmptyDOMElement()
})

it('renders nothing when the polled print finishes', async () => {
 vi.useFakeTimers()
 state.fetch.mockReset().mockResolvedValueOnce([printer]).mockResolvedValue([{ ...printer, gcode_state: 'FINISH' }])
 const view = render(<PrintControlsProvider><PrintControls printer={printer} /></PrintControlsProvider>)
 await act(async () => {})
 expect(screen.getByRole('button', { name: 'Stop' })).toBeVisible()
 await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
 expect(view.container).toBeEmptyDOMElement()
})

it.each(['viewer', 'list error'])('shows no %s reason when the caller supplies only an id', async scenario => {
 if (scenario === 'viewer') state.user.role = 'viewer'
 state.fetch.mockRejectedValue(new Error('Synthetic list failure'))
 const view = render(<PrintControlsProvider><PrintControls printer={{ id: printer.id }} /></PrintControlsProvider>)
 await act(async () => {})
 expect(view.container).toBeEmptyDOMElement()
})

it.each(['IDLE', 'FINISH', 'rack'])('directly mounted controls stay quiet for %s', async scenario => {
 const target = { ...printer, last_seen: new Date().toISOString() }
 state.fetch.mockReset().mockResolvedValue([target])
 const surface = (p: typeof target & { unidentified_rack?: boolean }) => <PrintControlsProvider><PrintControls printer={p} /></PrintControlsProvider>
 const view = render(surface(target))
 expect(await screen.findByRole('button', { name: 'Stop' })).toBeVisible()
 state.user.role = 'viewer'
 view.rerender(surface(scenario === 'rack' ? { ...target, unidentified_rack: true } : { ...target, gcode_state: scenario }))
 expect(view.container).toBeEmptyDOMElement()
})

it.each(['RUNNING', 'PAUSED'])('offers only rack safety controls on the card and Emergency panel for %s', async gcode_state => {
 const target = { ...printer, model: 'H3C', unidentified_rack: true, gcode_state,
   unproven_controls: ['pause' as const, 'stop' as const], unavailable_controls: ['resume' as const], last_seen: new Date().toISOString() }
 state.fetch.mockReset().mockImplementation(async path => path === '/printers' ? [target] : { success: true })
 render(<PrintControlsProvider><PrinterCard printer={target} {...props} /><EmergencyStop /></PrintControlsProvider>)
 const card = within(screen.getByTestId('printer-card'))
 expect(await card.findByRole('button', { name: 'Stop (unproven)' })).toBeVisible()
 expect(card.queryByRole('button', { name: 'Turn lights on' })).toBeNull()
 fireEvent.click(screen.getByRole('button', { name: /Emergency controls/ }))
 const panel = within(screen.getByRole('region', { name: 'Emergency printer controls' }))
 for (const surface of [card, panel]) {
   expect(surface.queryByRole('button', { name: 'Resume' })).toBeNull()
   expect(!!surface.queryByRole('button', { name: 'Pause (unproven)' })).toBe(gcode_state === 'RUNNING')
 }
 if (gcode_state === 'RUNNING') {
   fireEvent.click(card.getByRole('button', { name: 'Pause (unproven)' }))
   await waitFor(() => expect(panel.getByRole('button', { name: 'Stop (unproven)' })).toBeEnabled())
   expect(state.fetch).toHaveBeenCalledWith('/printers/199/pause', { method: 'POST' })
 }
 fireEvent.click(panel.getByRole('button', { name: 'Stop (unproven)' }))
 expect(state.fetch).not.toHaveBeenCalledWith('/printers/199/stop', expect.anything())
 fireEvent.click(panel.getByRole('button', { name: 'Confirm Stop (unproven)' }))
 await waitFor(() => expect(state.fetch).toHaveBeenCalledWith('/printers/199/stop', { method: 'POST' }))
})

it.each([true, false])('card and floating controls share permission, Stop confirmation, and pending state (allowed=%s)', async allowed => {
 state.allowed = allowed
 const target = { ...printer, api_type: 'moonraker', last_seen: new Date().toISOString() }
 state.fetch.mockReset().mockImplementation(async path => path === '/printers' ? [target] : {
   success: true, outcome: 'pending', pending_control: { action: 'pause', sent_at: target.last_seen,
     deadline_at: new Date(Date.now() + 30000).toISOString() },
 })
 render(<PrintControlsProvider><PrinterCard printer={target} {...props} /><EmergencyStop /></PrintControlsProvider>)
 await act(async () => {})
 const card = within(screen.getByTestId('printer-card'))
 if (!allowed) {
   expect(card.getByText('Your role is not allowed to control prints. An administrator can change this in Settings.')).toBeVisible()
   expect(card.queryByRole('button', { name: 'Pause' })).toBeNull()
   expect(card.queryByRole('button', { name: 'Stop' })).toBeNull()
   return
 }
 fireEvent.click(card.getByRole('button', { name: 'Pause' }))
 await waitFor(() => expect(card.getByRole('button', { name: 'Pause' })).toBeDisabled())
 expect(state.fetch).toHaveBeenCalledWith('/printers/199/pause', { method: 'POST' })
 fireEvent.click(screen.getByRole('button', { name: 'Emergency controls, 1 active prints' }))
 const panel = within(screen.getByRole('region', { name: 'Emergency printer controls' }))
 expect(panel.getByRole('button', { name: 'Pause' })).toBeDisabled()
 fireEvent.click(card.getByRole('button', { name: 'Stop' }))
 expect(state.fetch).not.toHaveBeenCalledWith('/printers/199/stop', expect.anything())
 fireEvent.click(card.getByRole('button', { name: 'Confirm Stop' }))
 expect(state.fetch).toHaveBeenCalledWith('/printers/199/stop', { method: 'POST' })
})

const fault = { code: '03003100_00010001', message: 'Check the nozzle fan.', severity: 'error', wiki_url: 'https://wiki.bambulab.com/en/hms' }
const notice = { code: '00000000_00040001', message: 'A printer notice.', severity: 'info' }
const faultRegion = () => screen.queryByRole('region', { name: 'Printer fault and actions' })

it.each(['Classic', 'Foundry', 'Foundry full'])('%s places active faults with their actions and leaves notices in place', async card => {
 const target = { ...printer, last_seen: new Date().toISOString(), gcode_state: 'PAUSE', hms_errors: [fault, { code: '03003100_00020002' }, notice] }
 state.fetch.mockResolvedValue([target])
 const renderCard = (p: typeof target) => <PrintControlsProvider>{card === 'Classic' ? <PrinterCard printer={p} {...props} />
   : <MemoryRouter><FoundryPrinterCard printer={p as any} slotVariant={card === 'Foundry full' ? 'full' : 'compact'} alertMessage="Older alert" /></MemoryRouter>}</PrintControlsProvider>
 const view = render(renderCard(target))
 const block = within(faultRegion()!)
 expect(await block.findByRole('button', { name: 'Resume' })).toBeVisible()
 expect(block.getByRole('button', { name: 'Stop' })).toBeVisible()
 expect(block.getByText(fault.message)).toBeVisible()
 expect(screen.getAllByText(fault.message)).toHaveLength(1)
 expect(block.getByText('03003100_00020002')).toBeVisible()
 expect(block.getByRole('link', { name: 'Bambu troubleshooting' })).toHaveAttribute('href', fault.wiki_url)
 expect(screen.getByText(notice.message)).toBeVisible()
 expect(block.queryByText(notice.message)).toBeNull()
 expect(screen.queryByText('Older alert')).toBeNull()
 // A normal printing card keeps its original controls without the fault section.
 const healthy = { ...target, gcode_state: 'RUNNING', hms_errors: [notice] }
 state.fetch.mockResolvedValue([healthy])
 view.unmount()
 render(renderCard(healthy))
 expect(await screen.findByRole('button', { name: 'Pause' })).toBeVisible()
 expect(screen.getByRole('button', { name: 'Stop' })).toBeVisible()
 expect(faultRegion()).toBeNull()
})

it.each([['PAUSED', 'Resume'], ['PRINTING', 'Pause']])(
 'uses the control poll heartbeat for a full %s detail card missing last_seen', async (gcode_state, action) => {
  const detail = { ...printer, gcode_state, last_seen: undefined, hms_errors: [fault] }
  state.fetch.mockResolvedValue([{ ...detail, last_seen: new Date().toISOString() }])
  render(<PrintControlsProvider><MemoryRouter>
    <FoundryPrinterCard printer={detail as any} slotVariant="full" />
  </MemoryRouter></PrintControlsProvider>)
  const block = within(await screen.findByRole('region', { name: 'Printer fault and actions' }))
  expect(block.getByRole('button', { name: action })).toBeVisible()
  expect(block.getByRole('button', { name: 'Stop' })).toBeVisible()
  expect(block.getByText(fault.message)).toBeVisible()
  expect(screen.getAllByText(fault.message)).toHaveLength(1)
 })

it('shows a supplied alert beside the controls on a full Foundry card without HMS faults', async () => {
 const target = { ...printer, api_type: 'prusalink', gcode_state: 'PAUSED', last_seen: new Date().toISOString() }
 state.fetch.mockResolvedValue([target])
 render(<PrintControlsProvider><MemoryRouter>
   <FoundryPrinterCard printer={target as any} slotVariant="full" alertMessage="Check the spool." />
 </MemoryRouter></PrintControlsProvider>)
 const block = within(faultRegion()!)
 expect(block.getByText('Check the spool.')).toBeVisible()
 expect(await block.findByRole('button', { name: 'Resume' })).toBeVisible()
})

const adapters = ['bambu', 'moonraker', 'prusalink', 'octoprint', 'elegoo', 'elegoo_cc2', 'anycubic_lan', 'ultimaker', 'raise3d']
it.each(['Classic', 'Foundry'].flatMap(card => adapters.flatMap(api_type =>
 ['PAUSED', 'PRINTING', 'IDLE', 'OFFLINE'].map(gcode_state => ({ card, api_type, gcode_state })))))(
 'at 375px $card $api_type $gcode_state offers only its available actions', async ({ card, api_type, gcode_state }) => {
 vi.stubGlobal('innerWidth', 375)
 const monitorOnly = ['anycubic_lan', 'ultimaker', 'raise3d'].includes(api_type)
 const target = { ...printer, api_type, gcode_state, hms_errors: [fault], last_seen: new Date().toISOString(),
   experimental_actions_enabled: true, unavailable_controls: monitorOnly ? ['pause', 'resume', 'stop'] : [] }
 state.fetch.mockResolvedValue([target])
 render(<PrintControlsProvider><MemoryRouter>{card === 'Classic' ? <PrinterCard printer={target} {...props} />
   : <FoundryPrinterCard printer={target as any} />}</MemoryRouter></PrintControlsProvider>)
 await act(async () => {})
 const active = ['PRINTING', 'PAUSED'].includes(gcode_state)
 const buttons = card === 'Classic' ? screen.queryAllByRole('button', { name: /^(Pause|Resume|Stop)$/ }) : screen.queryAllByRole('button')
 expect(buttons.map(b => b.textContent)).toEqual(active && !monitorOnly ? [gcode_state === 'PAUSED' ? 'Resume' : 'Pause', 'Stop'] : [])
 if (gcode_state === 'OFFLINE') expect(faultRegion()).toBeNull()
 else {
   expect(faultRegion()).toHaveTextContent(fault.message)
   if (active && monitorOnly) expect(faultRegion()).toHaveTextContent("Use the printer's touchscreen.")
 }
})

it.each(['viewer', 'operator without edit'])('%s can read the fault without print actions', async role => {
 state.user.role = role === 'viewer' ? 'viewer' : 'operator'
 state.allowed = role === 'viewer'
 const target = { ...printer, hms_errors: [fault], last_seen: new Date().toISOString() }
 state.fetch.mockResolvedValue([target])
 render(<PrintControlsProvider><PrinterCard printer={target} {...props} /></PrintControlsProvider>)
 await act(async () => {})
 expect(faultRegion()).toHaveTextContent(fault.message)
 expect(within(faultRegion()!).queryByRole('button')).toBeNull()
})

it.each(['elegoo_cc2', 'moonraker'])('%s keeps its model-specific guidance with the fault', async api_type => {
 const target = { ...printer, api_type, hms_errors: [fault], experimental_actions_enabled: false,
   model: api_type === 'moonraker' ? 'Kobra S1' : 'CC2', last_seen: new Date().toISOString(), unproven_controls: ['pause', 'stop'] }
 state.fetch.mockResolvedValue([target])
 render(<PrintControlsProvider><PrinterCard printer={target} {...props} /></PrintControlsProvider>)
 const block = within(faultRegion()!)
 if (api_type === 'elegoo_cc2') {
   expect(await block.findByText(/A platform administrator can enable/)).toBeVisible()
   expect(block.queryByRole('button')).toBeNull()
 } else {
   expect(await block.findByRole('button', { name: 'Pause (unproven)' })).toBeVisible()
   expect(block.getByRole('button', { name: 'Stop (unproven)' })).toBeVisible()
   expect(block.getByText(/use its touchscreen/)).toBeVisible()
 }
})

it('shows the newest current undismissed alert for that printer on the Floor card', () => {
 const target = { ...printer, api_type: 'prusalink', gcode_state: 'PAUSED', last_seen: new Date().toISOString() }
 const alert = { id: 1, printer_id: target.id, alert_type: 'print_paused', created_at: '2026-12-01T12:00:00', message: 'Check the spool.' }
 const later = { ...alert, id: 2, alert_type: 'printer_error', created_at: '2026-12-01T13:00:00', message: 'Check the nozzle.' }
 const other = { ...later, created_at: '2026-12-01T14:00:00', message: 'Irrelevant alert.' }
 render(<MemoryRouter><Fleet printers={[target as any]} prints={[{ id: 42, printer_id: target.id, status: 'running', started_at: alert.created_at } as any]} alerts={[later, alert, { ...other, printer_id: 42 },
   { ...other, is_dismissed: true }, { ...other, alert_type: 'print_complete' }] as any} /></MemoryRouter>)
 expect(faultRegion()).toHaveTextContent(later.message)
 expect(faultRegion()).not.toHaveTextContent(alert.message)
 expect(faultRegion()).not.toHaveTextContent(other.message)
})

// B217 f: a printer without HMS faults gives the alert as the reason on the Classic card too.
it.each(['Classic', 'Foundry printers page', 'Floor'])('%s card shows the same current alert as the reason beside the controls', async card => {
 state.alertsPage = true
 const target = { ...printer, api_type: 'prusalink', gcode_state: 'PAUSED', last_seen: new Date().toISOString() }
 const alert = { id: 1, printer_id: target.id, alert_type: 'print_paused', created_at: '2026-12-01T12:00:00', message: 'Check the spool.' }
 const later = { ...alert, id: 2, alert_type: 'printer_error', created_at: '2026-12-01T13:00:00', message: 'Check the nozzle.' }
 const other = { ...later, created_at: '2026-12-01T14:00:00', message: 'Irrelevant alert.' }
 const alerts = [later, alert, { ...other, printer_id: 42 }, { ...other, is_dismissed: true }, { ...other, alert_type: 'print_complete' }]
 const prints = [{ id: 42, printer_id: target.id, status: 'running', started_at: alert.created_at }]
 state.fetch.mockResolvedValue([target]); state.alerts.mockResolvedValue(alerts); state.prints.mockResolvedValue(prints)
 render(<PrintControlsProvider><MemoryRouter>{card === 'Classic' ? <PrinterCard printer={target} {...props} />
   : card === 'Floor' ? <Fleet printers={[target as any]} prints={prints as any} alerts={alerts as any} />
   : <FoundryPrinterCard printer={target as any} />}</MemoryRouter></PrintControlsProvider>)
 await waitFor(() => expect(faultRegion()).toHaveTextContent(later.message))
 const block = within(faultRegion()!)
 expect(block.getByText(later.message).tagName).toBe('P')
 expect(await block.findByRole('button', { name: 'Resume' })).toBeVisible()
 expect(faultRegion()).not.toHaveTextContent(alert.message)
 expect(faultRegion()).not.toHaveTextContent(other.message)
 if (card !== 'Floor') {
   expect(state.alerts).toHaveBeenCalledWith({ needs_you: true })
   expect(state.prints).toHaveBeenCalledWith({ status: 'running', limit: 1000 })
 }
})

it.each(['Classic', 'Foundry'])('%s card with HMS faults keeps the fault list and asks for no alert', async card => {
 state.alertsPage = true
 const target = { ...printer, gcode_state: 'PAUSE', hms_errors: [fault], last_seen: new Date().toISOString() }
 state.fetch.mockResolvedValue([target])
 state.alerts.mockResolvedValue([{ id: 1, printer_id: target.id, alert_type: 'print_paused', created_at: '2026-12-01T12:00:00', message: 'Alert text.' }])
 state.prints.mockResolvedValue([{ id: 42, printer_id: target.id, status: 'running', started_at: '2026-12-01T11:00:00' }])
 render(<PrintControlsProvider><MemoryRouter>{card === 'Classic' ? <PrinterCard printer={target} {...props} /> : <FoundryPrinterCard printer={target as any} />}</MemoryRouter></PrintControlsProvider>)
 expect(await within(faultRegion()!).findByRole('button', { name: 'Resume' })).toBeVisible()
 expect(faultRegion()).toHaveTextContent(fault.message)
 expect(screen.queryByText('Alert text.')).toBeNull()
 expect(state.alerts).not.toHaveBeenCalled()
})

it.each([['omitted', undefined, true], ['null', null, false]] as const)('an %s alertMessage decides whether the card looks the alert up', async (_name, alertMessage, looksUp) => {
 state.alertsPage = true
 const target = { ...printer, api_type: 'prusalink', gcode_state: 'PAUSED', last_seen: new Date().toISOString() }
 state.fetch.mockResolvedValue([target])
 state.alerts.mockResolvedValue([{ id: 1, printer_id: target.id, alert_type: 'print_paused', created_at: '2026-12-01T12:00:00', message: 'Alert text.' }])
 state.prints.mockResolvedValue([{ id: 42, printer_id: target.id, status: 'running', started_at: '2026-12-01T11:00:00' }])
 render(<PrintControlsProvider><MemoryRouter><FoundryPrinterCard printer={target as any} {...(alertMessage === undefined ? {} : { alertMessage })} /></MemoryRouter></PrintControlsProvider>)
 expect(await screen.findByRole('button', { name: 'Resume' })).toBeVisible()
 if (looksUp) {
   await waitFor(() => expect(faultRegion()).toHaveTextContent('Alert text.'))
 } else {
   await act(async () => {})
   expect(screen.queryByText('Alert text.')).toBeNull()
   expect(state.alerts).not.toHaveBeenCalled()
   expect(state.prints).not.toHaveBeenCalled()
 }
})

it('the Floor tells a card with no current alert so, and the card asks for nothing', async () => {
 state.alertsPage = true
 const target = { ...printer, api_type: 'prusalink', gcode_state: 'PAUSED', last_seen: new Date().toISOString() }
 state.fetch.mockResolvedValue([target])
 state.alerts.mockResolvedValue([{ id: 1, printer_id: target.id, alert_type: 'print_paused', created_at: '2026-12-01T12:00:00', message: 'Alert text.' }])
 render(<PrintControlsProvider><MemoryRouter><Fleet printers={[target as any]} prints={[]} alerts={[]} /></MemoryRouter></PrintControlsProvider>)
 expect(await screen.findByRole('button', { name: 'Resume' })).toBeVisible()
 expect(state.alerts).not.toHaveBeenCalled()
 expect(state.prints).not.toHaveBeenCalled()
})

it.each(['Classic', 'Foundry'])('%s card of a printer that does not need attention asks for no alert', async card => {
 state.alertsPage = true
 const idle = { ...printer, gcode_state: 'IDLE', last_seen: new Date().toISOString() }
 const running = { ...printer, id: 200, gcode_state: 'RUNNING', last_seen: new Date().toISOString() }
 state.fetch.mockResolvedValue([idle, running])
 render(<PrintControlsProvider><MemoryRouter>{[idle, running].map(p => card === 'Classic'
   ? <PrinterCard key={p.id} printer={p} {...props} /> : <FoundryPrinterCard key={p.id} printer={p as any} />)}</MemoryRouter></PrintControlsProvider>)
 expect(await screen.findByRole('button', { name: 'Pause' })).toBeVisible()
 expect(faultRegion()).toBeNull()
 expect(state.alerts).not.toHaveBeenCalled()
 expect(state.prints).not.toHaveBeenCalled()
})

it('Classic card asks for no alert when the user may not open Alerts, and shows the controls alone', async () => {
 const target = { ...printer, api_type: 'prusalink', gcode_state: 'PAUSED', last_seen: new Date().toISOString() }
 state.fetch.mockResolvedValue([target])
 state.alerts.mockResolvedValue([{ id: 1, printer_id: target.id, alert_type: 'print_paused', created_at: '2026-12-01T12:00:00', message: 'Alert text.' }])
 state.prints.mockResolvedValue([{ id: 42, printer_id: target.id, status: 'running', started_at: '2026-12-01T11:00:00' }])
 render(<PrintControlsProvider><PrinterCard printer={target} {...props} /></PrintControlsProvider>)
 expect(await screen.findByRole('button', { name: 'Resume' })).toBeVisible()
 expect(screen.queryByText('Alert text.')).toBeNull()
 expect(state.alerts).not.toHaveBeenCalled()
 expect(state.prints).not.toHaveBeenCalled()
})

it.each([
 [Object.assign(new Error('Request failed'), { status: 503, detail: 'Printer unreachable or command failed' }), 'Printer unreachable or command failed'],
 [Object.assign(new Error('Request failed'), { status: 503 }), 'Command not confirmed'],
 [new TypeError('Failed to fetch'), 'Command not confirmed'],
 [new Error(''), 'Command not confirmed'],
])(
 'a failed Bambu Stop displays the available reason (%s)', async (error, expected) => {
 const target = { ...printer, hms_errors: [fault], last_seen: new Date().toISOString() }
 state.fetch.mockReset().mockImplementation(async path => {
   if (path === '/printers') return [target]
   throw error
 })
 render(<PrintControlsProvider><PrinterCard printer={target} {...props} /></PrintControlsProvider>)
 const block = within(faultRegion()!)
 fireEvent.click(await block.findByRole('button', { name: 'Stop' }))
 expect(state.fetch).not.toHaveBeenCalledWith('/printers/199/stop', expect.anything())
 fireEvent.click(block.getByRole('button', { name: 'Confirm Stop' }))
 expect(await block.findByRole('status')).toHaveTextContent(expected)
})

it('keeps fault actions independent of screen width', () => {
 expect(faultSource).not.toMatch(/hidden|sm:|md:|useMediaQuery/)
})

it.each([undefined, '2026-12-02T12:00:00Z'])('omits an alert without a matching job start (%s)', started_at => {
 const target = { ...printer, gcode_state: 'PAUSED', last_seen: new Date().toISOString() }
 const alert = { printer_id: target.id, alert_type: 'print_paused', created_at: '2026-12-01T12:00:00Z', message: 'Earlier print' }
 const prints = started_at ? [{ id: 42, printer_id: target.id, status: 'running', started_at }] : []
 render(<MemoryRouter><Fleet printers={[target as any]} alerts={[alert as any]} prints={prints as any} /></MemoryRouter>)
 expect(screen.queryByText(alert.message)).toBeNull()
})

it('keeps the original banner selection for dismissed alerts and ties without a job', () => {
 const target = { ...printer, gcode_state: 'PAUSED', last_seen: new Date().toISOString() }
 const alert = { id: 1, printer_id: target.id, alert_type: 'print_paused', created_at: '2026-12-01T12:00:00Z', is_dismissed: true, message: 'First report' }
 render(<MemoryRouter><NeedsYouBanner printers={[target as any]} alerts={[alert, { ...alert, id: 2, is_dismissed: false, message: 'Second report' }] as any} /></MemoryRouter>)
 expect(screen.getByRole('heading', { name: /First report/ })).toBeVisible()
})

it.each(['idle', 'viewer', 'no control target'])('omits the empty fault landmark for %s', async scenario => {
 const target = { ...printer, gcode_state: scenario === 'idle' ? 'ERROR' : 'PAUSED', last_seen: new Date().toISOString() }
 if (scenario === 'viewer') state.user.role = 'viewer'
 state.fetch.mockResolvedValue(scenario === 'no control target' ? [] : [target])
 render(<PrintControlsProvider><PrinterCard printer={target} {...props} /></PrintControlsProvider>)
 await act(async () => {})
 expect(faultRegion()).toBeNull()
})

it.each(['Classic', 'Foundry'].flatMap(card => [false, true].map(freshPoll => ({ card, freshPoll }))))(
 '$card keeps the pending message on a stale paused card (fresh poll: $freshPoll)', async ({ card, freshPoll }) => {
 const target = { ...printer, gcode_state: 'PAUSED', last_seen: '2020-01-01T00:00:00Z',
   pending_control: { action: 'stop', sent_at: new Date().toISOString(), deadline_at: new Date(Date.now() + 30000).toISOString() } }
 state.fetch.mockResolvedValue([{ ...target, last_seen: freshPoll ? new Date().toISOString() : target.last_seen }])
 render(<PrintControlsProvider><MemoryRouter>{card === 'Classic' ? <PrinterCard printer={target} {...props} />
   : <FoundryPrinterCard printer={target as any} />}</MemoryRouter></PrintControlsProvider>)
 expect(await screen.findByText('Stop sent, waiting for the printer')).toBeVisible()
 for (const name of ['Resume', 'Stop']) {
   if (freshPoll) expect(screen.getByRole('button', { name })).toBeEnabled()
   else expect(screen.queryByRole('button', { name })).toBeNull()
 }
 expect(faultRegion()).toBeNull()
})

it.each(['Classic', 'Foundry', 'Floor'])('%s shows a confirmed pause even without a running print record', async card => {
  state.alertsPage = true
  const target = { ...printer, api_type: 'prusalink', gcode_state: 'PAUSED', last_seen: new Date().toISOString() }
  const pause = { id: 1, printer_id: target.id, alert_type: 'print_paused', condition_active: true,
    created_at: '2026-12-01T12:00:00', message: 'Check the spool.' }
  const alerts = [{ ...pause, id: 2, alert_type: 'printer_error', condition_active: false,
    created_at: '2026-12-01T13:00:00', message: 'Cleared fault.' }, pause]
  state.fetch.mockResolvedValue([target]); state.alerts.mockResolvedValue(alerts); state.prints.mockResolvedValue([])
  render(<PrintControlsProvider><MemoryRouter>{card === 'Classic' ? <PrinterCard printer={target} {...props} />
    : card === 'Floor' ? <Fleet printers={[target as any]} prints={[]} alerts={alerts as any} />
    : <FoundryPrinterCard printer={target as any} />}</MemoryRouter></PrintControlsProvider>)
  await waitFor(() => expect(faultRegion()).toHaveTextContent(pause.message))
  expect(screen.queryByText('Cleared fault.')).toBeNull()
})
