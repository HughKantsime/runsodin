import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { SupportLevelBadge, ExperimentalOptIn } from './SupportLevel'
import PrinterModal from './PrinterModal'
import { SUPPORT_LEVELS } from '../../utils/supportLevels'
import { printerSupport } from '../../api/printerSupport'
import { loadLocale, translator } from '../../i18n/translate'

const state = vi.hoisted(() => ({ user: { id: 1, username: 'owner', role: 'admin', group_id: null as number | null } }))
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => state.user }))
vi.mock('../../api/printerSupport', () => ({ printerSupport: { setExperimentalActions: vi.fn() } }))

const WARNING = "Built from OctoPrint's public API and not yet verified on real hardware. Sending jobs and controls may not work as expected. Send printer diagnostics if something is wrong."
const octo = { id: 7, api_type: 'octoprint', support_level: 'experimental', experimental_actions_enabled: false }
const bambu = { id: 8, api_type: 'bambu', support_level: 'supported', experimental_actions_enabled: false }
const original = { ...SUPPORT_LEVELS }

beforeEach(() => {
  state.user = { id: 1, username: 'owner', role: 'admin', group_id: null }
  vi.mocked(printerSupport.setExperimentalActions).mockResolvedValue({ printer_id: 7, support_level: 'experimental', experimental_actions_enabled: true })
})
afterEach(() => {
  document.documentElement.removeAttribute('data-theme-family')
  cleanup(); vi.clearAllMocks()
  for (const key of Object.keys(SUPPORT_LEVELS)) delete SUPPORT_LEVELS[key]
  Object.assign(SUPPORT_LEVELS, original)
})

function mount(printer: any, capabilities = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={client}><SupportLevelBadge printer={printer} /><ExperimentalOptIn printer={printer} capabilities={capabilities} /></QueryClientProvider>)
}

it('keeps the badge and top panel limited to Experimental types', () => {
  mount(bambu)
  expect(screen.queryByTestId('support-badge')).not.toBeInTheDocument()
  expect(screen.queryByTestId('experimental-opt-in')).not.toBeInTheDocument()
  cleanup()
  mount(octo)
  expect(screen.getByTestId('support-badge')).toHaveTextContent('Experimental')
  expect(screen.getByRole('note')).toHaveTextContent(WARNING)
  expect(screen.getByText(/Job sending and controls are off for this printer/)).toBeInTheDocument()
})

it('renders nothing for an ungated Supported printer without a query client', () => {
  render(<><SupportLevelBadge printer={bambu} /><ExperimentalOptIn printer={{ ...bambu, api_type: 'prusalink' }} /></>)
  expect(screen.queryByTestId('experimental-opt-in')).not.toBeInTheDocument()
})

it('explains the only available actions for an unidentified rack without an opt-in', () => {
  mount({ ...bambu, model: 'H3C', unidentified_rack: true })
  expect(screen.getByRole('note')).toHaveTextContent('ODIN could not identify this rack printer. Only monitoring, Pause and Stop are available. Pause and Stop have not been verified on this model.')
  expect(screen.queryByRole('checkbox')).toBeNull()
})

it.each([
  ['de', 'Pausieren und Stopp', 'nicht überprüft'],
  ['es', 'Pausar y Detener', 'no se han verificado'],
  ['it', 'Pausa e Arresta', 'non sono stati verificati'],
  ['ja', '一時停止、停止', '未検証'],
] as const)('explains that both rack controls are unverified in %s', async (locale, controls, warning) => {
  await loadLocale(locale)
  const message = translator(locale)('support.unidentified_rack')
  expect(message).toContain(controls)
  expect(message).toContain(warning)
})

it('lets a platform superadmin turn job sending and controls on', async () => {
  mount(octo)
  fireEvent.click(screen.getByRole('checkbox', { name: 'Allow job sending and controls on this Experimental printer' }))
  await waitFor(() => expect(printerSupport.setExperimentalActions).toHaveBeenCalledWith(7, true))
})

it('does not offer the toggle to an organization admin', () => {
  state.user = { ...state.user, group_id: 3 }
  mount(octo)
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  expect(screen.getByText('Only a platform administrator can change this.')).toBeInTheDocument()
})

it('shows the server refusal', async () => {
  vi.mocked(printerSupport.setExperimentalActions).mockRejectedValue(new Error('Platform administrator required'))
  mount(octo)
  fireEvent.click(screen.getByRole('checkbox'))
  expect(await screen.findByRole('alert')).toHaveTextContent('Platform administrator required')
})

it('labels an Experimental type in the add-printer list and warns when it is chosen', () => {
  SUPPORT_LEVELS.moonraker = 'experimental' // table marked in the test only
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} printer={null} />)
  const option = screen.getByRole('option', { name: 'Klipper / Moonraker — Experimental' })
  expect(screen.getByRole('option', { name: 'Prusa (PrusaLink)' })).toBeInTheDocument()
  fireEvent.change(option.closest('select')!, { target: { value: 'moonraker' } })
  expect(screen.getByRole('note')).toHaveTextContent(/not yet verified on real hardware/)
})


it('describes only the Elegoo dispatch gate and saves its opt-in', async () => {
  mount({ ...bambu, api_type: 'elegoo' }, true)
  expect(screen.getByRole('note')).toHaveTextContent("Job sending (Experimental): built from Elegoo's public SDCP documentation and not yet verified on a real printer.")
  expect(screen.getByText('Job sending is off for this printer. Monitoring, pause, resume, speed and stop are not affected.')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('checkbox', { name: 'Allow job sending (Experimental)' }))
  await waitFor(() => expect(printerSupport.setExperimentalActions).toHaveBeenCalledWith(8, true))
})


it.each(['classic', 'foundry'])('shows the enabled Elegoo capability with a 44px tick target in %s', family => {
  document.documentElement.dataset.themeFamily = family
  mount({ ...bambu, api_type: 'elegoo', experimental_actions_enabled: true }, true)
  const checkbox = screen.getByRole('checkbox')
  expect(checkbox).toBeChecked()
  expect(checkbox).toHaveClass('h-6', 'w-6')
  expect(checkbox.closest('label')).toHaveClass(family === 'classic' ? 'p-2.5' : 'f-check-target')
  expect(screen.getByText('Allow job sending (Experimental)')).toHaveClass('min-h-11')
  expect(screen.getByText('Job sending is on for this printer. Monitoring, pause, resume, speed and stop are not affected.')).toBeInTheDocument()
  expect(screen.getByRole('note')).not.toHaveClass('text-amber-400')
})

it.each([false, true])('hides the Bambu capability panel even with an HT tray (stored opt-in=%s)', enabled => {
  mount({ ...bambu, experimental_actions_enabled: enabled, filament_slots: [{ slot_number: 17 }] }, true)
  expect(screen.queryByTestId('experimental-opt-in')).not.toBeInTheDocument()
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
})

it('keeps CC2 job sending off for a controls-only opt-in and changes only sending', async () => {
  mount({ ...octo, api_type: 'elegoo_cc2', experimental_actions_enabled: true })
  expect(screen.getByRole('checkbox', { name: /Allow pause/ })).toBeChecked()
  const sending = screen.getByRole('checkbox', { name: 'Allow job sending (Experimental)' })
  expect(sending).not.toBeChecked()
  expect(screen.getByText(/Stay with the printer for the first jobs/)).toBeVisible()
  fireEvent.click(sending)
  await waitFor(() => expect(printerSupport.setExperimentalActions).toHaveBeenCalledWith(7, true, 'send_jobs'))
})

it('shows sending independently of CC2 controls and keeps both read-only for org admins', () => {
  state.user.group_id = 3
  mount({ ...octo, api_type: 'elegoo_cc2', experimental_send_jobs: true })
  expect(screen.getByText(/Manual job sending is on/)).toBeVisible()
  expect(screen.getByText(/Pause, resume and stop are off/)).toBeVisible()
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
})
