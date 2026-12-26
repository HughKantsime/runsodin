import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import PrinterDetail from './PrinterDetail'
import { printers } from '../../api'
import { printerSupport } from '../../api/printerSupport'

const state = vi.hoisted(() => ({ foundry: false, groupId: null as number | null, enabled: false }))
vi.mock('../../hooks/themePreferences', () => ({ useFoundry: () => state.foundry }))
vi.mock('../../permissions', () => ({ canDo: () => true, canAccessPage: () => false, getCurrentUser: () => ({ role: 'admin', group_id: state.groupId }) }))
vi.mock('../../components/printers/MaintenanceBanner', () => ({ default: () => null }))
vi.mock('../../components/printers/DispatchRecoveryPanel', () => ({ default: () => null }))
vi.mock('../../api/client', () => ({ fetchAPI: vi.fn().mockResolvedValue([]) }))
vi.mock('../../api/printerSupport', () => ({ printerSupport: { setExperimentalActions: vi.fn() } }))
vi.mock('../../api', () => ({
  printers: { get: vi.fn() },
  printerTelemetry: { get: vi.fn().mockResolvedValue([]) },
  printJobs: { list: vi.fn().mockResolvedValue([]) },
  jobs: { list: vi.fn().mockResolvedValue([]) },
}))

beforeEach(() => {
  state.enabled = false
  state.groupId = null
  vi.mocked(printers.get).mockImplementation(async () => ({
    id: 9, name: 'OctoPrint detail', api_type: 'octoprint', support_level: 'experimental',
    experimental_actions_enabled: state.enabled,
  }) as any)
  vi.mocked(printerSupport.setExperimentalActions).mockImplementation(async (_, enabled) => {
    state.enabled = enabled
    return { printer_id: 9, support_level: 'experimental', experimental_actions_enabled: enabled }
  })
})
afterEach(() => { cleanup(); vi.clearAllMocks() })

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/printers/9']}>
    <Routes><Route path="/printers/:id" element={<PrinterDetail />} /></Routes>
  </MemoryRouter></QueryClientProvider>)
}

it.each([false, true])('shows support and refreshes opt-in on direct detail navigation (foundry=%s)', async foundry => {
  state.foundry = foundry
  mount()
  expect(await screen.findByTestId('support-badge')).toHaveTextContent('Experimental')
  expect(screen.getByRole('note')).toHaveTextContent("Built from OctoPrint's public API and not yet verified on real hardware.")
  const toggle = screen.getByRole('checkbox', { name: 'Allow job sending and controls on this Experimental printer' })
  expect(toggle).not.toBeChecked()
  fireEvent.click(toggle)
  await waitFor(() => expect(printerSupport.setExperimentalActions).toHaveBeenCalledWith(9, true))
  await waitFor(() => expect(toggle).toBeChecked())
  expect(screen.getByText(/Job sending and controls are on for this printer/)).toBeInTheDocument()
})

it('shows the warning without an opt-in toggle to an organization admin on the detail page', async () => {
  state.foundry = false
  state.groupId = 3
  mount()
  expect(await screen.findByTestId('support-badge')).toBeInTheDocument()
  expect(screen.getByRole('note')).toBeInTheDocument()
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
})

const authHelp = 'The printer answered but did not accept the credentials. Re-enter the access code exactly as the printer screen shows it.'

for (const foundry of [false, true]) {
  it.each([
    ['bambu', 'auth', authHelp],
    ['octoprint', 'auth', 'The printer answered but did not accept the credentials. Create a new application key in OctoPrint (Settings, Application Keys), then enter it under Edit Printer.'],
    ['moonraker', 'auth', 'The printer answered but did not accept the credentials. Allow this ODIN server in moonraker.conf (trusted_clients).'],
    ['prusalink', 'auth', "The printer answered but did not accept the credentials. Re-enter the PrusaLink API key or username|password from the printer's settings."],
    ['raise3d', 'auth', 'Raise3D rejected the access password. Check Developer > Access password on the printer.'],
    ['elegoo_cc2', 'auth', 'The printer answered but did not accept the credentials. Check the access code on the LAN Only screen.'],
    ['elegoo_cc2', 'no_free_slot', 'The printer has no free connection slot. Close the Elegoo slicer or another tool and try again.'],
  ])(`explains %s %s on the detail page (foundry=${foundry})`, async (api_type, connection_issue, message) => {
    state.foundry = foundry
    vi.mocked(printers.get).mockResolvedValueOnce({
      id: 9, name: 'Desk', api_type, gcode_state: 'OFFLINE', connection_issue,
    } as any)
    mount()
    const help = await screen.findByText(message)
    expect(help).toBeVisible()
    if (!foundry) expect(screen.getByText('Nozzle Temp').closest('.grid')?.previousElementSibling).toBe(help)
  })
}

it.each([false, true])('hides a previous sign-in failure while the printer is online (foundry=%s)', async foundry => {
  state.foundry = foundry
  vi.mocked(printers.get).mockResolvedValueOnce({
    id: 9, name: 'Desk', api_type: 'bambu', gcode_state: 'IDLE', last_seen: new Date().toISOString(), connection_issue: 'auth',
  } as any)
  mount()
  expect(await screen.findByText('Online')).toBeInTheDocument()
  expect(screen.queryByText(authHelp)).toBeNull()
})
