import '../test/preloadLocales'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { I18nProvider, useTranslation } from '../contexts/I18nContext'
import { fileFactLabels } from '../components/models/FileFacts'
import PrinterTelemetryChart from '../components/printers/PrinterTelemetryChart'
import Models from '../pages/models/Models'
import Projects, { ProjectDetail, projectStatus } from '../pages/models/Projects'
import Archives from '../pages/archives/Archives'
import { RequestFallback } from './requestError'
import AmsDrying from '../components/printers/AmsDrying'
import PlateCleared from '../components/printers/PlateCleared'
import StartNextPanel from '../components/printers/StartNextPanel'
import { jobCompletion } from '../api/jobCompletion'
import { printers, printerTelemetry, projects } from '../api'
import DispatchRecoveryPanel from '../components/printers/DispatchRecoveryPanel'
import MaintenanceBanner from '../components/printers/MaintenanceBanner'
import PrinterModal from '../components/printers/PrinterModal'
import { maintenanceLabel } from '../pages/printers/Maintenance'
import { cameraState, connectionState, nozzleType } from '../components/printers/printerLabels'
import { plateReason, unavailableReasons } from '../api/printFilePlates'
import { translator } from './translate'

vi.mock('../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'admin', id: 1 }) }))
vi.mock('../api', async original => ({ ...await original<object>(), fetchAPI: vi.fn(async () => ({})) }))
vi.mock('../LicenseContext', () => ({ useLicense: () => ({ hasFeature: () => false }) }))
vi.mock('recharts', () => ({
  ResponsiveContainer: ({ children }) => children,
  LineChart: ({ data }) => <span>{data[0].time}</span>,
  CartesianGrid: () => null, XAxis: () => null, YAxis: () => null, Line: () => null, Legend: () => null, Tooltip: () => null,
}))

let client: QueryClient
function mount(locale: 'de' | 'ja', children: React.ReactNode, { enabled = false, path = '/' } = {}) {
  localStorage.setItem('odin-locale', locale)
  client = new QueryClient({ defaultOptions: { queries: { enabled, retry: false } } })
  client.setQueryData(['models', '', null, {}], [{ id: 7, name: 'Bracket', default_filament_type: 'PLA' }])
  client.setQueryData(['archives', 1, '', '', '', '', ''], { total: 1, items: [{
    id: 9, print_name: 'Gear {value}', printer_display: 'Synthetic', status: 'completed',
    actual_duration_seconds: 60, filament_used_grams: 0, tags: ['Prototype'], file_path: 'gear.3mf',
  }] })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}><I18nProvider>{children}</I18nProvider></MemoryRouter></QueryClientProvider>)
  return translator(locale)
}

afterEach(() => {
  cleanup()
  client?.clear()
  localStorage.removeItem('odin-locale')
  vi.restoreAllMocks()
})

const active = {
  id: 1, name: 'Bracket', status: 'active', description: null, color: '#6366f1', archive_count: 0,
  expected_parts: null, archives: [], created_at: '2026-01-01', updated_at: '2026-01-02',
}
const completed = { ...active, id: 2, name: 'Gear', status: 'completed' }

function openProject(project: typeof active) {
  vi.spyOn(projects, 'get').mockResolvedValue(project)
  return mount('de', <ProjectDetail project={project} onClose={vi.fn()} onDelete={vi.fn()} />, { enabled: true })
}

it('sends the stored status when selecting the German completed label', async () => {
  const update = vi.spyOn(projects, 'update').mockResolvedValue(completed)
  const t = openProject(active)
  const option = await screen.findByRole<HTMLOptionElement>('option', { name: t('library.completed') })
  fireEvent.change(screen.getByRole('combobox'), { target: { value: option.value } })
  await waitFor(() => expect(update).toHaveBeenCalledWith(active.id, { status: 'completed' }))
})

it('selects the German completed label when opening a completed project', async () => {
  const t = openProject(completed)
  expect(await screen.findByRole('combobox')).toHaveDisplayValue(t('library.completed'))
})

it('finds active projects using the German status filter', async () => {
  const list = vi.spyOn(projects, 'list').mockImplementation(async status =>
    [active, completed].filter(project => !status || project.status === status))
  const t = mount('de', <Projects />, { enabled: true })
  expect(await screen.findByText(completed.name)).toBeVisible()
  const option = screen.getByRole<HTMLOptionElement>('option', { name: t('library.active') })
  fireEvent.change(screen.getByRole('combobox'), { target: { value: option.value } })
  await waitFor(() => expect(list).toHaveBeenCalledWith('active'))
  expect(await screen.findByText(active.name)).toBeVisible()
  expect(screen.queryByText(completed.name)).toBeNull()
})

it('redraws existing telemetry times when the language changes without fetching again', async () => {
  function SwitchLanguage() {
    const { setLocale } = useTranslation()
    return <button onClick={() => setLocale('ja')}>日本語</button>
  }
  const get = vi.spyOn(printerTelemetry, 'get').mockResolvedValue([{
    recorded_at: '2026-01-01T12:00:00Z', bed_temp: 55, nozzle_temp: 210, fan_speed: 80, bed_target: 55, nozzle_target: 210,
  }])
  vi.spyOn(Date.prototype, 'toLocaleTimeString').mockImplementation(locale => 'Time in ' + locale)
  mount('de', <><SwitchLanguage /><PrinterTelemetryChart printerId={4} /></>)
  expect(await screen.findByText('Time in de')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '日本語' }))
  expect(await screen.findByText('Time in ja')).toBeVisible()
  expect(get).toHaveBeenCalledTimes(1)
})

it.each(['de', 'es', 'it', 'ja'] as const)('recognizes slicer plate names in %s and preserves unknown types', locale => {
  const label = (plate_type: string, t = translator(locale)) => fileFactLabels({
    plate_type, supports: null, nozzle_diameter: null, layer_height: null, filament_colors: [],
  }, t)[0]
  for (const plate of ['Textured PEI Plate', 'Engineering Plate', 'High Temp Plate', 'Cool Plate',
    'Textured Cool Plate', 'Cool Plate (SuperTack)', 'SuperTack Plate']) {
    expect(label(' ' + plate + ' ')).not.toBe(plate)
    expect(label(plate, translator('en'))).toBe(plate)
  }
  expect(label(' textured_plate ')).toBe(translator(locale)('library.textured_plate'))
  expect(label(' custom_PEI_2 ')).toBe('custom_PEI_2')
  expect(label(' custom_PEI_2 ', translator('en'))).toBe('custom_PEI_2')
})

it.each(['de', 'ja'] as const)('separates the missing model message from Show all in %s', locale => {
  const t = mount(locale, <Models />, { path: '/models?model=999' })
  const button = screen.getByRole('button', { name: t('product.show_all') })
  expect(button.parentElement?.textContent).toBe(
    [t('library.showing_one_model'), t('product.not_found').trimEnd(), t('product.show_all')].join(' '))
})

it.each(['de', 'ja'] as const)('shows the full %s deletion warning and lets the user keep the model', locale => {
  const t = mount(locale, <Models />)
  fireEvent.click(screen.getByLabelText(t('library.delete_model_2')))
  const dialog = within(screen.getByRole('alertdialog'))
  expect(dialog.getByText(t('library.permanently_delete_this_model_and_its'))).toBeVisible()
  expect(dialog.getByRole('button', { name: t('library.delete_model') })).toBeVisible()
  fireEvent.click(dialog.getByRole('button', { name: t('common.cancel') }))
  expect(screen.queryByRole('alertdialog')).toBeNull()
  expect(screen.getByText('Bracket')).toBeVisible()
})

it.each(['de', 'ja'] as const)('localizes %s archive rows and reprint controls while retaining names and tags', locale => {
  const t = mount(locale, <Archives />)
  const row = within(screen.getByText('Gear {value}').closest('tr')!)
  expect(row.getByText(t('jobs.completed'))).toBeVisible()
  expect(row.getByText('Prototype')).toBeVisible()
  expect(row.getByLabelText(t('archive.select_value_for_comparison', { value: 'Gear {value}' }))).toBeVisible()
  fireEvent.click(row.getByText('Gear {value}'))
  const dialog = within(screen.getByRole('dialog'))
  fireEvent.click(dialog.getByRole('button', { name: t('archive.reprint') }))
  expect(dialog.getByRole('button', { name: t('archive.reprint') })).toBeDisabled()
})

it.each(['de', 'ja'] as const)('keeps printer identifiers and protocol values intact in %s setup', locale => {
  const t = mount(locale, <PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} defaultBedClear={1} />)
  const name = screen.getByPlaceholderText(t('setupPrinter.e_g_p1s_01_x1c_floor2'))
  fireEvent.change(name, { target: { value: 'Printer-1' } })
  const protocol = screen.getByRole('option', { name: /Bambu Lab/ }).closest('select')!
  fireEvent.change(protocol, { target: { value: 'bambu' } })
  expect(protocol).toHaveValue('bambu')
  expect(name).toHaveValue('Printer-1')
  expect(screen.getByTestId('bambu-lan-note')).toHaveTextContent(t('setupPrinter.current_bambu_firmware_only_accepts_odin'))
})

it.each(['de', 'es', 'it', 'ja'] as const)('translates known %s codes and leaves unrecognized values intact', locale => {
  const t = translator(locale)
  expect(maintenanceLabel('due_soon', t)).toBe(t('service.due_soon'))
  expect(projectStatus('archived', t)).toBe(t('library.archived'))
  expect(nozzleType('hardened_steel', t)).toBe(t('setupPrinter.hardened_steel'))
  expect(connectionState('degraded', t)).toBe(t('setupPrinter.degraded'))
  expect(cameraState('connecting', t)).toBe(t('camera.connecting'))
  for (const [code, english] of Object.entries(unavailableReasons)) {
    expect(plateReason(code, t)).not.toBe(english)
    expect(plateReason(code, translator('en'))).toBe(english)
  }
  for (const format of [maintenanceLabel, projectStatus, nozzleType, connectionState, cameraState, plateReason]) {
    for (const raw of ['NEW_phase', '__proto__', 'constructor']) expect(format(raw, t)).toBe(raw)
  }
})

it.each(['de', 'ja'] as const)('localizes %s recovery statuses and preserves new states', async locale => {
  vi.spyOn(printers, 'dispatchRecovery').mockResolvedValue({
    state: 'new_state', job_id: 12, attempt_handle: 'synthetic', actions: { hold: true, release: false, reconcile_retain: false },
    job: { status: 'scheduled', held: true }, release_available: false,
    observed_print: { id: 2, status: 'failed' }, blockers: ['new_blocker'],
  })
  const t = mount(locale, <DispatchRecoveryPanel printerId={7} />)
  expect(await screen.findByText(t('recover.status', { status: t('jobs.scheduled') }), { exact: false })).toBeVisible()
  expect(screen.getByText(t('recover.observed', { id: 2, status: t('jobs.failed') }))).toBeVisible()
  expect(screen.getByText(/new_state/)).toBeVisible()
  expect(screen.getByText(/new_blocker/)).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: t('recover.hold') }))
  expect(screen.getByRole('dialog')).toHaveTextContent('new_state')
})

it('does not describe an unfamiliar maintenance state as a warning', () => {
  const state = { state: 'new_state' as 'warn', note: 'Inspect', set_by: null, set_by_name: null, set_at: null }
  const t = mount('de', <MaintenanceBanner printerId={7} maintenance={state} />)
  expect(screen.getByRole('status')).toHaveTextContent('new_state')
  expect(screen.queryByText(t('maintenance.warning'))).toBeNull()
})

it.each(['no_change', 'change_needed', 'verify_needed'] as const)('shows the filament check %s and preserves the server reason', async filament => {
  vi.spyOn(jobCompletion, 'suggestion').mockResolvedValue({ job_id: null, reason: 'Server {text}', fingerprint: null, filament })
  const t = mount('de', <StartNextPanel printerId={5} />)
  expect(await screen.findByText(/Server \{text\}/)).toHaveTextContent(t('setupPrinter.' + filament))
})

it.each(['de', 'ja'] as const)('keeps the %s plate warning, request ID and localized network error together', async locale => {
  const clear = vi.spyOn(printers, 'plateCleared').mockRejectedValue(new RequestFallback(t => t('request.network')))
  const plate_clear = { needed: true, has_waiting_job: true, releases_job: { id: 8, name: 'Bracket' }, last_print_ended_at: null }
  const t = mount(locale, <PlateCleared printer={{ id: 4, name: 'Printer-4', nickname: null, wait_for_plate_clear: true, plate_clear }} />)
  fireEvent.click(screen.getByRole('button', { name: t('plate.clear') }))
  const dialog = within(screen.getByRole('dialog'))
  expect(dialog.getByText(t('plate.release', { job: 'Bracket' }), { exact: false })).toBeVisible()
  fireEvent.click(dialog.getByRole('button', { name: t('plate.confirm') }))
  expect(await screen.findByText(t('request.network'))).toBeVisible()
  expect(clear).toHaveBeenCalledWith(4, { expected_release_job_id: 8 })
})

it('keeps an unfamiliar AMS status visible alongside a heating emergency', () => {
  const unit = { minutes_left: null, target_temp_c: null, filament: null }
  const t = translator('ja')
  render(<AmsDrying t={t} units={[{ ...unit, unit: 0, status: 'NEW_phase' as 'drying' },
    { ...unit, unit: 1, status: 'heat_out_of_control' }]} />)
  expect(screen.getByRole('alert')).toHaveTextContent(t('drying.heat'))
  expect(screen.getByRole('status')).toHaveTextContent('NEW_phase')
})
