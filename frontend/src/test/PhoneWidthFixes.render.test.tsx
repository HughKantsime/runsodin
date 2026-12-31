import './preloadLocales'
import { platePlans } from '../api/platePlans'
import PlatePlans from '../pages/models/PlatePlans'
import Alerts from '../pages/notifications/Alerts'
import AlertBell from '../components/notifications/AlertBell'
import Timeline from '../pages/jobs/Timeline'
import Cameras from '../pages/printers/Cameras'
import TVDisplayLink from '../components/printers/TVDisplayLink'
import CameraDetail from '../pages/printers/CameraDetail'
import * as picture from '../hooks/useCameraPicture'
import usePushNotifications from '../hooks/usePushNotifications'
import Detections from '../pages/vision/Detections'
import { maintenanceAudience } from '../components/vision/maintenanceMedia'
import EducationWorkbench from '../pages/education/EducationWorkbench'
import { educationAudience } from '../components/education/SubmissionUploadModal'
import Setup from '../pages/auth/Setup'
import Consumables from '../pages/inventory/Consumables'
import Spools from '../pages/inventory/Spools'
import Upload from '../pages/jobs/Upload'
import PrinterDetail from '../pages/printers/PrinterDetail'
import { I18nProvider } from '../contexts/I18nContext'
import NeedsYouBanner from '../components/foundry/NeedsYouBanner'
import { translator } from '../i18n/translate'
import AmsDryingControls from '../components/printers/AmsDryingControls'
import OIDCGroupSettings from '../components/admin/OIDCGroupSettings'
import LicenseTab from '../components/admin/LicenseTab'
import { SelectionForm } from '../components/admin/LicenseSelection'
import AutomationHooks from '../components/admin/AutomationHooks'
import TraceabilityPanel from '../components/jobs/TraceabilityPanel'
import { traceability } from '../api/traceability'
import SerialNumberSettings from '../components/jobs/SerialNumberSettings'
import ReviewStockAddition from '../components/orders/ReviewStockAddition'
import { square } from '../api/square'
import PackByScan from '../components/orders/PackByScan'
import type { OrderItem } from '../types/order'
import SerialLookup from '../pages/jobs/SerialLookup'
import { Routes, Route } from 'react-router-dom'
import PieceSerials from '../components/jobs/PieceSerials'
import { serialSequences } from '../api/serialSequences'
import { OrderDetailModal } from '../components/orders/OrderModals'
import PowerCircuits from '../components/admin/PowerCircuits'
import { powerCircuits } from '../api/powerCircuits'
import EnergyTariffSetting from '../components/admin/EnergyTariffSetting'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { chromium, type Browser, type Page } from '@playwright/test'
import postcss from 'postcss'
import tailwind from '@tailwindcss/postcss'
import { CreateJobModal, EditJobModal } from '../components/jobs/JobModals'
import PrintTimeComparison from '../components/printers/PrintTimeComparison'
import AvailableHours from '../components/printers/AvailableHours'
import PlannedMaintenance from '../components/printers/PlannedMaintenance'
import { emptyAttendedHours } from '../utils/attendedHours'
import PowerBlockerCard from '../components/printers/PowerBlockerCard'
import PowerCutDialog from '../components/printers/PowerCutDialog'
import PrinterModal from '../components/printers/PrinterModal'
import FilamentDemand from '../components/inventory/FilamentDemand'
import LabelDesigner from '../pages/inventory/LabelDesigner'
import { labelDesigns } from '../api/labelDesigns'
import CataloguePicker from '../components/inventory/CataloguePicker'
import FilamentCatalogueSettings from '../components/admin/FilamentCatalogueSettings'
import CustomFieldsSettings from '../components/admin/CustomFieldsSettings'
import FilamentLibraryView from '../components/inventory/FilamentLibraryView'
import { spoolman } from '../api'
import { openCatalogue } from '../api/inventory'
import SpoolmanImportModal from '../components/inventory/SpoolmanImportModal'
import SpoolFilters from '../components/inventory/SpoolFilters'
import SpoolGrid from '../components/inventory/SpoolGrid'
import ExpandableNote from '../components/ui/ExpandableNote'
import { EditFilamentModal, EditSpoolModal } from '../components/inventory/SpoolEditModals'
import FindByTagModal from '../components/inventory/FindByTagModal'
import APITokenManager from '../components/auth/APITokenManager'
import * as apiModule from '../api'
import * as permissions from '../permissions'
import { SpoolCustomFieldFilters, useSpoolCustomFilters } from '../components/inventory/CustomFieldsInputs'
import { UseSpoolModal } from '../components/inventory/SpoolModals'
import historyWire from '../test-fixtures/spool-history-wire.json'
import SpoolCard from '../components/inventory/SpoolCard'
import AmsMappingEditor from '../components/shared/AmsMappingEditor'
import LiveUpdatesNotice from '../components/shared/LiveUpdatesNotice'
import { FilamentSlotsPanel } from '../components/printers/PrinterPanels'
import SlotTile from '../components/foundry/SlotTile'
import PrinterCard from '../components/foundry/PrinterCard'
import { ManagedPrinter } from '../components/foundry/PrinterSurfaces'
import { libraryFolders } from '../api/libraryFolders'
import { FolderDialog } from '../components/jobs/LibraryFolderPicker'
import TimelineJobDetail from '../components/jobs/TimelineJobDetail'
import ManualRun from '../components/jobs/ManualRun'
import type { Job } from '../types'
import ClassicPrinterCard from '../components/printers/PrinterCard'
import TraySettings from '../components/printers/TraySettings'
import App from '../App'
import { PrintControlsProvider } from '../components/printers/PrintControls'
import PrintFailureControl from '../components/jobs/PrintFailureControl'
import Analytics from '../pages/analytics/Analytics'
import analyticsWire from '../test-fixtures/cert-E-ana-analytics.json'
import failuresWire from '../test-fixtures/cert-E-ana-failures.json'
import PrintLog from '../pages/analytics/PrintLog'
import Visit from '../pages/printers/Visit'
import Jobs from '../pages/jobs/Jobs'
import Orders from '../pages/orders/Orders'
import Models from '../pages/models/Models'
import Archives from '../pages/archives/Archives'
import FilamentAccounting from '../pages/archives/FilamentSettlement'
import SettleQueue from '../pages/archives/SettleQueue'
import { printPreview, queuePrint } from './settlementQueueFixture'
import GeneralTab from '../components/admin/GeneralTab'
import MqttBrokerSettings from '../components/admin/MqttBrokerSettings'
import Permissions from '../pages/admin/Permissions'
import Settings from '../pages/admin/Settings'
import NotificationsTab from '../components/admin/NotificationsTab'
import OrgManager from '../components/admin/OrgManager'
import SearchInput from '../components/ui/SearchInput'
import { inspectFoundryLayout } from '../../../tests/foundry_browser/layout_checks.mjs'

vi.mock('../permissions', () => ({ canDo: () => true, canAccessPage: () => true, getCurrentUser: () => ({ role: 'admin', group_id: null }) }))
vi.mock('../hooks/useWebSocket', () => ({ default: () => null }))
vi.mock('../components/auth/ProtectedRoute', () => ({ default: ({ children }: React.PropsWithChildren) => children }))
vi.mock('../components/layout/Sidebar', () => ({ default: () => null }))
vi.mock('../components/layout/ThemeToggle', () => ({ default: () => null }))
vi.mock('../pages/dashboard/Dashboard', () => ({
  default: () => <>{Array.from({ length: 60 }, (_, i) => <p key={i}>Print {i + 1}</p>)}<p>Last row</p></>,
}))
vi.mock('../components/inventory/PurchaseEvidenceModal', async original => ({
  ...await original<object>(), default: () => null,
}))
vi.mock('../LicenseContext', () => ({ useLicense: () => ({ isPro: true, isEducation: true, hasFeature: () => true }) }))
vi.mock('../hooks/usePushNotifications', () => ({
  default: vi.fn(() => ({ isSupported: false, isSubscribed: false, permission: 'default', loading: false })),
}))
const name = 'ASA-CF Invented very long catalogue colour name'
const correction = { by: 'Operator', at: '2026-11-14T12:00:00Z', reason_label: 'Other', note: 'A detailed observation of the print. '.repeat(30) }
const noop = () => {}
let browser: Browser
let css: string
function mount(children: React.ReactNode, client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } }), path = '/') {
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}>{children}</MemoryRouter></QueryClientProvider>)
}

const src = join(process.cwd(), 'src')
async function mediaRules(file: string, query: string) {
  const rules: Record<string, Record<string, string>> = {}
  postcss.parse(await readFile(join(src, file), 'utf8')).walkAtRules('media', media => {
    if (media.params !== query) return
    media.walkRules(rule => {
      rule.walkDecls(decl => { (rules[rule.selector] ??= {})[decl.prop] = decl.value })
    })
  })
  return rules
}
it('keeps the Foundry bottom offsets through 767px, including phones', async () => {
  const mobile = await mediaRules('foundry.css', '(max-width: 767px)')
  expect(mobile['.emergency-controls-toggle'].bottom).toBe('calc(80px + env(safe-area-inset-bottom, 0px))')
  expect(mobile['.emergency-controls-panel'].bottom).toBe('calc(140px + env(safe-area-inset-bottom, 0px))')
})
it('uses the compact emergency controls only through 639px', async () => {
  const phone = await mediaRules('index.css', '(max-width: 639px)')
  expect(phone['.emergency-controls-label'].display).toBe('none')
  expect(phone['.emergency-controls-toggle']).toMatchObject({ 'min-width': '44px', right: '12px' })
  expect(phone['.emergency-controls-panel']).toMatchObject({ width: 'min(20rem, 100vw - 1.5rem)', right: '12px' })
})
it('reserves the scalable button height, gap and clearance only with the phone toggle', async () => {
  const phone = await mediaRules('index.css', '(max-width: 639px)')
  expect(phone[':root']['--emergency-toggle-height']).toBe('max(44px, 2.75rem)')
  expect(phone['.emergency-controls-toggle'].height).toBe('var(--emergency-toggle-height)')
  expect(phone['#main-content:has(> .emergency-controls-toggle)']['padding-bottom'])
    .toBe('calc(var(--emergency-toggle-height) + 0.75rem + 0.5rem + var(--emergency-extra-offset, 0px))')
  const foundry = await mediaRules('foundry.css', '(max-width: 639px)')
  expect(foundry['#main-content']['--emergency-extra-offset']).toBe('12px')
})

async function renderEmergencyLayout(family: string) {
  document.documentElement.dataset.themeFamily = family
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
  vi.spyOn(apiModule.setup, 'status').mockResolvedValue({ needs_setup: false, has_users: true, is_complete: true })
  vi.spyOn(apiModule.alerts, 'unreadCount').mockResolvedValue({ unread_count: 0 })
  vi.spyOn(apiModule, 'fetchAPI').mockResolvedValue([1, 2].map(id => ({
    id, name: `Printer ${id}`, gcode_state: 'RUNNING', last_seen: new Date().toISOString(),
  })))
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
  const view = render(<App />, { wrapper: ({ children }) =>
    <QueryClientProvider client={client}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider> })
  const name = 'Emergency controls, 2 active prints'
  await screen.findByText('Last row')
  const toggle = await screen.findByRole('button', { name })
  return { view, name, toggle }
}

it.each(['classic', 'fjord', 'foundry'])('%s renders emergency controls in the app scroller alongside the mobile navigation', async family => {
  try {
    const { view, toggle } = await renderEmergencyLayout(family)
    expect(screen.getByRole('main')).toBe(toggle.parentElement)
    expect(screen.getByRole('navigation')).toContainElement(screen.getByRole('button', { name: 'More' }))
    fireEvent.click(toggle)
    expect(screen.getByRole('region', { name: 'Emergency printer controls' })).toBeInTheDocument()
    vi.spyOn(permissions, 'getCurrentUser').mockReturnValue({ role: 'viewer', username: 'Viewer' })
    view.rerender(<App />)
    expect(toggle).not.toBeInTheDocument()
  } finally { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); delete document.documentElement.dataset.themeFamily }
})

// Keep React mounted in Chromium for lane measurement, focus and real booking clicks.
let timelineScript: string
async function openTimeline(page: Page, family = 'classic', mode = 'dark') {
  await page.clock.setFixedTime(new Date('2026-10-12T00:15:00Z'))
  await page.route('**/*', route => {
    switch (new URL(route.request().url()).pathname) {
      case '/': return route.fulfill({ contentType: 'text/html', body:
        `<!doctype html><html class="${mode}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><div id="root" style="height:480px"></div></html>` })
      case '/api/auth/me': return route.fulfill({ json: { id: 2, role: 'operator', username: 'Operator' } })
      case '/api/permissions': return route.fulfill({ json: { page_access: {}, action_access: { 'timeline.move': ['operator'] } } })
      default: return route.abort()
    }
  })
  await page.goto('http://timeline.test/')
  await page.addScriptTag({ content: timelineScript })
}

const reviewCases = (['de', 'ja', 'it'] as const).flatMap(locale =>
  (locale === 'de' ? [360, 390, 1280] : locale === 'it' ? [360, 1280] : [390, 1280]).map(width => ({ locale, width })))

async function reviewScreens(locale: 'de' | 'ja' | 'it', width: number) {
  const { default: Dashboard } = await vi.importActual<typeof import('../pages/dashboard/Dashboard')>('../pages/dashboard/Dashboard')
  const t = translator(locale)
  localStorage.setItem('odin-locale', locale)
  localStorage.removeItem('odin-spools-reorder')
  document.documentElement.dataset.themeFamily = 'classic'
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: width < 640 && query === '(max-width: 639px)' }))
  const camera = { id: 9, name: 'Printer 9', model: 'Model 12', nickname: 'Bench', camera_enabled: true, filament_slots: [], gcode_state: 'IDLE' }
  vi.stubGlobal('fetch', vi.fn(async url => Response.json(String(url) === '/api/cameras' ? [camera] : [])))
  vi.spyOn(apiModule.alerts, 'unreadCount').mockResolvedValue({ unread_count: 400 })
  const alertRows = [true, false].map((condition_active, id) => ({
    id, title: 'Alert ' + id, alert_type: 'printer_offline', severity: 'warning', condition_active, created_at: new Date().toISOString(),
  }))
  vi.spyOn(apiModule.alerts, 'list').mockResolvedValue(alertRows as any)
  const subscribe = vi.fn()
  vi.mocked(usePushNotifications).mockReturnValue({ isSupported: true, isSubscribed: false, permission: 'default', loading: false, subscribe } as any)
  const stalled = t('camera.stalled', { time: '09:41:08' })
  vi.spyOn(picture, 'default').mockReturnValue({
    videoRef: { current: null }, status: 'live', retry: noop, fallback: false, stalled,
    health: 'ok', noPicture: null, failed: false,
    image: { transport: 'mjpeg', live: false, loaded: false, failed: false },
    fallbackProps: { cameraId: camera.id, active: false, onState: noop, noPicture: null },
  })
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
  const job = { id: 1, status: 'pending', item_name: 'Bracket', priority: 1, hold: true, quantity: 1, is_locked: false }
  const spool = { id: 7, filament_name: 'Sky', filament_brand: 'Test', filament_material: 'PLA', color_name: 'Sky', color_hex: '13579B',
    status: 'active', remaining_weight_g: 50, initial_weight_g: 1000, org_write_allowed: true }
  const start = new Date()
  start.setHours(0, 0, 0, 0)
  client.setQueryData(['stats'], { jobs: {} })
  const user = { id: 1, username: 'Admin', role: 'admin', group_id: null }
  vi.spyOn(permissions, 'getCurrentUser').mockReturnValue(user)
  client.setQueryData(['auth', 'me'], user)
  client.setQueryData(['alerts', 'list', 'all', undefined, user.id], { pages: [{ rows: alertRows, next: undefined }], pageParams: [{}] })
  client.setQueryData(['printers'], [camera])
  client.setQueryData(['printers', 'active'], [camera])
  client.setQueryData(['cameras', 1, null, 'admin', null], [camera])
  client.setQueryData(['dash-alert-summary'], { total: 40, maintenance_overdue: 0 })
  client.setQueryData(['alert-summary'], { total: 3, print_failed: 0, spool_low: 3, maintenance_overdue: 0 })
  client.setQueryData(['jobs', 'list', '', null, '', '', false], { pages: [{ items: [job], total: 1 }], pageParams: [0] })
  client.setQueryData(['timeline', start.toISOString(), 7], { slots: [] })
  client.setQueryData(['jobs', 'waiting-counts', null], [8, 3, 2])
  for (const status of ['active', 'all']) client.setQueryData(['spools', status, null], [spool])
  client.setQueryData(['spools', 'reorder', null], [{ material: 'PLA', color: 'SKY', color_name: 'Sky', reorder: true,
    sealed_rolls: 0, sealed_g: 0, open_g: 50, total_g: 50, threshold_g: 100, shortfall_g: 50 }])
  const view = mount(<I18nProvider localOnly>
    <div className="p-4"><AlertBell /></div><Alerts /><Dashboard />
    <div className="p-4"><NotificationsTab /></div>
    <div data-review-jobs><Jobs /></div><div className="h-[640px]"><Timeline /></div>
    <Spools /><Cameras /><Routes><Route path="/cameras/:id" element={<CameraDetail />} /></Routes>
  </I18nProvider>, client, '/cameras/9')
  await screen.findByText(t('alerts.unread_count', { count: 400 }))
  expect(screen.getByRole('button', { name: t('frame.unread', { count: 400 }) })).toHaveTextContent('99+')
  expect(screen.queryByText(t('jobRun.start_by_hand'))).toBeNull()
  expect(screen.getByText(t('jobMapping.release_hold'))).toBeVisible()
  expect(screen.getByText(t('planner.of_which_held', { count: 3 }))).toHaveAttribute('href', '/jobs?status=pending&held=1')
  expect(screen.getByText(t('planner.scheduled_held', { count: 2 }))).toHaveAttribute('href', '/jobs?status=scheduled&held=1')
  expect(screen.getByTitle(t('cameraView.take_snapshot'))).toBeVisible()
  expect(screen.getByText(t('dashboard.alerts')).closest('a')).toHaveAttribute('href', '/alerts?filter=dashboard')
  expect(screen.getAllByText(stalled)).toHaveLength(2)
  for (const key of ['alerts.still', 'alerts.resolved', 'waiting.hold', 'dashboard.alert_history'] as const) {
    expect(screen.getByText(t(key))).toBeVisible()
  }
  for (const key of ['jobs.edit', 'jobs.again', 'jobs.cancel', 'jobs.delete'] as const) {
    expect(screen.getByRole('button', { name: t(key) })).toBeVisible()
  }
  const stock = screen.getByText(t('stock.to_order') + ' (1)')
  expect(stock.closest('details')).not.toHaveAttribute('open')
  expect(screen.getByPlaceholderText(t('spools.search')).compareDocumentPosition(stock) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(subscribe).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText(t('notify.enable_push')))
  expect(subscribe).toHaveBeenCalledOnce()
  const html = view.container.innerHTML
  view.unmount()
  client.clear()
  return { html, t, stalled }
}

function clearReviewScreens() {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.mocked(usePushNotifications).mockReset()
  delete document.documentElement.dataset.themeFamily
  localStorage.removeItem('odin-locale')
  localStorage.removeItem('odin-spools-reorder')
}

it.each(reviewCases)('review controls in $locale with the $width layout', async ({ locale, width }) => {
  try { await reviewScreens(locale, width) } finally { clearReviewScreens() }
})

// Same opt-in as RestartQuestion.render.test.tsx: uses installed Chromium only,
// setContent rather than a server, and refuses all browser network requests.
describe.skipIf(process.env.ODIN_BROWSER_RENDER !== '1')('phone-width rendered layout', () => {
  beforeAll(async () => {
    const from = join(src, 'index.css')
    css = (await postcss([tailwind()]).process(await readFile(from, 'utf8'), { from })).css
    const { build } = await import('vite')
    // Under Vitest the build would use the development JSX runtime, which production React lacks.
    const bundle = await build({ configFile: false, publicDir: false, logLevel: 'silent', mode: 'production', oxc: { jsx: { development: false } },
      define: { 'process.env.NODE_ENV': '"production"' },
      build: { write: false, lib: { entry: 'src/test/reservationTimelineFixture.tsx', name: 'TimelineFixture', formats: ['iife'] } } })
    const output = Array.isArray(bundle) ? bundle[0] : bundle
    if (!('output' in output)) throw new Error('Expected a browser bundle')
    timelineScript = output.output.find(chunk => chunk.type === 'chunk')!.code
    browser = await chromium.launch({ headless: true })
  }, 30000)
  afterAll(async () => { await browser?.close() })
  afterEach(() => { cleanup(); vi.restoreAllMocks(); delete document.documentElement.dataset.themeFamily })

  it.each([320, 375, 1280])('separates the Classic dashboard state and temperatures at %ipx', async width => {
    const { PrinterCard: DashboardCard } = await vi.importActual<typeof import('../pages/dashboard/Dashboard')>('../pages/dashboard/Dashboard')
    document.documentElement.dataset.themeFamily = 'classic'
    const printer = { id: 1, name: 'Press', last_seen: new Date().toISOString(), gcode_state: 'PAUSE',
      nozzle_temp: 215, nozzle_target_temp: 220, bed_temp: 100, bed_target_temp: 105 }
    const page = await browser.newPage({ viewport: { width, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      for (const locale of ['en', 'de', 'es', 'it', 'ja'] as const) {
        localStorage.setItem('odin-locale', locale)
        const view = mount(<I18nProvider localOnly>
          <DashboardCard printer={printer} hasCamera={false} onCameraClick={noop} onClick={noop} />
        </I18nProvider>)
        await page.setContent(`<!doctype html><html data-theme-family="classic"><style>${css}</style>
          <body class="p-4 md:p-6 md:ml-64"><div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">${view.container.innerHTML}</div></body></html>`)
        const footer = page.locator('.dashboard-printer-card > div:last-child')
        const readings = footer.locator('.printer-number')
        const state = footer.locator('.rounded-full + span')
        const label = (await state.boundingBox())!
        const temps = (await readings.boundingBox())!
        expect(temps.x >= label.x + label.width + 6 || temps.y >= label.y + label.height + 6, locale).toBe(true)
        expect(await readings.evaluate(el => {
          const row = getComputedStyle(el.parentElement!)
          return row.flexWrap === 'wrap' && parseFloat(row.columnGap) > 0 && parseFloat(row.rowGap) > 0
        }), locale).toBe(true)
        expect(await state.textContent()).toBe(translator(locale)('printers.paused'))
        expect(await footer.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
        expect(await readings.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
        view.unmount()
      }
    } finally { localStorage.removeItem('odin-locale'); await page.close() }
  })

  it.each(['classic', 'foundry', 'fjord'])('fits a starting-count review on a %s phone', async family => {
    document.documentElement.dataset.themeFamily = family
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
    vi.spyOn(square, 'status').mockResolvedValue({ connected: true, revision: 'r', mappings: [] })
    const page = await browser.newPage({ viewport: { width: 360, height: 640 }, hasTouch: true })
    try {
      const view = mount(<ReviewStockAddition id="addition" close={noop} saved={noop}
        outputs={[{ product_id: 1, product_name: 'LongName'.repeat(25), kind: 'main', expected: 3, accepted: 3, rejected: 0 }]}/>)
      await screen.findByText('No starting count yet')
      fireEvent.click(screen.getByLabelText(/^Already counted/))
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><style>${css}</style><body>${view.container.innerHTML}</body></html>`)
      const dialog = page.getByRole('dialog')
      expect(await dialog.getByRole('radio').count()).toBe(2)
      expect(await dialog.getByRole('button', { name: 'Withdraw' }).isEnabled()).toBe(true)
      expect(await dialog.evaluate(el => [...el.querySelectorAll('form, fieldset, button')].every(
        node => node.scrollWidth <= node.clientWidth && node.getBoundingClientRect().right <= innerWidth))).toBe(true)
    } finally { vi.unstubAllGlobals(); await page.close() }
  })

  it.each(['classic', 'foundry'])('fits plate plans with a long object name and file picker on a %s phone', async family => {
    document.documentElement.dataset.themeFamily = family
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
    client.setQueryData(['plate-plan', 'sample'], {
      id: 'sample', revision: 1, name: 'Batch'.repeat(35), printer_id: 7, printer_available: true, printer_model: 'XL',
      bed_x_mm: 300, bed_y_mm: 200, items: [{ name: 'LongObject'.repeat(15), print_file_id: 8, object: '1', available: true }],
      layout: [{ plate: 1, sliced_print_file_id: null, placements: [{ key: '8:1', x: 5, y: 5, w: 80, d: 60, copy: 1 }] }],
    })
    client.setQueryData(['print-files', 'planner', null, ''], [{ id: 1, filename: 'Return'.repeat(40) + '.3mf' }])
    vi.spyOn(platePlans, 'get').mockResolvedValue(client.getQueryData(['plate-plan', 'sample']))
    const view = mount(<Routes><Route path="/plate-plans/:id" element={<PlatePlans />} /></Routes>, client, '/plate-plans/sample')
    fireEvent.click(screen.getByText('Tie a sliced file'))
    const page = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body>${view.container.innerHTML}</body></html>`)
      expect(await page.getByRole('button', { name: 'Download project (.3mf)' }).isVisible()).toBe(true)
      expect(await page.getByRole('combobox').isVisible()).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('TV display link creation and copy fit at 390 px in %s', async family => {
    document.documentElement.dataset.themeFamily = family
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
    vi.spyOn(apiModule.apiTokens, 'create').mockResolvedValue({ token: 'x'.repeat(60) } as any)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      const view = mount(<TVDisplayLink />)
      fireEvent.click(screen.getByRole('button', { name: 'Create TV display link' }))
      const dialog = within(screen.getByRole('dialog'))
      const check = async () => {
        await page.setContent(`<!doctype html><html data-theme-family="${family}"><style>${css}</style><body>${view.container.innerHTML}</body></html>`)
        expect(await page.getByRole('dialog').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      }
      await check()
      fireEvent.change(dialog.getByLabelText('Display name'), { target: { value: 'Office' } })
      fireEvent.click(dialog.getByRole('button', { name: 'Create TV display link' }))
      await dialog.findByText('Copy')
      await check()
      expect(await page.getByRole('button', { name: 'Copy' }).isVisible()).toBe(true)
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it.each([320, 639, 640])('fits available hours and planned maintenance and shows the right admin controls at %d px', async width => {
    const page = await browser.newPage({ viewport: { width, height: 800 } })
    try {
      await page.route('**/*', route => route.abort())
      const phone = await page.evaluate(() => matchMedia('(max-width: 639px)').matches)
      vi.stubGlobal('matchMedia', (query: string) => ({ matches: phone && query === '(max-width: 639px)' }))
      const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
      client.setQueryData(['auth', 'me'], { role: 'admin' })
      client.setQueryData(['printer-availability', 1], {
        enabled: true, licensed: true, timezone: 'America/New_York', runs_past_end: true,
        weekly: { ...emptyAttendedHours().weekly, mon: [['08:00', '12:00'], ['14:00', '18:00']] },
      })
      client.setQueryData(['config'], { farm_timezone_effective: { zone: 'America/New_York' } })
      client.setQueryData(['timeline', 'maintenance'], [{ id: 12, printer_id: 1, can_cancel: true,
        org_id: null, reserved_for_user_id: null, starts_at: '2099-07-02T11:00:00Z', ends_at: '2099-07-02T12:00:00Z' }])
      const view = mount(<><PlannedMaintenance printer={{ id: 1, name: 'West' }} /><AvailableHours printerId={1} /></>, client)
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style><main class="p-4">${view.container.innerHTML}</main>`)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
      expect(await page.getByRole('switch').count()).toBe(width < 640 ? 0 : 1)
      for (const name of ['Plan maintenance', 'Cancel']) {
        expect(await page.getByRole('button', { name, exact: true }).count()).toBe(width < 640 ? 0 : 1)
      }
      expect(await page.getByText(/Maintenance ·/).count()).toBe(width < 640 ? 0 : 1)
      if (width < 640) {
        expect(await page.getByText('Set available hours on a computer.').isVisible()).toBe(true)
        expect(await page.getByText('Mon 08:00-12:00, 14:00-18:00').isVisible()).toBe(true)
      } else {
        expect(await page.getByLabel('Monday window 2 end').isVisible()).toBe(true)
      }
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it.each(['classic', 'foundry'])('fits the live updates notice at 320 px in %s', async family => {
    const page = await browser.newPage({ viewport: { width: 320, height: 640 } })
    try {
      await page.route('**/*', route => route.abort())
      for (const locale of ['en', 'de', 'es', 'it', 'ja']) {
        localStorage.setItem('odin-locale', locale)
        const view = render(<I18nProvider localOnly><LiveUpdatesNotice paused /></I18nProvider>)
        await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><style>${css}</style><body>${view.container.innerHTML}</body></html>`)
        expect(await page.getByRole('status').evaluate(el => el.scrollWidth <= el.clientWidth), locale).toBe(true)
        expect(await page.evaluate(() => document.documentElement.scrollWidth), locale).toBeLessThanOrEqual(320)
        view.unmount()
      }
    } finally {
      localStorage.removeItem('odin-locale')
      await page.close()
    }
  })

  it.each(['classic', 'foundry'])('fits filament correction and undo at 320 px in %s', async family => {
    const page = await browser.newPage({ viewport: { width: 320, height: 720 } })
    try {
      await page.route('**/*', route => route.abort())
      for (const locale of ['en', 'de', 'es', 'it', 'ja'] as const) {
        localStorage.setItem('odin-locale', locale)
        const t = translator(locale)
        for (const corrected of [false, true]) {
          const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
          const line = { spool_id: 1234567, grams_recorded: 123.45, grams_used: 0, can_correct: !corrected,
            correction: corrected ? { by: 'Operator'.repeat(18), at: correction.at, grams_recorded: 123.45, grams_corrected: 0 } : null }
          client.setQueryData(['filament-correction', 1], { spools: [line] })
          const view = mount(<I18nProvider localOnly><FilamentAccounting archive={{ id: 1, accounting_state: 'accounted' } as any} /></I18nProvider>, client)
          if (!corrected) fireEvent.click(screen.getByRole('button', { name: t('archive.correct_filament') }))
          await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><style>${css}</style><body><main class="p-5">${view.container.innerHTML}</main></body></html>`)
          const button = page.getByRole('button', { name: corrected ? t('piece.undo') : t('archive.save_correction') })
          expect(await button.isVisible(), locale).toBe(true)
          expect(await page.evaluate(() => document.documentElement.scrollWidth), locale).toBeLessThanOrEqual(320)
          view.unmount()
        }
      }
    } finally {
      localStorage.removeItem('odin-locale')
      await page.close()
    }
  })

  it.each(['classic', 'foundry', 'fjord'])('fits the shortfall review at 320 px in %s', async family => {
    const page = await browser.newPage({ viewport: { width: 320, height: 720 } })
    document.documentElement.dataset.themeFamily = family
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
    try {
      await page.route('**/*', route => route.abort())
      for (const locale of ['en', 'de', 'es', 'it', 'ja'] as const) {
        localStorage.setItem('odin-locale', locale)
        const t = translator(locale)
        const archive = { id: 1, accounting_state: 'reconciliation_required', shortfall_closable: true, shortfall_movable: true,
          consumption: [{ spool_id: 1234567, grams_used: 1234.567, inventory_shortfall_g: 123.4 },
            { spool_id: 9876543, grams_used: 1000, inventory_shortfall_g: 90 }] }
        const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
        client.setQueryData(['settlement-spools'], [{ id: 17, filament_name: 'LongFilamentName'.repeat(12) }])
        client.setQueryData(['filament-shortfall-options', 1], { movable: true,
          entries: archive.consumption.map(row => ({ ...row, shortfall_g: row.inventory_shortfall_g })),
          suggested: [{ spool_id: 17, fell_g: 123.4 }] })
        for (const action of ['archive.keep_as_recorded', 'archive.another_roll_took_over']) {
          const title = t(action)
          const view = mount(<I18nProvider localOnly><FilamentAccounting archive={archive as any} /></I18nProvider>, client)
          fireEvent.click(screen.getByRole('button', { name: title }))
          await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><style>${css}</style><body>${view.container.innerHTML}</body></html>`)
          const dialog = page.getByRole('dialog', { name: title })
          const confirm = action === 'archive.keep_as_recorded' ? title : t('archive.move_grams', { grams: (123.4).toLocaleString(locale) })
          expect(await dialog.getByRole('button', { name: confirm }).isVisible(), locale).toBe(true)
          expect(await dialog.evaluate(el => [el, ...el.querySelectorAll('div')].every(node => node.scrollWidth <= node.clientWidth)), locale).toBe(true)
          expect(await page.evaluate(() => document.documentElement.scrollWidth), locale).toBeLessThanOrEqual(320)
          view.unmount()
        }
      }
    } finally {
      localStorage.removeItem('odin-locale')
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it.each([390, 1280])('settlement queue and actions fit at %i px', async width => {
    const page = await browser.newPage({ viewport: { width, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
      const row = queuePrint(1)
      row.print_name = 'LongPrintName'.repeat(12)
      row.lines[0].spool_label = 'LongSpoolName'.repeat(12)
      client.setQueryData(['settlement-queue'], { pages: [{ rows: [row, queuePrint(2)], total: 2, next_after: null }], pageParams: [undefined] })
      client.setQueryData(['filament-settlement', 1, []], printPreview(1))
      client.setQueryData(['filament-settlement', 1, [17]], printPreview(1))
      client.setQueryData(['settlement-spools'], [{ id: 17, filament_name: 'LongFilamentName'.repeat(12) }])
      const view = mount(<SettleQueue />, client, '/archives/settle')
      await screen.findByLabelText('Spool 1')
      const layout = async () => {
        await page.setContent(`<!doctype html><html><meta name="viewport" content="width=device-width"><style>${css}</style><body><main>${view.container.innerHTML}</main></body></html>`)
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
      }
      await layout()
      const queue = page.locator('#print-queue')
      expect(await queue.isVisible()).toBe(width >= 1024)
      if (width < 1024) {
        fireEvent.click(screen.getByRole('button', { name: /Prints to review/ }))
        await layout()
        expect(await queue.isVisible()).toBe(true)
      }
      const list = (await queue.boundingBox())!
      const print = (await page.locator('article').boundingBox())!
      if (width >= 1024) expect(list.x + list.width).toBeLessThanOrEqual(print.x)
      else expect(list.y + list.height).toBeLessThanOrEqual(print.y)
      for (const name of ['Settle', 'Skip']) {
        const button = page.getByRole('button', { name, exact: true })
        await button.click({ trial: true, timeout: 2500 })
        const box = (await button.boundingBox())!
        expect(box.x).toBeGreaterThanOrEqual(0)
        expect(box.x + box.width).toBeLessThanOrEqual(width)
        expect(box.height).toBeGreaterThanOrEqual(44)
      }
    } finally { await page.close() }
  })

  it.each(reviewCases)('review screens fit $width px in $locale', async ({ locale, width }) => {
    const page = await browser.newPage({ viewport: { width, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      const { html, t, stalled } = await reviewScreens(locale, width)
      await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="classic"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main>${html}</main></body></html>`)
      for (const text of [t('alerts.unread_count', { count: 400 }), t('alerts.still'), t('alerts.resolved'), t('dashboard.alerts'),
        t('dashboard.alert_history'), t('notify.enable_push'), t('waiting.hold'), t('jobMapping.release_hold'), t('planner.waiting'),
        t('planner.of_which_held', { count: 3 }), t('planner.scheduled_held', { count: 2 }), t('stock.to_order') + ' (1)', '#13579B', 'Bench · Model 12', stalled]) {
        const line = page.getByText(text, { exact: text !== t('planner.waiting') }).filter({ visible: true }).first()
        expect(await line.isVisible(), text).toBe(true)
        expect(await line.evaluate(el => el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1), text).toBe(true)
      }
      const actions = page.locator('[data-review-jobs]')
      for (const key of ['jobs.edit', 'jobs.again', 'jobs.cancel', 'jobs.delete'] as const) {
        const button = actions.getByRole('button', { name: t(key), exact: true })
        if (width >= 1024) expect(await button.getByText(t(key)).isVisible()).toBe(true)
        else {
          const box = await button.boundingBox()
          expect(box?.width).toBeGreaterThanOrEqual(44)
          expect(box?.height).toBeGreaterThanOrEqual(44)
        }
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
      await page.getByText(t('stock.to_order') + ' (1)').click()
      expect(await page.locator('[data-reorder-stock]').getByText('#13579B').isVisible()).toBe(true)
    } finally { clearReviewScreens(); await page.close() }
  }, 20000)

  it.each(['de', 'it'] as const)('fits %s first setup at 360 and 1280 px', async locale => {
    const t = translator(locale)
    localStorage.setItem('odin-locale', locale)
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ has_users: false })))
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        const view = mount(<I18nProvider localOnly><Setup /></I18nProvider>, undefined, '/setup')
        for (const [index, label] of [t('wizard.start'), t('wizard.create')].entries()) {
          const button = await view.findByRole('button', { name: label })
          expect(button).toBeVisible()
          const html = view.container.innerHTML
          for (const width of [360, 1280]) {
            await page.setViewportSize({ width, height: 800 })
            await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="/setup">${html}</main></body></html>`)
            expect(await page.getByRole('button', { name: label }).isVisible()).toBe(true)
            expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
            expect(await page.locator('button, h1, h2, p, label').evaluateAll(elements => elements.every(el => {
              const rect = el.getBoundingClientRect()
              return rect.left >= 0 && rect.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1
            }))).toBe(true)
          }
          if (index === 0) fireEvent.click(button)
        }
        view.unmount()
      }
    } finally {
      await page.close()
      vi.unstubAllGlobals()
      localStorage.removeItem('odin-locale')
    }
  })

  it.each(['de', 'it'] as const)('fits %s consumables at 360 and 1280 px', async locale => {
    const t = translator(locale)
    localStorage.setItem('odin-locale', locale)
    vi.spyOn(permissions, 'canDo').mockImplementation(action => action !== 'products.edit')
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
        client.setQueryData(['consumables', ''], [{ id: 1, name: 'M4', unit: 'box', current_stock: 2, status: 'active' }])
        const view = mount(<I18nProvider localOnly><Consumables /></I18nProvider>, client, '/consumables')
        expect(await view.findByRole('button', { name: t('supply.add') })).toBeVisible()
        expect(await view.findByTitle(t('supply.adjust_stock'))).toBeVisible()
        const html = view.container.innerHTML
        view.unmount()
        for (const width of [360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="/consumables">${html}</main></body></html>`)
          expect(await page.getByRole('button', { name: t('supply.add') }).isVisible()).toBe(true)
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
          expect(await page.locator('h1, button, select, input').evaluateAll(elements => elements.every(el => {
            // A wide table scrolls inside its own card.
            for (let box = el.closest('table')?.parentElement; box; box = box.parentElement) {
              if (['auto', 'scroll'].includes(getComputedStyle(box).overflowX)) return true
            }
            const rect = el.getBoundingClientRect()
            return rect.left >= 0 && rect.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1
          }))).toBe(true)
        }
      }
    } finally {
      await page.close()
      localStorage.removeItem('odin-locale')
    }
  })

  it.each([
    ['de', '/education'], ['it', '/education'], ['de', '/detections'], ['it', '/detections'],
  ] as const)('fits %s %s at 360 and 1280 px', async (locale, path) => {
    const t = translator(locale)
    localStorage.setItem('odin-locale', locale)
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        const client = new QueryClient({ defaultOptions: { queries: { enabled: false, staleTime: Infinity } } })
        const education = path === '/education'
        if (education) {
          const user = { id: 1, username: 'learner', role: 'viewer', group_id: 7 }
          const audience = educationAudience(user)
          client.setQueryData(['auth', 'me'], user)
          client.setQueryData(['education-mode', audience], { enabled: true })
          client.setQueryData(['education-capabilities', audience], {
            education_enabled: true, student: true, manager: true, student_cost_center_ids: [1], managed_cost_center_ids: [1],
          })
          client.setQueryData(['education-centers', audience, false, null], {
            pages: [{ items: [{ id: 1, active: true, counts: { active_grants: 2, active_printers: 1 } }] }], pageParams: [undefined],
          })
        } else {
          const user = { id: 3, username: 'admin', role: 'admin', group_id: null, email: 'admin@example.test', is_active: true, created_at: '2026-01-01' }
          const audience = maintenanceAudience(user)
          client.setQueryData(['auth', 'me'], user)
          client.setQueryData(['vision-stats', audience], { days: 7, by_type: { spaghetti: 1 }, accuracy_pct: 75, total_reviewed: 4 })
          client.setQueryData(['vision-detections', audience, 'pending-probe'], { total: 1 })
          client.setQueryData(['printers', 'vision-maintenance', audience], [{ id: 7, name: 'Printer 7' }])
          client.setQueryData(['vision-detections', audience, '', '', '', '', 0], { total: 1, items: [
            { id: 1, printer_id: 7, printer_name: 'Printer 7', detection_type: 'spaghetti', status: 'pending', source: 'vigil', created_at: '2026-11-13T12:00:00' },
          ] })
        }
        const subtitle = education ? t('edu.classes_student_submissions_teacher_review_and_authorized') : t('vis.ai_detected_print_failures_from_camera_feeds')
        // The workbench tab strip scrolls horizontally by design.
        const selectors = education ? 'h1, h2, p, .grid button, .grid .font-mono' : 'h1, p, select, button'
        const view = mount(<I18nProvider localOnly>{education ? <EducationWorkbench /> : <Detections />}</I18nProvider>, client, path)
        expect(await view.findByText(subtitle)).toBeVisible()
        const html = view.container.innerHTML
        view.unmount()
        client.clear()
        for (const width of [360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="${path}">${html}</main></body></html>`)
          expect(await page.getByText(subtitle).isVisible()).toBe(true)
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
          expect(await page.locator(selectors).evaluateAll(elements => elements.filter(el => el.getClientRects().length).flatMap(el => {
            for (let box = el.closest('table')?.parentElement; box; box = box.parentElement) {
              if (['auto', 'scroll'].includes(getComputedStyle(box).overflowX)) return []
            }
            const rect = el.getBoundingClientRect()
            return rect.left >= 0 && rect.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1 ? [] : [el.textContent]
          }))).toEqual([])
        }
      }
    } finally {
      await page.close()
      localStorage.removeItem('odin-locale')
    }
  })

  it.each(['de', 'it'] as const)('fits %s Analytics at 360 and 1280 px', async locale => {
    const t = translator(locale)
    localStorage.setItem('odin-locale', locale)
    vi.spyOn(apiModule, 'getEnergyRate').mockResolvedValue({ energy_cost_per_kwh: 0.2 })
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
        client.setQueryData(['analytics', 30], analyticsWire)
        client.setQueryData(['failure-analytics', 30], failuresWire)
        const view = mount(<I18nProvider localOnly><Analytics /></I18nProvider>, client, '/analytics')
        expect(await view.findByText(t('metrics.subtitle'))).toBeVisible()
        expect(await view.findByText(t('metrics.ranked'))).toBeVisible()
        const html = view.container.innerHTML
        view.unmount()
        for (const width of [360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="/analytics">${html}</main></body></html>`)
          expect(await page.getByText(t('metrics.subtitle')).isVisible()).toBe(true)
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
          expect(await page.locator('h1, h3, select, th').evaluateAll(elements => elements.every(el => {
            // A wide table scrolls inside its own card.
            for (let box = el.closest('table')?.parentElement; box; box = box.parentElement) {
              if (['auto', 'scroll'].includes(getComputedStyle(box).overflowX)) return true
            }
            const rect = el.getBoundingClientRect()
            return rect.left >= 0 && rect.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1
          }))).toBe(true)
        }
      }
    } finally {
      await page.close()
      localStorage.removeItem('odin-locale')
    }
  })

  it.each(['de', 'it'] as const)('fits the %s license screen at 360 and 1280 px', async locale => {
    localStorage.setItem('odin-locale', locale)
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ language: locale, trial: true, valid: false, expired: true, tier: 'community' })))
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        for (const width of [360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          vi.stubGlobal('matchMedia', () => ({ matches: width < 640, addEventListener: noop, removeEventListener: noop }))
          const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
          client.setQueryData(['auth', 'me'], { id: 1, role: 'admin', group_id: null })
          const view = mount(<I18nProvider><LicenseTab /></I18nProvider>, client)
          expect(await view.findByText(translator(locale)('license.trial_ended'))).toBeVisible()
          const html = view.container.innerHTML
          view.unmount()
          await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="/settings">${html}</main></body></html>`)
          expect(await page.getByText(translator(locale)('license.trial_ended')).isVisible()).toBe(true)
          expect(await page.locator('button').evaluateAll(buttons => buttons.length > 0 && buttons.every(el => {
            const rect = el.getBoundingClientRect()
            return rect.left >= 0 && rect.right <= innerWidth && el.scrollWidth <= el.clientWidth + 1
          }))).toBe(true)
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
        }
      }
    } finally {
      vi.unstubAllGlobals()
      await page.close()
      localStorage.removeItem('odin-locale')
    }
  })

  it.each(['de', 'it'] as const)('fits the %s permissions screen at 360 and 1280 px', async locale => {
    localStorage.setItem('odin-locale', locale)
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ language: locale })))
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        for (const width of [360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          vi.stubGlobal('matchMedia', () => ({ matches: width < 640, addEventListener: noop, removeEventListener: noop }))
          const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
          client.setQueryData(['permissions'], { page_access: { dashboard: ['admin'] }, action_access: { 'orders.shopify_manage': ['admin'] } })
          const view = mount(<I18nProvider><Permissions /></I18nProvider>, client)
          const heading = translator(locale)('permissions.action_permissions')
          expect(await view.findByText(heading)).toBeVisible()
          const html = view.container.innerHTML
          view.unmount()
          await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="/permissions">${html}</main></body></html>`)
          expect(await page.getByText(heading, { exact: true }).isVisible()).toBe(true)
          const switches = page.locator('table [role=switch]')
          expect(await switches.count()).toBe(6)
          for (const control of await switches.all()) {
            await control.scrollIntoViewIfNeeded()
            expect(await control.evaluate(el => {
              const rect = el.getBoundingClientRect()
              return rect.left >= 0 && rect.right <= innerWidth
            })).toBe(true)
          }
          expect(await page.locator('th, td').evaluateAll(cells => cells.every(el => el.scrollWidth <= el.clientWidth + 1))).toBe(true)
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
        }
      }
    } finally {
      vi.unstubAllGlobals()
      await page.close()
      localStorage.removeItem('odin-locale')
    }
  })

  it.each(['de', 'it'] as const)('keeps every %s settings tab reachable at 360 and 1280 px', async locale => {
    const t = translator(locale)
    localStorage.setItem('odin-locale', locale)
    vi.stubGlobal('fetch', vi.fn(async (path: string) => Response.json(
      path === '/api/settings/language' ? { language: locale } : { configured: false },
    )))
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        for (const width of [360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          vi.stubGlobal('matchMedia', (query: string) => ({
            matches: query === '(max-width: 639px)' && width < 640, addEventListener: () => {}, removeEventListener: () => {},
          }))
          const view = mount(<I18nProvider><Settings /></I18nProvider>, undefined, '/settings')
          expect(await view.findByText(t('settings.notifications'), { selector: 'button' })).toBeVisible()
          const html = view.container.innerHTML
          view.unmount()
          await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="/settings">${html}</main></body></html>`)
          const tabs = page.locator('[data-scrolltabs] button')
          expect(await tabs.count()).toBe(10)
          expect(await tabs.allTextContents()).toContain(t('settings.notifications'))
          for (const tab of await tabs.all()) {
            await tab.evaluate(el => el.scrollIntoView({ inline: 'nearest', block: 'nearest' }))
            expect(await tab.evaluate(el => {
              const rect = el.getBoundingClientRect()
              const strip = el.closest('[data-scrolltabs]')!.firstElementChild!.getBoundingClientRect()
              return rect.left >= Math.max(0, strip.left) - 1 && rect.right <= Math.min(innerWidth, strip.right) + 1
                && el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1
            }), `${family} ${width} ${await tab.textContent()}`).toBe(true)
          }
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
        }
      }
    } finally {
      vi.unstubAllGlobals()
      localStorage.removeItem('odin-locale')
      await page.close()
    }
  }, 60000)

  it.each(['de', 'it'] as const)('fits %s models, archives and printer setup at 360 and 1280 px', async locale => {
    const t = translator(locale)
    localStorage.setItem('odin-locale', locale)
    vi.spyOn(apiModule, 'fetchAPI').mockResolvedValue({ language: locale })
    vi.spyOn(apiModule.filaments, 'combined').mockResolvedValue([])
    vi.spyOn(permissions, 'canDo').mockReturnValue(true)
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        for (const width of [360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' && width < 640 }))
          const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
          client.setQueryData(['models', '', null, {}], [{ id: 1, name: 'Bracket', default_filament_type: 'PLA' }])
          client.setQueryData(['archives', 1, '', '', '', '', ''], { total: 1, farm_timezone: 'America/New_York', items: [
            { id: 1, print_name: 'Gear', printer_display: 'Synthetic', status: 'completed', completed_at: '2026-03-09 03:59:00', tags: [] },
          ] })
          const library = mount(<I18nProvider><Models /></I18nProvider>, client, '/models')
          expect(await library.findByText(t('library.add_model'))).toBeVisible()
          const list = library.container.innerHTML
          fireEvent.click(screen.getByText(t('library.add_model')))
          const form = screen.getByRole('dialog').outerHTML
          library.unmount()
          const archive = mount(<I18nProvider><Archives /></I18nProvider>, client, '/archives')
          expect(await archive.findByText(t('archive.print_archive'))).toBeVisible()
          const rows = archive.container.innerHTML
          archive.unmount()
          const setup = mount(<I18nProvider><PrinterModal isOpen onClose={noop} onSubmit={vi.fn()} /></I18nProvider>, client, '/printers')
          expect(await screen.findByText(t('setupPrinter.add_new_printer'))).toBeVisible()
          const dialog = screen.getByRole('dialog').outerHTML
          setup.unmount()
          client.clear()
          for (const [path, html, labels] of [
            ['/models', list, [t('library.add_model'), 'Bracket']],
            ['/models', form, [t('library.add_new_model'), t('library.model_name')]],
            ['/archives', rows, [t('archive.print_archive'), t('auditLogs.from'), t('auditLogs.to'), t('planner.farm_time', { zone: 'America/New_York' }), 'Gear']],
            ['/printers', dialog, [t('setupPrinter.add_new_printer'), t('setupPrinter.display_name')]],
          ] as const) {
            await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="${path}">${html}</main></body></html>`)
            const context = `${family} ${width} ${labels[0]}`
            if (path === '/archives') {
              const dates = page.locator('input[type="date"]')
              expect(await dates.count(), context).toBe(2)
              expect(await dates.evaluateAll(inputs => inputs.every(input => {
                const rect = input.getBoundingClientRect()
                return rect.width > 0 && rect.left >= 0 && rect.right <= innerWidth
              })), context).toBe(true)
            }
            for (const label of labels) {
              const line = page.getByText(label, { exact: true }).first()
              expect(await line.isVisible(), context + ' ' + label).toBe(true)
              expect(await line.evaluate(el => {
                const rect = el.getBoundingClientRect()
                return rect.left >= -1 && rect.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1
              }), context + ' ' + label).toBe(true)
            }
            expect(await page.evaluate(() => [document.documentElement, ...document.querySelectorAll('[role=dialog] > div, form')]
              .every(el => el.scrollWidth <= el.clientWidth + 1)), context).toBe(true)
          }
        }
      }
    } finally {
      vi.unstubAllGlobals()
      localStorage.removeItem('odin-locale')
      await page.close()
    }
  }, 60000)

  it.each(['de', 'it'] as const)('fits %s orders, order form and job start at 360 and 1280 px', async locale => {
    const t = translator(locale)
    localStorage.setItem('odin-locale', locale)
    vi.spyOn(apiModule, 'fetchAPI').mockResolvedValue({ language: locale })
    vi.spyOn(permissions, 'getCurrentUser').mockReturnValue({ role: 'viewer', username: 'Viewer' })
    vi.spyOn(apiModule.orders, 'list').mockResolvedValue([{ id: 1, status: 'pending', order_number: 'AB-12345',
      platform: 'direct', customer_name: 'Alex', item_count: 2, revenue: 40 }] as any)
    vi.spyOn(apiModule.products, 'list').mockResolvedValue([])
    vi.spyOn(apiModule.printers, 'list').mockResolvedValue([])
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        const view = mount(<I18nProvider><Orders /></I18nProvider>, undefined, '/orders')
        expect(await screen.findByText(t('orders.new'))).toBeVisible()
        await screen.findAllByTitle(t('order.view_details'))
        const list = view.container.innerHTML
        fireEvent.click(screen.getByText(t('orders.new')))
        fireEvent.click(screen.getByText(t('order.add_item')))
        const form = screen.getByRole('dialog').outerHTML
        view.unmount()
        const job = { id: 1, item_name: 'Bracket', status: 'pending' } as Job
        const run = mount(<I18nProvider><ManualRun job={job} /></I18nProvider>, undefined, '/jobs')
        fireEvent.click(await screen.findByText(t('jobRun.start_by_hand')))
        const dialog = screen.getByRole('dialog').outerHTML
        run.unmount()
        for (const width of [360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          for (const [path, html, labels] of [
            ['/orders', list, ['orders.new', 'order.average_margin', 'order.total_orders']],
            ['/orders', form, ['order.order_number', 'order.line_items', 'order.add_item', 'order.create_order']],
            ['/jobs', dialog, ['jobRun.manual', 'jobRun.start_by_hand', 'common.cancel']],
          ] as const) {
            await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="${path}">${html}</main></body></html>`)
            const context = `${family} ${width} ${labels[0]}`
            if (html === list) {
              const visibleOrders = await page.getByText('AB-12345', { exact: true }).evaluateAll(items =>
                items.filter(el => {
                  const rect = el.getBoundingClientRect()
                  return rect.width > 0 && rect.left >= -1 && rect.right <= innerWidth + 1
                }).length)
              expect(visibleOrders, context).toBe(1)
            }
            for (const key of labels) {
              const line = page.getByText(t(key), { exact: true }).first()
              expect(await line.isVisible(), context + ' ' + key).toBe(true)
              expect(await line.evaluate(el => {
                const rect = el.getBoundingClientRect()
                return rect.left >= -1 && rect.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1
              }), context + ' ' + key).toBe(true)
            }
            expect(await page.evaluate(() => [document.documentElement, ...document.querySelectorAll('[role=dialog] > div, form')]
              .every(el => el.scrollWidth <= el.clientWidth + 1)), context).toBe(true)
          }
        }
      }
    } finally {
      localStorage.removeItem('odin-locale')
      await page.close()
    }
  })

  it.each(['de', 'it'] as const)('fits %s spool list and edit form at 360 and 1280 px', async locale => {
    const t = translator(locale)
    localStorage.setItem('odin-locale', locale)
    vi.spyOn(apiModule, 'fetchAPI').mockResolvedValue({ language: locale })
    vi.spyOn(apiModule.config, 'get').mockResolvedValue({ spoolman_url: null } as any)
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false, staleTime: Infinity } } })
        const spool = { id: 7, filament_name: 'Sky', filament_brand: 'Test', filament_material: 'PLA',
          status: 'active', percent_remaining: 5, remaining_weight_g: 50, initial_weight_g: 1000, org_write_allowed: true }
        for (const status of ['active', 'all']) client.setQueryData(['spools', status, null], [spool])
        const view = mount(<I18nProvider><Spools /></I18nProvider>, client, '/spools')
        fireEvent.click(await screen.findByLabelText(t('common.select_all')))
        const summary = screen.getByText(t('stock.to_order'), { exact: false, selector: 'summary' })
        if (!summary.closest('details')?.open) fireEvent.click(summary)
        const list = view.container.innerHTML
        fireEvent.click(screen.getByTitle(t('spools.edit')))
        const form = screen.getByRole('dialog').outerHTML
        for (const width of [360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          for (const [html, labels] of [
            [list, ['spools.library', 'spools.opened', 'spools.add', 'stock.receive', 'spools.print', 'spools.mark_sealed']],
            [form, ['spoolForm.edit_title', 'spoolForm.threshold', 'spoolForm.direct', 'spoolForm.core_help', 'spoolTag.link_title']],
          ] as const) {
            await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="/spools">${html}</main></body></html>`)
            for (const key of labels) {
              const line = page.getByText(t(key), { exact: true }).first()
              const context = `${family} ${width} ${key}`
              expect(await line.isVisible(), context).toBe(true)
              expect(await line.evaluate(el => {
                const rect = el.getBoundingClientRect()
                return rect.left >= -1 && rect.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1
              }), context).toBe(true)
            }
            expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
          }
        }
        view.unmount()
        client.clear()
      }
    } finally {
      localStorage.removeItem('odin-locale')
      await page.close()
    }
  })

  it.each(['de', 'it'] as const)('fits %s upload and printer detail at 320, 360 and 1280 px', async locale => {
    const t = translator(locale)
    localStorage.setItem('odin-locale', locale)
    vi.spyOn(apiModule, 'fetchAPI').mockResolvedValue({ language: locale })
    vi.spyOn(libraryFolders, 'list').mockResolvedValue({ configured: false, folders: [] })
    vi.spyOn(apiModule.printers, 'powerBlockers').mockResolvedValue([])
    vi.spyOn(apiModule.printers, 'dispatchRecovery').mockResolvedValue({ state: 'no_retained_claim', release_available: false })
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false, staleTime: Infinity } } })
        client.setQueryData(['jobs', 'foundry', undefined, null, true], [])
        client.setQueryData(['alerts', 'foundry'], [])
        client.setQueryData(['print-jobs', 'foundry-running'], [])
        client.setQueryData(['printer-maintenance', 3], { state: 'ok' })
        client.setQueryData(['printer-availability', 3], {
          enabled: false, licensed: true, timezone: 'UTC', runs_past_end: false, weekly: emptyAttendedHours().weekly,
        })
        client.setQueryData(['printer', '3'], { id: 3, name: 'Orion', api_type: 'octoprint', gcode_state: 'IDLE',
          last_seen: new Date().toISOString(), filament_slots: [], tags: [], firmware_version: '1'.repeat(64), firmware_update: '2'.repeat(64), firmware_since: '2026-12-03T12:00:00Z', real_print_times: { factor: 1.25, samples: 12 } })
        client.setQueryData(['printer-telemetry', '3'], [{ nozzle_temp: 205, bed_temp: 65, speed: 100 }])
        client.setQueryData(['printer-jobs', '3'], [])
        client.setQueryData(['print-files'], [{ id: 1, filename: 'Orion.3mf', total_weight_grams: 90, job_id: 1 }])
        client.setQueryData(['library-folders', undefined, null], { folders: [{ id: 1, name: 'Files' }] })
        const view = mount(<I18nProvider>
          <Upload />
          <Routes><Route path="/:id" element={<PrinterDetail />} /></Routes>
        </I18nProvider>, client, '/3')
        expect(await screen.findByText(t('detail.back'))).toBeVisible()
        for (const width of [320, 360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main>${view.container.innerHTML}</main></body></html>`)
          for (const label of [t('upload.heading'), t('upload.target'), t('upload.or_click'), t('upload.recent'), t('folder.choose'),
            t('detail.back'), t('support.experimental'), t('support.allow'), t('rack.no_report'), t('detail.info'), t('detail.firmware_update', { version: '2'.repeat(64) })]) {
            const line = page.getByText(label, { exact: true }).first()
            expect(await line.isVisible(), label).toBe(true)
            expect(await line.evaluate(el => el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1), label).toBe(true)
          }
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
        }
        const longName = 'LongFileName'.repeat(16) + '.3mf'
        const send = vi.spyOn(XMLHttpRequest.prototype, 'send').mockImplementation(noop)
        fireEvent.change(view.container.querySelector('input[type=file]')!, { target: {
          files: [new File(['x'], longName), new File(['y'], 'second.gcode'), new File(['z'], 'notes.txt')],
        } })
        await screen.findByRole('progressbar', { name: new RegExp(longName) })
        send.mockRestore()
        for (const width of [320, 360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="/upload">${view.container.innerHTML}</main></body></html>`)
          const list = page.getByRole('list', { name: t('upload.heading') })
          expect(await list.getByRole('listitem').count()).toBe(3)
          expect(await list.getByTitle(longName).evaluate(el => getComputedStyle(el).textOverflow === 'ellipsis' && el.scrollWidth > el.clientWidth)).toBe(true)
          for (const label of [t('upload.stop'), t('common.remove'), t('upload.invalid')]) {
            const line = page.getByText(label, { exact: true }).first()
            expect(await line.isVisible(), label).toBe(true)
            expect(await line.evaluate(el => el.scrollWidth <= el.clientWidth + 1), label).toBe(true)
          }
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
        }
        view.unmount()
        client.clear()
      }
    } finally {
      localStorage.removeItem('odin-locale')
      await page.close()
    }
  })

  it.each(['de', 'it'] as const)('fits %s printer alerts, cards and job controls at 360 and 1280 px', async locale => {
    const t = translator(locale)
    localStorage.setItem('odin-locale', locale)
    vi.spyOn(apiModule, 'fetchAPI').mockResolvedValue({ language: locale })
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const width of [360, 1280]) {
        await page.setViewportSize({ width, height: 800 })
        vi.stubGlobal('matchMedia', (query: string) => ({ matches: width === 360 && query === '(max-width: 639px)' }))
        for (const family of ['classic', 'foundry']) {
          document.documentElement.dataset.themeFamily = family
          const printer = { id: 3, name: 'Orion', api_type: 'bambu', gcode_state: 'IDLE', filament_slots: [], tags: [],
            last_seen: new Date().toISOString(), ams_drying: [{ unit: 0, status: 'heat_out_of_control' }] } as any
          const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
          const job = { id: 1, status: 'scheduled', item_name: 'Bracket', priority: 1, printer_id: 3, printer, hold: false, quantity: 1, is_locked: false }
          client.setQueryData(['jobs', 'list', '', null, '', '', false], { pages: [{ items: [job], total: 1 }], pageParams: [0] })
          const view = mount(<I18nProvider>
            <div className="p-4">
              <NeedsYouBanner printers={[{ ...printer, gcode_state: 'PAUSE' }]} cameraIds={[3]} />
              {family === 'foundry' ? <PrinterCard printer={printer} /> :
                <ClassicPrinterCard printer={printer} allFilaments={[]} spools={[]} onDelete={noop}
                  onToggleActive={noop} onUpdateSlot={noop} onEdit={noop} onSyncAms={async () => {}} />}
            </div>
            <Jobs />
          </I18nProvider>, client)
          await screen.findByText('Bracket')
          expect(await screen.findByText(t('jobs.new'))).toBeVisible()
          await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main>${view.container.innerHTML}</main></body></html>`)
          for (const label of [t('drying.heat'), t('floor.check'), t('floor.camera'), t('jobs.filament'), t('jobs.new')]) {
            const line = page.getByText(label, { exact: false }).first()
            expect(await line.isVisible(), label).toBe(true)
            expect(await line.evaluate(el => el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1), label).toBe(true)
          }
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
          view.unmount()
          client.clear()
        }
      }
    } finally {
      localStorage.removeItem('odin-locale')
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it.each(['classic', 'foundry'])('fits real print times and the settings switch at 320 px in %s', async family => {
    document.documentElement.dataset.themeFamily = family
    const page = await browser.newPage({ viewport: { width: 320, height: 640 } })
    try {
      await page.route('**/*', route => route.abort())
      const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
      client.setQueryData(['config'], { scheduler_real_print_times: true })
      mount(<><PrintTimeComparison factor={1} samples={30} /><GeneralTab /></>, client)
      await screen.findByRole('switch', { name: 'Plan with real print times' })
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body class="p-4">${document.body.innerHTML}</body></html>`)
      const label = page.locator('label').filter({ hasText: 'Plan with real print times' })
      expect((await label.boundingBox())!.height).toBeGreaterThanOrEqual(44)
      for (const item of [label, page.locator('#scheduler-real-print-times-help'), page.getByText(/Prints here usually/)]) {
        const box = await item.boundingBox()
        expect(box!.x).toBeGreaterThanOrEqual(0)
        expect(box!.x + box!.width).toBeLessThanOrEqual(320)
        expect(await item.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      }
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('fits the automatic sending switch and confirmation at 320 and 390 px in %s', async family => {
    document.documentElement.dataset.themeFamily = family
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
      client.setQueryData(['config'], { auto_dispatch_enabled: false })
      client.setQueryData(['sidebar-printers', null], [{ is_active: true, wait_for_plate_clear: false }])
      mount(<GeneralTab />, client)
      fireEvent.click(await screen.findByRole('switch', { name: 'Send planned jobs automatically' }))
      fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
      await screen.findByRole('alertdialog')
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body class="p-4">${document.body.innerHTML}</body></html>`)
      for (const width of [320, 390]) {
        await page.setViewportSize({ width, height: 640 })
        const dialog = page.getByRole('alertdialog')
        for (const item of [page.locator('label').filter({ hasText: 'Send planned jobs automatically' }),
          page.locator('#auto-send-help'), dialog.locator('h2'), dialog.getByText(/active printer does/),
          dialog.getByRole('button', { name: 'Turn on' }), dialog.getByRole('button', { name: 'Cancel' }),
          dialog.locator('div').first()]) {
          const box = await item.boundingBox()
          expect(box!.x).toBeGreaterThanOrEqual(0)
          expect(box!.x + box!.width).toBeLessThanOrEqual(width)
          expect(await item.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
        }
      }
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('keeps the attended job order and settings link on screen in %s', async family => {
    document.documentElement.dataset.themeFamily = family
    const page = await browser.newPage({ viewport: { width: 375, height: 812 } })
    try {
      await page.route('**/*', route => route.abort())
      const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
      client.setQueryData(['config'], { scheduler_job_order: 'attended_finish', attended_hours: { enabled: false }, auto_dispatch_enabled: false })
      mount(<GeneralTab />, client)
      await screen.findByRole('link', { name: 'Set attended hours' })
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body class="p-4">${document.body.innerHTML}</body></html>`)
      const field = page.getByRole('combobox', { name: 'Job order' })
      await field.selectOption('attended_finish')
      for (const item of [field, page.getByRole('link', { name: 'Set attended hours' }),
        page.getByText('Plan new jobs automatically'), page.locator('#scheduler-auto-plan-help'),
        page.getByText('Start planned jobs on printers that are already idle'), page.locator('#idle-start-help'),
        page.getByText('Turn on automatic sending first.')]) {
        const box = await item.boundingBox()
        expect(box!.x).toBeGreaterThanOrEqual(0)
        expect(box!.x + box!.width).toBeLessThanOrEqual(375)
      }
      expect(await field.evaluate(el => el.parentElement!.scrollWidth <= el.parentElement!.clientWidth)).toBe(true)
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('keeps automatic planning and Run Scheduler on screen at 375 px in %s', async family => {
    document.documentElement.dataset.themeFamily = family
    const page = await browser.newPage({ viewport: { width: 375, height: 812 } })
    try {
      await page.route('**/*', route => route.abort())
      const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
      client.setQueryData(['config'], { scheduler_auto_plan: true, scheduler_auto_plan_last_check: '2026-12-16T13:00:00Z' })
      mount(<Jobs />, client)
      await screen.findByText('Planned automatically')
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body>${document.body.innerHTML}</body></html>`)
      for (const item of [page.getByText('Planned automatically'), page.getByText(/Last checked/),
        page.getByRole('button', { name: 'Run Scheduler' })]) {
        const box = await item.boundingBox()
        expect(box!.x).toBeGreaterThanOrEqual(0)
        expect(box!.x + box!.width).toBeLessThanOrEqual(375)
      }
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('keeps library folder names and Add visible at 375 px in %s', async family => {
    document.documentElement.dataset.themeFamily = family
    const page = await browser.newPage({ viewport: { width: 375, height: 812 } })
    try {
      await page.route('**/*', route => route.abort())
      vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
      const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
      const file = 'a'.repeat(190) + '.3mf'
      const listing = {
        entries: [{ name: file, path: file, folder: false, size: 12500000, mtime_ns: 1700000000000000000,
          library: { state: 'changed' as const, print_file_id: 1, model_id: 1 } }], total: 201, truncated: true,
      }
      vi.spyOn(libraryFolders, 'browse').mockResolvedValue(listing)
      client.setQueryData(['library-folder-entries', undefined, 7, '', 1], listing)
      mount(<FolderDialog sources={[{ id: 7, name: 'A'.repeat(80), online: true, org_id: null, relpath: '', excludes: [] }]}
        close={noop} onAdded={noop} />, client)
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body>${document.body.innerHTML}</body></html>`)
      const dialog = page.getByRole('dialog')
      expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375)
      for (const name of ['Add ' + file, 'Next']) {
        const button = dialog.getByRole('button', { name })
        await button.scrollIntoViewIfNeeded()
        const rect = await button.boundingBox()
        expect(rect!.x).toBeGreaterThanOrEqual(0)
        expect(rect!.x + rect!.width).toBeLessThanOrEqual(375)
      }
    } finally { await page.close(); vi.unstubAllGlobals() }
  })

  it.each([
    { group: null, locale: 'en' }, { group: 1, locale: 'en' },
    { group: null, locale: 'de' }, { group: null, locale: 'it' },
  ] as const)('fits the $locale timelapse page and archive and limits release to tablets for admin group $group', async ({ group, locale }) => {
    const t = translator(locale)
    const { build } = await import('vite')
    const bundle = await build({ configFile: false, publicDir: false, logLevel: 'silent', mode: 'production',
      oxc: { jsx: { development: false } }, define: { 'process.env.NODE_ENV': '"production"' },
      build: { write: false, lib: { entry: 'src/test/timelapseReleaseFixture.tsx', name: 'TimelapseFixture', formats: ['iife'] } } })
    const output = Array.isArray(bundle) ? bundle[0] : bundle
    if (!('output' in output)) throw new Error('Expected a browser bundle')
    const page = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true })
    const errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('console', msg => {
      // Chromium logs the deliberate continuation response for each DELETE.
      if (msg.location().url === 'http://timelapse.test/api/timelapses/8' && msg.text().includes('status of 503')) return
      if (msg.type() === 'error') errors.push(msg.text())
    })
    try {
      await page.route('**/*', route => {
        switch (new URL(route.request().url()).pathname) {
          case '/': return route.fulfill({ contentType: 'text/html', body:
            `<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style><div id="root"></div>` })
          case '/api/auth/me': return route.fulfill({ json: { id: 2, role: 'admin', group_id: group, username: 'Admin' } })
          case '/api/permissions': return route.fulfill({ json: { action_access: { 'printers.edit': ['admin'] } } })
          case '/api/config/timelapse-archive': return route.fulfill({ json: {
            enabled: true, days: 14, folder: 'ready', verified: 3, bytes: 6024, waiting: 0, kept: 1,
            remove_original: false, eligible: 2, eligible_bytes: 4000, archive_only: 1, removed: 1, freed_bytes: 2024,
            delete_pending: 0, failed: 0, reasons: [], last_run: null,
          } })
          case '/api/timelapses/8': return route.request().method() === 'DELETE'
            ? route.fulfill({ status: 503, json: { error: { code: 'timelapse_delete_continues' } } })
            : route.fulfill({ headers: { ETag: '"verified"' }, json: { id: 8, printer_id: 1, status: 'ready', frame_count: 100 } })
          case '/api/timelapses': return route.fulfill({ json: { total: 3, timelapses: [
            { id: 9, printer_id: 1, status: 'failed', frame_count: 3000, can_retry_video: true },
            { id: 7, printer_id: 1,
            status: 'failed', frame_count: 2, needs_attention: true, attention_reason: 'A frame is missing.' },
            { id: 8, printer_id: 1, status: 'ready', frame_count: 100, original: 'removed',
              archived_at: '2026-12-17T00:00:00Z', archive_version: 'archived' }] } })
          case '/api/printers': return route.fulfill({ json: [] })
          default: return route.abort()
        }
      })
      await page.goto('http://timelapse.test/')
      await page.evaluate(language => {
        localStorage.setItem('odin-locale', language)
        document.documentElement.lang = language
      }, locale)
      await page.addScriptTag({ content: output.output.find(chunk => chunk.type === 'chunk')!.code })
      await page.getByText(/A frame is missing/).waitFor()
      const purpose = page.getByText(t('tl.purpose'))
      await purpose.waitFor()
      expect(await purpose.isVisible()).toBe(true)
      const archive = page.getByRole('heading', { name: t('tl.archive') })
      if (group == null) await archive.waitFor()
      const release = page.getByRole('button', { name: t('tl.release', { id: 7 }) })
      expect(await release.count()).toBe(0)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      await page.setViewportSize({ width: 360, height: 800 })
      const retry = page.getByRole('button', { name: t('tl.retry_video'), exact: true })
      expect(await retry.isVisible()).toBe(true)
      expect(await retry.evaluate(button => button.closest('article')!.scrollWidth <= button.closest('article')!.clientWidth)).toBe(true)
      await page.locator('article').getByText(t('tl.only')).waitFor()
      expect(await page.getByRole('button', { name: t('tl.edit', { id: 8 }) }).isDisabled()).toBe(true)
      await page.getByRole('button', { name: t('tl.restore') }).waitFor()
      for (const family of ['classic', 'foundry']) {
        await page.evaluate(value => { document.documentElement.dataset.themeFamily = value }, family)
        await page.getByRole('button', { name: t('tl.delete', { id: 8 }) }).click()
        const dialog = page.getByRole('alertdialog')
        await dialog.getByRole('button', { name: t('tl.confirm_delete') }).click()
        await dialog.getByRole('status').waitFor({ timeout: 3000 })
        expect(await dialog.locator('div, p, button').evaluateAll(elements => elements.every(el =>
          el.scrollWidth <= el.clientWidth + 1 && el.getBoundingClientRect().right <= innerWidth + 1))).toBe(true)
        await dialog.getByRole('button', { name: t('tl.stop_delete') }).click()
        await dialog.getByRole('button', { name: t('tl.retry_delete') }).waitFor()
        await dialog.getByRole('button', { name: t('common.cancel') }).click()
      }
      await page.evaluate(() => { delete document.documentElement.dataset.themeFamily })
      if (group != null) {
        expect(await archive.count()).toBe(0)
      } else {
        expect(await archive.isVisible()).toBe(true)
        await page.getByRole('switch', { name: t('tl.remove') }).click()
        const save = page.getByRole('button', { name: t('tl.save') })
        expect(await save.isDisabled()).toBe(true)
        const confirmation = page.getByRole('checkbox', { name: locale === 'en' ? /2 recordings.*4,?000 bytes/ :
          locale === 'de' ? /2 Aufnahmen.*4\.000 Byte/ : /2 registrazioni.*4\.?000 byte/ })
        await confirmation.waitFor()
        for (const width of [360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          expect(await purpose.isVisible()).toBe(true)
          expect(await archive.isVisible()).toBe(true)
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
          expect(await page.locator('h1, h2, label, button, select, dt, dd').evaluateAll(elements => elements.every(el => {
            const rect = el.getBoundingClientRect()
            return rect.left >= 0 && rect.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1
          }))).toBe(true)
        }
        await page.setViewportSize({ width: 360, height: 800 })
        await confirmation.click()
        expect(await save.isEnabled()).toBe(true)
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360)
      await page.setViewportSize({ width: 768, height: 1024 })
      await release.waitFor()
      expect(errors).toEqual([])
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry', 'fjord'].flatMap(family => [
    { family, width: 390, height: 844 }, { family, width: 844, height: 390 },
  ]))('fits the $family visit list at $width by $height without start or setup controls', async ({ family, width, height }) => {
    const page = await browser.newPage({ viewport: { width, height }, hasTouch: true })
    try {
      await page.route('**/*', route => route.abort())
      const { screenSize, queries } = await page.evaluate(() => ({
        screenSize: { width: window.screen.width, height: window.screen.height },
        queries: ['(max-width: 639px)', '(pointer: coarse)'].filter(query => matchMedia(query).matches),
      }))
      vi.stubGlobal('screen', screenSize)
      vi.stubGlobal('matchMedia', (query: string) => ({ matches: queries.includes(query) }))
      document.documentElement.dataset.themeFamily = family
      const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
      const load = { slot: 1, material: 'ASA_CF', color: name }
      client.setQueryData(['next-suggestion', 7], { job_id: 3, fingerprint: 'f'.repeat(64), filament: 'change_needed' })
      client.setQueryData(['next-visit'], {
        visit: { start: '2026-12-14T12:00:00Z', end: '2026-12-14T14:00:00Z', active: true },
        bring: [{ ...load, slots: 1, printers: [name] }], unknown: [],
        printers: [{ printer: { id: 7, name }, state: 'ready_now', clear_plate: { needed: true },
          next_job: { id: 3, name: 'LongJobName'.repeat(8) }, load: [load], filament: 'change_needed' }],
      })
      const view = render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/visit']}><Visit /></MemoryRouter></QueryClientProvider>)
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body>${view.container.innerHTML}</body></html>`)
      expect(await page.getByRole('button').allTextContents()).toEqual(['Refresh', 'Plate cleared'])
      expect(await page.getByRole('link').count()).toBe(0)
      expect(await page.getByRole('checkbox').count()).toBe(4)
      expect(await page.getByText(/Start and manage prints on an iPad/).isVisible()).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it.each(['classic', 'foundry'])('fits single sign-on group rules on a $family phone', async family => {
    document.documentElement.dataset.themeFamily = family
    const view = mount(<OIDCGroupSettings organizationsReady organizations={[{ id: 9, name: 'Organization'.repeat(20) }]}
      onChange={noop} mapping={{ claim: 'groups', rules: [{ value: 'x'.repeat(512), group_id: 9, role: 'operator' }],
        only_listed: true, update_roles: false }} />)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><main class="p-4">${view.container.innerHTML}</main></html>`)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      const buttons = await page.getByRole('button').evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().height))
      expect(buttons).toHaveLength(4)
      expect(Math.min(...buttons)).toBeGreaterThanOrEqual(44)
    } finally { await page.close() }
  })

  it('keeps license choices and reorder controls usable at phone width', async () => {
    const view = mount(<SelectionForm reload={noop} roster={{
      policy: { revision: 1, printers: [1, 2], users: [3], allowance: { printers: 2, users: 1 } },
      printers: [1, 2, 3].map(id => ({ id, name: 'Printer'.repeat(12) + id, printing: false, finishing: id === 3 })),
      users: [{ id: 3, name: 'Administrator', recovery: true }],
    }} />)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style><main class="p-4">${view.container.innerHTML}</main>`)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      const targets = await page.locator('main label, main button').evaluateAll(nodes =>
        nodes.map(node => Math.min(node.getBoundingClientRect().width, node.getBoundingClientRect().height)))
      expect(targets).toHaveLength(9)
      expect(Math.min(...targets)).toBeGreaterThanOrEqual(44)
    } finally { await page.close() }
  })

  it('keeps the power cut warning and both choices on screen at phone width', async () => {
    const view = mount(<PowerCutDialog busy={{ busy_printers: ['North', 'A'.repeat(80)], hidden_count: 1 }} cancel={noop} confirm={noop} />)
    const page = await browser.newPage({ viewport: { width: 320, height: 640 } })
    try {
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style><body>${view.container.innerHTML}</body>`)
      const dialog = page.getByRole('alertdialog')
      expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      for (const name of ['Cancel', 'Turn off anyway']) {
        const bounds = (await dialog.getByRole('button', { name }).boundingBox())!
        expect(bounds.x).toBeGreaterThanOrEqual(0)
        expect(bounds.x + bounds.width).toBeLessThanOrEqual(320)
        expect(bounds.y + bounds.height).toBeLessThanOrEqual(640)
      }
    } finally { await page.close() }
  })

  it('keeps Spoolman read only on rotated phones and resolves both spool and Settings deliveries on desktop', async () => {
    const { build } = await import('vite')
    const bundle = await build({ configFile: false, publicDir: false, logLevel: 'silent', mode: 'production',
      oxc: { jsx: { development: false } }, define: { 'process.env.NODE_ENV': '"production"' },
      build: { write: false, lib: { entry: 'src/test/spoolmanDeliveryFixture.tsx', name: 'DeliveryFixture', formats: ['iife'] } } })
    const output = Array.isArray(bundle) ? bundle[0] : bundle
    if (!('output' in output)) throw new Error('Expected a browser bundle')
    const page = await browser.newPage({ viewport: { width: 375, height: 667 }, hasTouch: true })
    const actions: unknown[] = []
    let configured = true
    const errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()) })
    try {
      await page.route('**/*', route => {
        switch (new URL(route.request().url()).pathname) {
          case '/': return route.fulfill({ contentType: 'text/html', body:
            `<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style><div id="root"></div>` })
          case '/api/spoolman/deliveries': return route.fulfill({ json: { count: 2, spools: { 7: 1 }, can_review_unassigned: true } })
          case '/api/spoolman/deliveries/unassigned': return route.fulfill({ json: { can_act: true, server_configured: true, linked_id: null, current_used: null,
            rows: [{ id: 'lost', spoolman_spool_id: 96, state: actions.length === 3 ? 'set_aside' : 'failed', grams_used: 9,
              attempts: 0, reason: 'unlinked', same_server: true, created_at: new Date(Date.now() - 3600000).toISOString() }] } })
          case '/api/spoolman/deliveries/7': {
            const rows = [{ id: 'a', spoolman_spool_id: 42, state: 'outcome_unknown', same_server: configured,
              grams_used: 3, attempts: 1 + actions.length, upstream_used_before: 50 }]
            if (!configured) rows.push({ id: 'b', spoolman_spool_id: 42, state: 'pending', same_server: false,
              grams_used: 4, attempts: 0, upstream_used_before: null })
            return route.fulfill({ json: { can_act: true, server_configured: configured, current_used: configured ? 53 : null, linked_id: 42,
              rows } })
          }
          case '/api/spoolman/deliveries/unassigned/lost':
          case '/api/spoolman/deliveries/7/a':
            actions.push(route.request().postDataJSON())
            return route.fulfill({ json: { success: true } })
          default: return route.abort()
        }
      })
      await page.goto('http://deliveries.test/')
      await page.addScriptTag({ content: output.output.find(chunk => chunk.type === 'chunk')!.code })
      await page.getByText('2 failed or unconfirmed deliveries').waitFor()
      await page.getByText('Spoolman · 1 to review').waitFor()
      expect(await page.getByRole('button').count()).toBe(0)
      expect(await page.evaluate(() => document.body.scrollWidth <= innerWidth)).toBe(true)
      await page.setViewportSize({ width: 844, height: 390 })
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
      expect(await page.getByRole('button').count()).toBe(0)
      expect(await page.getByText('Spoolman · 1 to review').isVisible()).toBe(true)
      await page.setViewportSize({ width: 1100, height: 800 })
      await page.getByRole('button', { name: 'Spoolman · 1 to review' }).click()
      await page.getByText('Used before sending · 50 g').waitFor()
      await page.getByText('Used now · 53 g').waitFor()
      await page.getByRole('button', { name: 'Send again' }).click()
      await page.getByText(/2 attempts/).waitFor()
      await page.getByRole('button', { name: 'Mark as sent' }).click()
      await page.getByText('Marked as sent.').waitFor()
      await page.getByRole('button', { name: 'Spoolman · 1 to review' }).click()
      await page.getByRole('button', { name: 'Deliveries without a matching ODIN spool' }).click()
      await page.getByText('Failed · 9 g · Spoolman #96').waitFor()
      await page.getByText('The spool was unlinked.').waitFor()
      await page.getByText(/1 hour ago · 0 attempts/).waitFor()
      expect(await page.getByRole('button', { name: /Send again|Retry now/ }).count()).toBe(0)
      await page.getByRole('button', { name: 'Mark as sent' }).waitFor()
      await page.getByRole('button', { name: 'Set aside' }).click()
      await page.getByText('Set aside · 9 g · Spoolman #96').waitFor()
      await page.getByRole('button', { name: 'Deliveries without a matching ODIN spool' }).click()
      configured = false
      await page.getByRole('button', { name: 'Spoolman · 1 to review' }).click()
      await page.getByText('Set the Spoolman URL in Settings first.').waitFor()
      expect(await page.getByText(/different Spoolman server|Used now/).count()).toBe(0)
      expect(await page.getByRole('button', { name: /Send again|Retry now/ }).count()).toBe(0)
      const pending = page.getByRole('listitem').filter({ hasText: 'Pending · 4 g' })
      expect(await pending.isVisible()).toBe(true)
      expect(await pending.getByRole('button').count()).toBe(0)
      const unknown = page.getByRole('listitem').filter({ hasText: 'Result unknown' })
      expect(await unknown.getByRole('button', { name: 'Mark as sent' }).isVisible()).toBe(true)
      expect(await unknown.getByRole('button', { name: 'Set aside' }).isVisible()).toBe(true)
      expect(actions).toEqual([{ action: 'send_again', attempts: 1, state: 'outcome_unknown' },
        { action: 'mark_sent', attempts: 2, state: 'outcome_unknown' },
        { action: 'set_aside', attempts: 0, state: 'failed' }])
      expect(errors).toEqual([])
    } finally { await page.close() }
  })

  it.each(['dark', 'light'])('keeps Reserve readable in the %s Timeline on desktop and phone', async mode => {
    const page = await browser.newPage({ timezoneId: 'UTC', viewport: { width: 1280, height: 844 } })
    try {
      await openTimeline(page, 'classic', mode)
      const reserve = page.getByRole('button', { name: 'Reserve West' })
      const label = reserve.locator(':scope > span')
      const line = page.getByTestId('timeline-now-line')
      const marker = (await line.boundingBox())!
      const box = (await label.boundingBox())!
      const x = marker.x + marker.width / 2
      expect(x).toBeGreaterThan(box.x)
      expect(x).toBeLessThan(box.x + box.width)
      const column = (await page.locator('.sticky').filter({ hasText: /^West$/ }).boundingBox())!
      expect(box.x).toBeGreaterThanOrEqual(column.x + column.width)
      // Include the pointer-transparent marker in hit testing to check actual paint order.
      await line.evaluate(el => { el.style.pointerEvents = 'auto' })
      expect(await label.evaluate((el, marker) => {
        const rect = el.getBoundingClientRect()
        for (let y = rect.top + 0.5; y < rect.bottom; y++) {
          for (let x = marker.x + 0.5; x < marker.x + marker.width; x++) {
            if (!el.contains(document.elementFromPoint(x, y))) return false
          }
        }
        return true
      }, marker)).toBe(true)
      expect(await label.evaluate(el => getComputedStyle(el).backgroundColor)).toMatch(/^rgb\(/)
      for (const block of [page.locator('[data-timeline-job="1"]:visible'), page.getByRole('button', { name: /Workshop/ })]) {
        const rect = (await block.boundingBox())!
        expect(x).toBeGreaterThan(rect.x)
        expect(x).toBeLessThan(rect.x + rect.width)
        expect(await line.evaluate((el, { x, y }) => document.elementFromPoint(x, y) === el,
          { x, y: rect.y + rect.height / 2 })).toBe(true)
      }
      await page.setViewportSize({ width: 390, height: 844 })
      expect(await line.boundingBox()).toBeNull()
      const phoneLabel = (await reserve.boundingBox())!
      const printer = (await page.locator('strong:visible').filter({ hasText: /^West$/ }).boundingBox())!
      expect(phoneLabel.x).toBeGreaterThanOrEqual(printer.x + printer.width)
      expect(phoneLabel.x + phoneLabel.width).toBeLessThanOrEqual(390)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally { await page.close() }
  })

  it('allows dragging on the Foundry Timeline only at desktop width', async () => {
    const page = await browser.newPage({ timezoneId: 'UTC', viewport: { width: 1280, height: 844 } })
    try {
      await openTimeline(page, 'foundry')
      const bar = page.locator('.f-lane-block[data-timeline-job="2"]')
      const preview = page.locator('.f-lane-preview')
      const moves: string[] = []
      page.on('request', request => { if (request.url().endsWith('/move')) moves.push(request.url()) })
      for (const width of [1280, 390]) {
        await page.setViewportSize({ width, height: 844 })
        await bar.waitFor({ state: 'visible' })
        await vi.waitFor(async () => expect(await bar.getAttribute('aria-describedby') !== null).toBe(width === 1280))
        const box = (await bar.boundingBox())!
        await page.mouse.move(box.x + 10, box.y + 15)
        await page.mouse.down()
        await page.mouse.move(box.x + 65, box.y + 15)
        if (width === 1280) {
          await preview.waitFor({ state: 'visible' })
          await page.keyboard.press('Escape')
        } else {
          expect(await preview.count()).toBe(0)
        }
        await page.mouse.up()
        expect(await preview.count()).toBe(0)
      }
      expect(moves).toEqual([])
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('keeps the time header above scrolled printer cells and Reserve labels in %s', async family => {
    const page = await browser.newPage({ timezoneId: 'UTC', viewport: { width: 1280, height: 844 } })
    try {
      await openTimeline(page, family)
      if (family === 'foundry') await page.getByText('Open the job planner').click()
      const grid = page.locator('.timeline-grid[data-printer-id="1"]')
      await grid.waitFor({ state: 'visible' })
      const covered = await grid.evaluate(el => {
        const scroller = el.closest<HTMLElement>('.overflow-auto')!
        scroller.style.flex = 'none'
        scroller.style.height = '230px'
        scroller.scrollIntoView({ block: 'center' })
        const header = scroller.querySelector<HTMLElement>('.sticky.top-0')!
        const corner = header.firstElementChild!
        const label = el.querySelector<HTMLElement>('button[aria-label="Reserve West"] > span')!
        scroller.scrollTop += label.getBoundingClientRect().top - scroller.getBoundingClientRect().top - 6
        const y = label.getBoundingClientRect().top + 4
        const name = el.previousElementSibling!
        const stack = (x: number) => document.elementsFromPoint(x, y)
        const atLabel = stack(label.getBoundingClientRect().left + 5)
        const atName = stack(name.getBoundingClientRect().left + 5)
        return { scrolled: scroller.scrollTop > 0, label: atLabel.includes(label) && header.contains(atLabel[0]),
          printer: atName.includes(name) && corner.contains(atName[0]) }
      })
      expect(covered).toEqual({ scrolled: true, label: true, printer: true })
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('places Reserve in the first fitting gap and opens the adjacent booking in %s', async family => {
    const page = await browser.newPage({ timezoneId: 'UTC', viewport: { width: 1280, height: 844 } })
    try {
      await openTimeline(page, family)
      const reserve = page.getByRole('button', { name: 'Reserve East' })
      const label = reserve.locator('span')
      await label.waitFor({ state: 'visible' })
      const box = (await label.boundingBox())!
      expect(await label.evaluate(el => {
        const word = document.createRange()
        word.selectNodeContents(el)
        const text = word.getBoundingClientRect(), painted = el.getBoundingClientRect()
        return text.width > 0 && text.left >= painted.left && text.right <= painted.right
      })).toBe(true)
      for (const holder of ['Workshop', 'Class']) {
        const booking = (await page.getByRole('button', { name: new RegExp('^' + holder) }).boundingBox())!
        expect(box.x).toBeGreaterThanOrEqual(booking.x + booking.width - 0.02)
      }
      const booking = page.getByRole('button', { name: /^Class/ })
      const edge = (await booking.boundingBox())!
      expect(box.x).toBeCloseTo(edge.x + edge.width, 1)
      const fullLane = page.getByRole('button', { name: 'Reserve South' })
      expect(await fullLane.isVisible()).toBe(true)
      expect(await fullLane.locator('span').isVisible()).toBe(false)

      for (let step = 0; step < 60 && !await reserve.evaluate(el => el === document.activeElement); step++) {
        await page.keyboard.press('Tab')
      }
      expect(await reserve.evaluate(el => {
        if (!el.matches(':focus-visible')) return false
        const style = getComputedStyle(el)
        const extent = parseFloat(style.outlineWidth) + parseFloat(style.outlineOffset)
        const button = el.getBoundingClientRect(), lane = el.parentElement!.getBoundingClientRect()
        return style.outlineStyle === 'solid' && parseFloat(style.outlineWidth) > 0 &&
          button.top - extent >= lane.top && button.bottom + extent <= lane.bottom &&
          button.left - extent >= lane.left && button.right + extent <= lane.right
      })).toBe(true)
      // Use the physical right edge so a raised label stealing pointer events fails the test.
      await booking.scrollIntoViewIfNeeded()
      const rect = (await booking.boundingBox())!
      await page.mouse.click(rect.x + rect.width - 2, rect.y + rect.height / 2)
      const drawer = page.getByRole('dialog', { name: 'Reservation on East' })
      await drawer.waitFor()
      expect(await drawer.getByText('Class', { exact: true }).isVisible()).toBe(true)
    } finally { await page.close() }
  })

  it('shows hook history and hides hook setup at 390 px', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
    client.setQueryData(['automation-hooks', null], [{ id: 2, name: 'Farm events', events: ['print_failed'],
      is_enabled: true, target_url: 'https://' + 'long-destination'.repeat(12) + '.example', last_delivery_at: null }])
    mount(<AutomationHooks />, client)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${document.body.innerHTML}`)
      expect(await page.getByRole('button', { name: 'Recent deliveries' }).isVisible()).toBe(true)
      for (const label of ['Add hook', 'Disable', 'Delete', 'Send test']) {
        expect(await page.getByRole('button', { name: label, includeHidden: true }).isVisible()).toBe(false)
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally { await page.close() }
  })

  it('fits the piece record and its long print name at 390 px', async () => {
    const serial = 'LONG-PREFIX-20261204-000000000099'
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
    vi.spyOn(serialSequences, 'lookup').mockResolvedValue({ serial, job_id: 2, job_name: 'Bracket'.repeat(30),
      attempt: 0, piece_index: 4, piece_count: 8 })
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/serials/' + serial]}>
      <Routes><Route path="/serials/:serial" element={<SerialLookup />} /></Routes>
    </MemoryRouter></QueryClientProvider>)
    await screen.findByText('4 of 8')
    fireEvent.click(screen.getByRole('button', { name: 'Pack for an order' }))
    await screen.findByLabelText('Order tag or order number')
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${document.body.innerHTML}`)
      expect(await page.getByRole('heading', { name: serial }).isVisible()).toBe(true)
      expect(await page.getByLabel('Order tag or order number').isVisible()).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally { await page.close() }
  })

  it('fits the packing dialog, long serials and manual entry at 390 px', async () => {
    const item = { id: 2, product_name: 'Gear'.repeat(50), quantity: 2, pieces_needed: 6, packed_count: 1,
      packed_serials: ['G'.repeat(64)] } as OrderItem
    mount(<PackByScan order={{ id: 1, order_number: '42', items: [item] }} onClose={() => {}} />)
    await screen.findByLabelText('Piece serial')
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${document.body.innerHTML}`)
      expect(await page.getByText('Packed 1 of 6 pieces').isVisible()).toBe(true)
      for (const label of ['Undo', 'Pack piece']) {
        const box = await page.getByRole('button', { name: label }).boundingBox()
        expect(box).toBeTruthy()
        expect(box!.x + box!.width).toBeLessThanOrEqual(390)
      }
      expect(await page.getByRole('dialog').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally { await page.close() }
  })

  it('fits long traceability labels, values and certificate controls at 390 px', async () => {
    const field = { key: 'a', label: 'L'.repeat(80), kind: 'choice' as const, choices: ['A'.repeat(80), 'B'], required: true, retired: false }
    vi.spyOn(traceability, 'fields').mockResolvedValue({ org_id: 0, fields: [field] })
    vi.spyOn(traceability, 'get').mockResolvedValue({
      job_id: 1, attempt: 0, captured_at: '2026-12-01', inspection_required: false,
      inspection: { inspection_result: null, inspection_notes: null, inspected_by: null, inspected_at: null },
      delivery: { delivered_at: null, delivered_by: null }, file: { name: 'part', sha256: null },
      custom_field_definitions: [field], custom_fields_missing: [field.label],
    })
    mount(<TraceabilityPanel />)
    fireEvent.click(screen.getByText('Part traceability & certificates'))
    fireEvent.change(screen.getByLabelText('Traceability job ID'), { target: { value: '1' } })
    fireEvent.click(screen.getByText('Load record'))
    await screen.findByText('Save field values')
    fireEvent.click(screen.getByText('Custom fields and certificate layout'))
    fireEvent.click(screen.getByText('Load field settings'))
    await screen.findByText('Certificate sections')
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${document.body.innerHTML}`)
      expect(await page.getByText('Save field values').isVisible()).toBe(true)
      expect(await page.getByText('Certificate sections').isVisible()).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally { await page.close() }
  })

  it('shows serial numbers and hides sequence setup at 390 px', async () => {
    vi.spyOn(serialSequences, 'list').mockResolvedValue([{ id: 7, org_id: null, name: 'Widgets', scope_kind: 'all',
      scope_id: null, prefix: 'W-', date_part: '', reset: 'never', next_value: 1, pad: 2, active: true }])
    mount(<><SerialNumberSettings /><PieceSerials values={['W-01', 'W-02']} groups={[{ job_id: 1, attempt: 0, serials: ['W-01', 'W-02'] }]} /></>)
    fireEvent.click(screen.getByText('Serial numbers', { selector: 'summary' }))
    await screen.findByText('Widgets · All prints · Active')
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${document.body.innerHTML}`)
      expect(await page.getByText('W-01', { exact: true }).isVisible()).toBe(true)
      expect(await page.getByText('Widgets · All prints · Active').isVisible()).toBe(true)
      expect(await page.getByRole('button', { name: 'Print labels' }).isVisible()).toBe(true)
      expect(await page.getByText('Serial label designs').isVisible()).toBe(false)
      for (const label of ['Add sequence', 'Edit', 'Deactivate']) {
        expect(await page.getByText(label, { exact: true }).isVisible()).toBe(false)
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally { await page.close() }
  })

  it.each(['de', 'ja', 'it'] as const)('fits the %s file print record in job details and both start dialogs', async locale => {
    const page = await browser.newPage()
    const t = translator(locale)
    localStorage.setItem('odin-locale', locale)
    vi.spyOn(apiModule, 'fetchAPI').mockResolvedValue({ language: locale })
    const printer = { id: 9, name: 'P-9', is_active: true }
    const job = { id: 4, item_name: 'Clip', status: 'scheduled', printer_id: 9, printer, priority: 3 } as Job
    const record = { total: 8, completed: 5, failed: 2, stopped: 1, last_failed_reason: 'no_filament',
      on_this_printer: { completed: 1, failed: 1, stopped: 1 } }
    const { total, completed, failed, stopped } = record
    const line = t('filePrint.recent', { total, completed, failed, stopped })
    const detail = { ...job, file_print_record: record }
    vi.spyOn(apiModule.jobs, 'get').mockResolvedValue(detail)
    vi.spyOn(apiModule.jobs, 'manualPreview').mockResolvedValue(detail)
    vi.spyOn(apiModule.printers, 'list').mockResolvedValue([printer] as Awaited<ReturnType<typeof apiModule.printers.list>>)
    try {
      await page.route('**/*', route => route.abort())
      for (const family of ['classic', 'foundry']) {
        document.documentElement.dataset.themeFamily = family
        const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
        client.setQueryData(['printers'], [printer])
        client.setQueryData(['jobs', 'list', '', null, '', '', false], { pages: [{ items: [job], total: 1 }], pageParams: [0] })
        const queue = mount(<I18nProvider><Jobs /></I18nProvider>, client, '/jobs')
        fireEvent.click(screen.getAllByLabelText(t('jobs.send'))[0])
        await screen.findByText(line, { exact: false })
        const dispatch = screen.getByRole('alertdialog').outerHTML
        queue.unmount()
        const timeline = mount(<I18nProvider><TimelineJobDetail block={{ job_id: 4, printer_id: 9, printer_name: 'P-9' }} /></I18nProvider>, client)
        await screen.findByText(line, { exact: false })
        const details = timeline.container.innerHTML
        fireEvent.click(screen.getByText(t('jobRun.start_by_hand')))
        await within(screen.getByRole('dialog')).findByText(line, { exact: false })
        const manual = screen.getByRole('dialog').outerHTML
        timeline.unmount()
        client.clear()
        for (const width of [320, 360, 1280]) {
          await page.setViewportSize({ width, height: 800 })
          for (const html of [dispatch, details, manual]) {
            await page.setContent(`<!doctype html><html lang="${locale}" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main class="p-4">${html}</main></body></html>`)
            const paragraph = page.getByText(line)
            expect(await paragraph.isVisible()).toBe(true)
            expect(await paragraph.evaluate(el => {
              const rect = el.getBoundingClientRect()
              return rect.left >= -1 && rect.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1
            })).toBe(true)
            if (html === manual) expect((await page.getByRole('combobox').boundingBox())!.height).toBeGreaterThanOrEqual(44)
          }
        }
      }
    } finally {
      localStorage.removeItem('odin-locale')
      await page.close()
    }
  }, 30000)

  it.each([['pending', 'Start by hand'], ['printing', 'Mark complete']] as const)('shows the %s manual action at 375 px', async (status, label) => {
    const page = await browser.newPage({ viewport: { width: 375, height: 667 } })
    try {
      await page.route('**/*', route => route.abort())
      mount(<ManualRun job={{ id: 1, item_name: 'Clip', status } as Job} />)
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${document.body.innerHTML}`)
      const button = page.getByRole('button', { name: label })
      expect(await button.isVisible()).toBe(true)
      const box = (await button.boundingBox())!
      expect(box.x).toBeGreaterThanOrEqual(0)
      expect(box.x + box.width).toBeLessThanOrEqual(375)
    } finally {
      await page.close()
    }
  })

  it.each([[320, 568], [375, 667], [390, 844], [667, 375]])('fits the print outcome actions and Reject dialog at %dx%d', async (width, height) => {
    const page = await browser.newPage({ viewport: { width, height } })
    try {
      await page.route('**/*', route => route.abort())
      const phone = await page.evaluate(() => matchMedia('(max-width: 639px)').matches)
      vi.stubGlobal('matchMedia', (query: string) => ({ matches: phone && query === '(max-width: 639px)' }))
      mount(<PrintFailureControl printId={1} status="completed" outcomeAllowed endedAt={correction.at}
        outcomeAnswer={{ answer: 'good', by: 'Operator', at: correction.at }} />)
      const showCurrent = async () => {
        await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${document.body.innerHTML}`)
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
      }
      const checkAction = async (name: string) => {
        const button = page.getByRole('button', { name, exact: true })
        expect(await button.isVisible()).toBe(true)
        const box = (await button.boundingBox())!
        expect(box.height).toBeGreaterThanOrEqual(44)
        expect(box.x).toBeGreaterThanOrEqual(0)
        expect(box.x + box.width).toBeLessThanOrEqual(width)
      }
      await showCurrent()
      expect(await page.getByText(/Marked good by Operator/).isVisible()).toBe(true)
      await checkAction('Change')
      fireEvent.click(screen.getByRole('button', { name: 'Change' }))
      await showCurrent()
      for (const name of ['Good', 'Reject', 'Clear answer']) await checkAction(name)
      fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
      await showCurrent()
      const dialog = page.getByRole('dialog', { name: 'Reject print' })
      const panel = dialog.locator(':scope > div')
      const box = (await panel.boundingBox())!
      expect(box.x).toBeGreaterThanOrEqual(0)
      expect(box.y).toBeGreaterThanOrEqual(0)
      expect(box.x + box.width).toBeLessThanOrEqual(width)
      expect(box.y + box.height).toBeLessThanOrEqual(height)
      expect(await dialog.locator('form').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      for (const name of ['Reject print', 'Cancel']) {
        await dialog.getByRole('button', { name, exact: true }).scrollIntoViewIfNeeded()
        await checkAction(name)
      }
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it.each(['classic', 'fjord', 'foundry'])('%s: emergency controls leave the last row clear on phones', async family => {
    const { view, name, toggle } = await renderEmergencyLayout(family)
    const page = await browser.newPage({ viewport: { width: 375, height: 667 } })
    try {
      const themeCss = family === 'fjord'
        ? css + await readFile(join(src, 'fjord-tokens.css'), 'utf8') + await readFile(join(src, 'fjord.css'), 'utf8')
        : css
      const show = async (width: number, fontSize = 16) => {
        await page.setViewportSize({ width, height: 667 })
        await page.setContent(`<!doctype html><html data-theme-family="${family}" style="font-size:${fontSize}px">
          <head><style>${themeCss}</style></head><body><div id="root">${view.container.innerHTML}</div></body></html>`)
      }
      await page.route('**/*', route => route.abort())
      const button = page.getByRole('button', { name, exact: true })
      const main = page.getByRole('main')
      const padding = () => main.evaluate(el => parseFloat(getComputedStyle(el).paddingBottom))
      for (const [width, rem] of [[375, 16], [375, 14], [375, 20], [639, 16]]) {
        await show(width, rem)
        expect((await button.innerText()).trim()).toBe('2')
        expect(await button.locator('svg').isVisible()).toBe(true)
        const box = (await button.boundingBox())!
        const bar = (await page.getByRole('navigation').boundingBox())!
        expect(box.width).toBeGreaterThanOrEqual(44)
        expect(box.height).toBe(Math.max(44, 2.75 * rem))
        expect(box.x + box.width).toBe(width - 12)
        expect(box.y + box.height).toBeLessThan(bar.y)
        if (family === 'foundry') expect(box.y + box.height).toBe(667 - 80)
        expect(await padding()).toBe(box.height + 1.25 * rem + (family === 'foundry' ? 12 : 0))
        expect(await main.evaluate(el => { el.scrollTop = el.scrollHeight; return el.scrollTop })).toBeGreaterThan(0)
        const row = (await page.getByText('Last row').boundingBox())!
        expect(row.y + row.height).toBeLessThan(box.y)
      }

      await show(640)
      expect((await button.innerText()).trim()).toBe('2 Active')
      expect(await padding()).toBe(0)
      const wide = (await button.boundingBox())!
      expect(wide.x + wide.width).toBe(640 - (family === 'foundry' ? 16 : 24))

      fireEvent.click(toggle)
      for (const width of [320, 375]) {
        await show(width)
        const panel = (await page.getByRole('region', { name: 'Emergency printer controls' }).boundingBox())!
        expect(panel.x + panel.width).toBe(width - 12)
        expect(panel.width).toBe(Math.min(320, width - 24))
        if (family === 'foundry') expect(panel.y + panel.height).toBe(667 - 140)
      }

      vi.spyOn(permissions, 'getCurrentUser').mockReturnValue({ role: 'viewer', username: 'Viewer' })
      view.rerender(<App />)
      await show(375)
      expect(await page.locator('.emergency-controls-toggle').count()).toBe(0)
      expect(await padding()).toBe(0)
    } finally { vi.unstubAllGlobals(); await page.close() }
  })

  it.each(['classic', 'fjord', 'foundry'])('fits AMS tag controls and the pause reason on phones in %s', async family => {
    document.documentElement.dataset.themeFamily = family
    const printer = { id: 3, name: 'Printer', api_type: 'bambu', api_host: 'printer.test', has_api_key: true,
      gcode_state: 'PAUSE', last_seen: new Date().toISOString(), filament_slots: [{ slot_number: 17, filament_type: 'PLA' }], tags: [] }
    vi.spyOn(apiModule, 'fetchAPI').mockResolvedValue([printer])
    const view = mount(<PrintControlsProvider>
      <ClassicPrinterCard printer={printer as any} allFilaments={[]} spools={[]} onDelete={noop}
        onToggleActive={noop} onUpdateSlot={noop} onEdit={noop} onSyncAms={async () => {}} />
      <TraySettings printerId={3} printer={printer} />
    </PrintControlsProvider>)
    const page = await browser.newPage()
    try {
      for (const width of [320, 390]) {
        await page.setViewportSize({ width, height: 812 })
        await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><style>${css}</style></head><body>${view.container.innerHTML}</body></html>`)
        for (const name of ['Read all tags again', 'Read tag again']) {
          const button = page.getByRole('button', { name, exact: true })
          const box = (await button.boundingBox())!
          expect(box.height).toBeGreaterThanOrEqual(44)
          expect(box.width).toBeGreaterThanOrEqual(44)
          expect(box.x).toBeGreaterThanOrEqual(0)
          expect(box.x + box.width).toBeLessThanOrEqual(width)
          expect(await button.isDisabled()).toBe(true)
        }
        expect(await page.getByText('The printer is paused. Wait until the print has finished.').count()).toBe(2)
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
      }
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('%s planning skip notice wraps at 320px', async family => {
    document.documentElement.dataset.themeFamily = family
    const printer = { id: 3, name: 'Printer', api_type: 'bambu', gcode_state: 'OFFLINE', connection_issue: 'auth',
      planning_skipped_hours: 720, filament_slots: [], tags: [] } as any
    const controls = <ClassicPrinterCard printer={printer} allFilaments={[]} spools={[]} onDelete={noop}
      onToggleActive={noop} onUpdateSlot={noop} onEdit={noop} onSyncAms={async () => {}} />
    const view = mount(family === 'foundry' ? <ManagedPrinter printer={printer}>{controls}</ManagedPrinter> : controls)
    const page = await browser.newPage({ viewport: { width: 320, height: 640 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><style>${css}</style><body class="p-4">${view.container.innerHTML}</body></html>`)
      const line = page.getByText('Planning skips this printer: offline for more than 720 hours.')
      expect(await line.isVisible()).toBe(true)
      expect(await line.evaluate(el => {
        const range = document.createRange()
        range.selectNodeContents(el)
        return range.getClientRects().length > 1 && el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight
      })).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('%s AMS drying controls fit at 320px', async family => {
    document.documentElement.dataset.themeFamily = family
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
    client.setQueryData(['ams-current', 3], { units: [
      { unit: 0, drying_control: { hardware_id: 0, reason: null, filament: 'PETG', temp_c: 65, hours: 12, max_hours: 18 } },
      { unit: 1, drying_control: { stop: true } },
    ] })
    const view = mount(<AmsDryingControls printer={{ id: 3, api_type: 'bambu' } as any} />, client)
    const page = await browser.newPage({ viewport: { width: 320, height: 640 } })
    try {
      await page.route('**/*', route => route.abort())
      for (const open of [false, true]) {
        if (open) fireEvent.click(screen.getByText('Dry filament'))
        await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><meta name="viewport" content="width=device-width"><style>${css}</style></head><body class="p-4">${view.container.innerHTML}</body></html>`)
        const targets = await page.locator('button:visible, input:visible').all()
        expect(targets.length).toBe(open ? 5 : 2)
        for (const target of targets) {
          const box = (await target.boundingBox())!
          expect(Math.min(box.height, box.width)).toBeGreaterThanOrEqual(44)
          expect(box.x).toBeGreaterThanOrEqual(0)
          expect(box.x + box.width).toBeLessThanOrEqual(320)
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
      }
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('%s feeding notices wrap below the slots at 320px', async family => {
    document.documentElement.dataset.themeFamily = family
    const page = await browser.newPage({ viewport: { width: 320, height: 640 } })
    try {
      await page.route('**/*', route => route.abort())
      for (const [feeding_state, message] of [['unknown', 'Feeding slot not reported by this printer'], ['external_spool', 'Feeding from the external spool']]) {
        const printer = { id: 3, name: 'Printer', api_type: 'bambu', gcode_state: 'PAUSE', feeding_state,
          filament_slots: [{ id: 1, slot_number: 1, filament_type: 'PLA' }], tags: [] }
        const card = family === 'foundry' ? <PrinterCard printer={printer as any} />
          : <ClassicPrinterCard printer={printer as any} allFilaments={[]} spools={[]} onDelete={noop}
              onToggleActive={noop} onUpdateSlot={noop} onEdit={noop} onSyncAms={async () => {}} />
        const view = mount(<>{card}<FilamentSlotsPanel printer={printer as any} /></>)
        await page.setContent(`<!doctype html><html data-theme-family="${family}"><style>${css}</style><body class="p-4">${view.container.innerHTML}</body></html>`)
        const lines = page.getByText(message, { exact: true })
        expect(await lines.count()).toBe(2)
        for (const line of await lines.all()) {
          expect(await line.isVisible()).toBe(true)
          expect(await line.evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight &&
            el.getBoundingClientRect().top >= el.previousElementSibling!.getBoundingClientRect().bottom - 1)).toBe(true)
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
        view.unmount()
      }
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('%s AMS drying readings fit at 320px', async family => {
    document.documentElement.dataset.themeFamily = family
    const printer = { id: 3, name: 'Printer', api_type: 'bambu', gcode_state: 'IDLE', filament_slots: [], tags: [],
      ams_drying: [{ unit: 0, status: 'drying', minutes_left: 200, target_temp_c: 65, filament: 'X'.repeat(64) },
        { unit: 1, status: 'heat_out_of_control' }] }
    const card = family === 'foundry' ? <PrinterCard printer={printer as any} />
      : <ClassicPrinterCard printer={printer as any} allFilaments={[]} spools={[]} onDelete={noop}
          onToggleActive={noop} onUpdateSlot={noop} onEdit={noop} onSyncAms={async () => {}} />
    const view = mount(card)
    const page = await browser.newPage({ viewport: { width: 320, height: 640 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><meta name="viewport" content="width=device-width"><style>${css}</style></head><body class="p-4">${view.container.innerHTML}</body></html>`)
      for (const message of ['Drying, 3 h 20 min left', 'The AMS cannot stop heating. Go to the printer now.']) {
        const line = page.getByText(message)
        expect(await line.isVisible()).toBe(true)
        expect(await line.evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight)).toBe(true)
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    } finally { await page.close() }
  })

  it.each(['classic', 'fjord', 'foundry'])('%s: fault reason and print actions fit on phones', async family => {
    document.documentElement.dataset.themeFamily = family
    vi.spyOn(permissions, 'getCurrentUser').mockReturnValue({ role: 'operator', username: 'Operator' })
    const printer = { id: 3, name: 'Printer', api_type: 'bambu', gcode_state: 'PAUSE', last_seen: new Date().toISOString(),
      hms_errors: [{ code: '03003100_00010001', message: 'Check the nozzle fan. ' + 'A'.repeat(80) }],
      filament_slots: [], tags: [] }
    vi.spyOn(apiModule, 'fetchAPI').mockResolvedValue([printer])
    const card = family === 'foundry' ? <PrinterCard printer={printer as any} />
      : <ClassicPrinterCard printer={printer as any} allFilaments={[]} spools={[]} onDelete={noop}
          onToggleActive={noop} onUpdateSlot={noop} onEdit={noop} onSyncAms={async () => {}} />
    const view = mount(<PrintControlsProvider>{card}</PrintControlsProvider>)
    await screen.findByRole('button', { name: 'Resume' })
    const page = await browser.newPage()
    try {
      for (const [width, height] of [[320, 640], [375, 812], [390, 844], [667, 375]]) {
        await page.setViewportSize({ width, height })
        await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><meta name="viewport" content="width=device-width"><style>${css}</style></head><body>${view.container.innerHTML}</body></html>`)
        const block = page.getByRole('region', { name: 'Printer fault and actions' })
        const reason = await block.getByText(printer.hms_errors[0].message).boundingBox()
        expect(reason).not.toBeNull()
        for (const name of ['Resume', 'Stop']) {
          const button = await block.getByRole('button', { name, exact: true }).boundingBox()
          expect(button).not.toBeNull()
          expect(button!.y).toBeGreaterThanOrEqual(reason!.y + reason!.height - 1)
          expect(button!.x).toBeGreaterThanOrEqual(0)
          expect(button!.x + button!.width).toBeLessThanOrEqual(width)
          expect(button!.height).toBeGreaterThanOrEqual(44)
        }
        expect(await block.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
      }
    } finally { await page.close() }
  })

  it('shows filament demand and the first affected job at 390px without overflow', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
    const longName = 'VeryLongBracketName'.repeat(12)
    client.setQueryData(['spools', 'demand', 1, 'viewer'], { includes_orders: true,
      rows: [{ material: 'PLA', color: 'BLACK', color_name: longName, stock_g: 100, queued_g: 180,
        owed_g: 60, queued_jobs: 2, after_g: -140, short: true, shortfall_g: 140,
        days_left: 0, run_out_on: '2026-12-04', daily_use_g: 100, buy_rolls: 2, roll_g: 750,
        first_short_job: { job_id: 8, name: longName, scheduled_start: null } },
        { material: 'PETG', color: 'BLUE', stock_g: 1400, queued_g: 0, queued_jobs: 0, owed_g: 0,
          after_g: 1400, days_left: 14, run_out_on: '2026-12-18', daily_use_g: 100, buy_rolls: 0 }],
      notes: [], unknown: [] })
    const view = mount(<FilamentDemand orgId={1} audience="viewer" />, client)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${view.container.innerHTML}`)
      const panel = page.getByRole('region', { name: 'Filament demand' })
      expect(await panel.getByText(/Short by 140 g/).isVisible()).toBe(true)
      expect(await panel.getByText('Buy 2 x 750 g rolls to stay above the reorder level.').isVisible()).toBe(true)
      expect(await panel.getByText('Lasts about 14 days at the recent rate (runs out around Dec 18).').isVisible()).toBe(true)
      expect(await panel.getByText('Owed for orders', { exact: true }).last().isVisible()).toBe(true)
      expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    } finally { await page.close() }
  })

  it('shows order piece counts at 390px and keeps queueing on the larger screen', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
    client.setQueryData(['orders', 12, 'owed'], { can_queue: true, items: [{ order_item_id: 9,
      components: [{ model_id: 7, model: 'Bracket'.repeat(20), completed: 4, in_hand: 3, owed: 3, lost: 3, pieces_per_plate: 4 }] }] })
    vi.spyOn(apiModule.orders, 'measuredCosts').mockRejectedValue(new Error('Unavailable'))
    const order = { id: 12, status: 'in_progress', items: [{ id: 9, product_name: 'Tool kit', quantity: 10,
      fulfilled_quantity: 4 }] }
    const view = mount(<OrderDetailModal isOpen order={order} onClose={noop} onSchedule={noop} onShip={noop}
      onCancel={noop} onDownloadInvoice={noop} onConfirmProduction={async () => {}} STATUS_CLASSES={{}}
      canDo={action => action.startsWith('orders.')} />, client)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${view.container.innerHTML}`)
      const dialog = page.getByRole('dialog', { name: 'Order #12' })
      expect(await dialog.locator(':scope > div').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      const region = dialog.getByRole('region', { name: 'Order print progress' })
      const table = region.getByRole('table', { name: 'Print progress for Tool kit' })
      expect(await table.getByRole('columnheader', { name: 'Printing or queued' }).isVisible()).toBe(true)
      expect(await table.getByRole('cell').allTextContents()).toEqual(['4', '3', '3', '3'])
      expect(await region.getByRole('button').count()).toBe(0)
      expect(await region.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
      await page.setViewportSize({ width: 1024, height: 768 })
      expect(await region.getByRole('button', { name: 'Queue what is still owed' }).isVisible()).toBe(true)
    } finally { await page.close() }
  })

  it('keeps the power circuit editor in one column on a phone', async () => {
    const printer = 'Printer'.repeat(14)
    vi.spyOn(powerCircuits, 'list').mockResolvedValue([{ id: 2, name: 'Room'.repeat(20), limit_watts: 600,
      load_now_watts: 0, printers: [{ printer_id: 1, name: printer, print_watts: 400, printing_now: false }] }])
    vi.spyOn(apiModule.printers, 'list').mockResolvedValue([{ id: 1, name: printer } as Awaited<ReturnType<typeof apiModule.printers.list>>[number]])
    const view = mount(<PowerCircuits canEdit />, new QueryClient())
    fireEvent.click(await screen.findByRole('button', { name: /Edit circuit/ }))
    await screen.findByRole('checkbox')
    const page = await browser.newPage({ viewport: { width: 360, height: 800 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${view.container.innerHTML}`)
      const box = await page.getByRole('checkbox').boundingBox()
      const draw = await page.getByLabel(printer + ' while printing (W)').boundingBox()
      expect(draw!.y).toBeGreaterThan(box!.y + box!.height)
      expect(draw!.x + draw!.width).toBeLessThanOrEqual(360)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360)
    } finally { await page.close() }
  })

  it('stacks each electricity band and keeps the inputs on a 390px screen', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
    client.setQueryData(['energy-tariff'], { weekday: [{ start: '07:00', end: '23:00', price: 0.3 }],
      weekend: [], zone: 'America/New_York', g_co2e_per_kwh: null })
    const view = mount(<EnergyTariffSetting />, client)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${view.container.innerHTML}`)
      const [start, end, price] = await Promise.all(['start', 'end', 'price per kWh'].map(label =>
        page.getByLabel('Monday to Friday band 1 ' + label, { exact: true }).boundingBox()))
      expect(end!.y).toBeGreaterThanOrEqual(start!.y + start!.height)
      expect(price!.y).toBeGreaterThanOrEqual(end!.y + end!.height)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('fits the MQTT broker in %s at 320 and 360 px', async family => {
    document.documentElement.dataset.themeFamily = family
    localStorage.setItem('odin-locale', 'de')
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
    client.setQueryData(['mqtt-broker'], {
      host: 'broker.test', port: 1883, username: 'operator', password: '•'.repeat(8),
      topic_prefix: 'longprefix'.repeat(20), enabled: true, use_tls: true,
    })
    const view = mount(<I18nProvider localOnly><div className="p-4"><MqttBrokerSettings /></div></I18nProvider>, client)
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html lang="de" data-theme-family="${family}"><meta name="viewport" content="width=device-width"><style>${css}</style><body><main data-foundry-page="/settings">${view.container.innerHTML}</main></body></html>`)
      for (const width of [320, 360]) {
        await page.setViewportSize({ width, height: 800 })
        expect(await page.getByLabel(translator('de')('mqtt.test_password')).isVisible()).toBe(true)
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
        expect(await page.locator('section, button, li, input').evaluateAll(nodes => nodes.every(node => {
          const box = node.getBoundingClientRect()
          return box.left >= 0 && box.right <= innerWidth && (node.matches('input') || node.scrollWidth <= node.clientWidth + 1)
        }))).toBe(true)
      }
    } finally {
      localStorage.removeItem('odin-locale')
      await page.close()
    }
  })

  it('shows smart plug guidance without a clear button at 390px', async () => {
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
    vi.spyOn(apiModule.printers, 'powerBlockers').mockResolvedValue([{
      redacted: false, operation: 'a', command: 'OFF', automatic: true, seconds_remaining: 0,
      command_started_at: '2026-12-14T14:02:00Z', revision: 1,
      can_attest: true, blocks_dispatch: true,
    }])
    vi.spyOn(apiModule.printers, 'blockedPlugState').mockResolvedValue({ state: 'on' })
    vi.spyOn(apiModule.printers, 'dispatchRecovery').mockResolvedValue({ state: 'no_retained_claim', release_available: false })
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      mount(<PowerBlockerCard printerId={7} />, new QueryClient())
      await screen.findByText(/on a computer/)
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${document.body.innerHTML}`)
      expect(await page.getByText(/on a computer/).isVisible()).toBe(true)
      expect(await page.getByRole('button', { name: 'Clear this block' }).count()).toBe(0)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it('fits Find camera again at 375px', async () => {
    vi.spyOn(apiModule, 'getPlugConfig').mockResolvedValue({ configured: false, type: null })
    mount(<PrinterModal isOpen onClose={noop} onSubmit={noop}
      printer={{ id: 7, name: 'Klipper', slot_count: 1, api_type: 'moonraker', api_host: 'printer.test' }} />)
    const page = await browser.newPage({ viewport: { width: 375, height: 667 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${document.body.innerHTML}`)
      const button = page.getByRole('button', { name: 'Find camera again' })
      await button.scrollIntoViewIfNeeded()
      expect(await button.isVisible()).toBe(true)
      const box = (await button.boundingBox())!
      expect(box.x).toBeGreaterThanOrEqual(0)
      expect(box.x + box.width).toBeLessThanOrEqual(375)
      expect(box.height).toBeGreaterThanOrEqual(44)
    } finally { await page.close() }
  })

  it.each([false, true])('fits camera recovery or the clearing warning at 390px (camera enabled: %s)', async enabled => {
    vi.spyOn(apiModule, 'getPlugConfig').mockResolvedValue({ configured: false, type: null })
    mount(<PrinterModal isOpen onClose={noop} onSubmit={noop}
      printer={{ id: 7, name: 'Klipper', slot_count: 1, camera_enabled: enabled, org_write_allowed: true,
        camera_url: 'http://printer.test/live' }} />)
    fireEvent.change(screen.getByPlaceholderText('e.g. rtsp://192.168.1.50/live'), { target: { value: '' } })
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${document.body.innerHTML}`)
      const button = page.getByRole('button', { name: 'Turn camera on' })
      const elements = enabled ? [page.getByText('Saving with this field empty turns the camera off for this printer.')]
        : [button, page.getByText('Camera is off for this printer.')]
      for (const element of elements) {
        await element.scrollIntoViewIfNeeded()
        const box = (await element.boundingBox())!
        expect(box.x).toBeGreaterThanOrEqual(0)
        expect(box.x + box.width).toBeLessThanOrEqual(390)
      }
      if (!enabled) expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('%s: job timing and printer bed-clear fields fit at 390px', async family => {
    const client = new QueryClient()
    client.setQueryData(['config'], { farm_timezone_effective: { zone: 'America/New_York' } })
    vi.spyOn(apiModule.jobs, 'cheapestStart').mockResolvedValue({
      reason: null, start: '2026-12-04T04:00:00Z', latest_start: null, hours: 6,
      price_now: .27, price_at_start: .12, saving: .18, watts: 200, watts_source: 'pricing',
    })
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      for (const dialog of [
        <CreateJobModal isOpen onClose={noop} onSubmit={noop} />,
        <EditJobModal isOpen job={{ id: 3, status: 'scheduled', item_name: 'Part', not_before: '2026-12-03T17:00:00' }} onClose={noop} onSubmit={noop} />,
        <PrinterModal isOpen defaultBedClear={5} onClose={noop} onSubmit={noop} />,
      ]) {
        const view = mount(dialog, client)
        const mode = screen.queryByLabelText('Start preference')
        if (mode) fireEvent.change(mode, { target: { value: 'finish' } })
        const edit = dialog.type === EditJobModal
        if (edit) {
          fireEvent.click(screen.getByText('Find the cheapest start'))
          await screen.findByText('Use this time')
        }
        await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><meta name="viewport" content="width=device-width"><style>${css}</style></head><body>${document.body.innerHTML}</body></html>`)
        const controls = mode ? [page.getByLabel('Start preference'), page.getByLabel(/^Finish by/), page.locator('label').filter({ hasText: 'Hold the start so it finishes then' })] : [page.getByLabel('Bed-clear time (minutes)')]
        if (edit) controls.push(page.getByText('Find the cheapest start'), page.getByText('Use this time'))
        for (const control of controls) {
          const box = await control.boundingBox()
          expect(box!.height).toBeGreaterThanOrEqual(44)
          expect(box!.x).toBeGreaterThanOrEqual(0)
          expect(box!.x + box!.width).toBeLessThanOrEqual(390)
        }
        expect(await page.locator('form').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
        view.unmount()
      }
    } finally { await page.close() }
  })

  it('fits the label designer, preview and exact inputs at phone width with drag handles hidden', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
    client.setQueryData(['label-designs', 'phone', 1], { designs: [], fields: [], shared_fields: [], org_id: 1, can_share: false })
    vi.spyOn(labelDesigns, 'preview').mockResolvedValue(new Blob())
    const pixel = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII='
    vi.stubGlobal('URL', class extends URL { static createObjectURL() { return pixel }; static revokeObjectURL() {} })
    const view = mount(<LabelDesigner audience="phone" orgId={1} spools={[{ id: 5, qr_code: 'SPL-5' }]} />, client)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true })
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Add text' }))
      await screen.findByAltText('Printed label preview')
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${view.container.innerHTML}`)
      for (const label of ['Design', 'Element', 'Left (mm)', 'Height (mm)']) {
        expect(await page.getByLabel(label, { exact: true }).isVisible()).toBe(true)
      }
      expect(await page.getByAltText('Printed label preview').isVisible()).toBe(true)
      expect(await page.getByRole('button', { name: 'Move element 1', includeHidden: true }).isVisible()).toBe(false)
      expect(await page.getByRole('button', { name: 'Resize element 1', includeHidden: true }).isVisible()).toBe(false)
      await page.getByLabel('Left (mm)').fill('2.5')
      expect(await page.getByLabel('Left (mm)').inputValue()).toBe('2.5')
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally { view.unmount(); vi.unstubAllGlobals(); await page.close() }
  })

  it.each(['classic', 'foundry'])('%s: spool history wraps long names at 390px', async family => {
    document.documentElement.dataset.themeFamily = family
    const longName = 'Bracket'.repeat(22)
    vi.spyOn(apiModule.spools, 'history').mockResolvedValue({ ...historyWire,
      rows: historyWire.rows.map(row => row.job_id ? { ...row, job_name: longName, actor: longName } : row) })
    const view = mount(<SpoolCard spool={{ id: 7, status: 'active', filament_name: 'Blue' } as any}
      onLoad={noop} onUnload={noop} onUse={noop} onArchive={noop} onEdit={noop} onDry={noop} />, new QueryClient())
    fireEvent.click(screen.getByRole('button', { name: 'History' }))
    await screen.findByText(longName)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><style>${css}</style><main class="p-4" data-foundry-page="/spools">${view.container.innerHTML}</main></html>`)
      expect(await page.getByRole('listitem').count()).toBe(historyWire.rows.length)
      expect(await page.getByRole('link', { name: longName }).isVisible()).toBe(true)
      expect(await page.getByText('By ' + longName).isVisible()).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      expect(await page.getByRole('list').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    } finally { await page.close() }
  })

  it('keeps the spool filters, location columns and move menu within a 390px phone screen', async () => {
    const location = 'Long storage location '.repeat(4).trim()
    const spool = { id: 1, qr_code: 'SPL-1', status: 'active', storage_location: location, filament_name: name }
    const view = mount(<>
      <SpoolFilters spools={[spool as any]} params={new URLSearchParams({ storage_location: location })} set={noop} />
      <SpoolGrid spools={[spool as any]} sortBy="printer" groupByPrinter={false}
        searchQuery="" board locations={['Shelf', location]} onMove={noop} selectedSpools={new Set()}
        onToggleSelect={noop} onLoad={noop} onUnload={noop} onUse={noop} onArchive={noop} onEdit={noop} onDry={noop} />
    </>)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style><main class="p-4">${view.container.innerHTML}</main>`)
      // A select inside its label takes the chosen option into its accessible name, so find it by the label's own text.
      const filter = (name: string) => page.locator('label', { hasText: new RegExp('^' + name) }).locator('select')
      await filter('Location').selectOption({ label: location })
      for (const name of ['Material', 'Brand', 'Location']) {
        const box = await filter(name).boundingBox()
        expect(box).toBeTruthy()
        expect(box!.x).toBeGreaterThanOrEqual(0)
        expect(box!.x + box!.width).toBeLessThanOrEqual(390)
      }
      const move = page.getByRole('combobox', { name: 'Move SPL-1 to' })
      await move.focus()
      await move.selectOption('Shelf')
      expect(await move.inputValue()).toBe('Shelf')
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally { await page.close() }
  })

  it('fits a 64-character custom field name, 30 Spoolman rows, confirmation and results at 390px', async () => {
    const longKey = 'A'.repeat(64)
    const rows = Array.from({ length: 30 }, (_, i) => ({
      spoolman_spool_id: i + 1, brand: 'Fixture', name: name.repeat(4), material: 'PLA',
      color_hex: null, initial_weight_g: 1000, remaining_weight_g: 750, spool_weight_g: 200,
      archived: false, storage_location: null, lot_number: null, price: null, notes: null,
      filament_action: 'existing' as const, existing_filament_id: 1, filament_label: name.repeat(3),
      filament_create_key: null, ignored_values: 0, custom_fields: {},
    }))
    vi.spyOn(spoolman, 'previewImport').mockResolvedValue({
      snapshot: 'phone', include_archived: false, new: rows, linked: [], skipped: [], filaments_to_create: [],
      totals: { new: 30, linked: 0, linked_elsewhere: 0, skipped: 0, filaments_to_create: 0, ignored_values: 0, custom_values: 0 },
      custom_fields: {
        spool: [{ spoolman_key: longKey, status: 'unmapped', odin_key: null, label: null, rows: 30, usable: 0, not_usable: 0 }],
        filament: [], truncated: false,
      },
      ignored_values: 0,
    })
    vi.spyOn(spoolman, 'confirmImport').mockResolvedValue({
      created_spools: 30, created_filaments: 0, skipped: 0, linked: 0, linked_elsewhere: 0,
      ignored_values: 0, spool_ids: rows.map(r => r.spoolman_spool_id), filament_ids: [], custom_values: 0,
    })
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
      mount(<SpoolmanImportModal onClose={noop} onImported={noop} />)
      for (const action of ['Continue (30)', 'Import spools', 'Done']) {
        const button = await screen.findByRole('button', { name: action })
        await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style><body>${document.body.innerHTML}</body>`)
        const dialog = page.getByRole('dialog')
        if (action === 'Continue (30)') {
          const field = dialog.getByRole('listitem').filter({ hasText: longKey })
          expect(await field.isVisible()).toBe(true)
          expect(await field.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
          expect(await dialog.getByRole('checkbox', { name: /^Select Spoolman spool / }).count()).toBe(30)
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
        const footerAction = dialog.getByRole('button', { name: action })
        await footerAction.scrollIntoViewIfNeeded()
        const rect = await footerAction.boundingBox()
        expect(rect).not.toBeNull()
        expect(rect!.x).toBeGreaterThanOrEqual(0)
        expect(rect!.x + rect!.width).toBeLessThanOrEqual(390)
        expect(rect!.y).toBeGreaterThanOrEqual(0)
        expect(rect!.y + rect!.height).toBeLessThanOrEqual(844)
        expect(await dialog.locator('[tabindex="-1"] > div').last().evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
        if (action !== 'Done') fireEvent.click(button)
      }
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it.each(['classic', 'foundry'])('%s: open catalogue search results and settings fit at 390px', async family => {
    document.documentElement.dataset.themeFamily = family
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false, staleTime: Infinity } } })
    client.setQueryData(['open-catalogue'], { loaded: true, entry_count: 4321, source: 'upload',
      loaded_at: '2026-12-02T12:00:00Z', download_allowed: true })
    vi.spyOn(openCatalogue, 'search').mockResolvedValue({ loaded: true, entries: [{ id: 'long',
      manufacturer: 'M'.repeat(100), name: 'N'.repeat(200), material: 'PLA', net_weight_g: 750, diameter_mm: 1.75 }] })
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      const view = mount(<EditFilamentModal filament={null} onSave={noop} onClose={noop} />, client)
      fireEvent.change(screen.getByLabelText('Search the open filament catalogue'), { target: { value: 'PLA' } })
      await screen.findByRole('button', { name: /^MMMM/ })
      const check = async (button: RegExp) => {
        await page.setContent(`<!doctype html><html data-theme-family="${family}"><style>${css}</style><body>${document.body.innerHTML}</body></html>`)
        const control = page.getByRole('button', { name: button })
        expect(await control.isVisible()).toBe(true)
        expect(await control.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
        const rect = await control.boundingBox()
        expect(rect!.x).toBeGreaterThanOrEqual(0)
        expect(rect!.x + rect!.width).toBeLessThanOrEqual(390)
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      }
      await check(/^MMMM/)
      view.unmount()
      mount(<FilamentCatalogueSettings />, client)
      await check(/Download from SpoolmanDB/)
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it.each(['classic', 'foundry'])('%s: material details and both spool usage modes fit at 390px', async family => {
    document.documentElement.dataset.themeFamily = family
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    const checkWidth = async (label: string) => {
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><style>${css}</style></head><body>${document.body.innerHTML}</body></html>`)
      expect(await page.getByRole('dialog').getByLabel(label).isVisible()).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      const form = page.getByRole('dialog').locator('form')
      expect(await form.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    }
    try {
      await page.route('**/*', route => route.abort())
      // Modal selects its phone sheet via matchMedia before the DOM is copied into Chromium.
      vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
      const view = mount(<EditFilamentModal filament={{ brand: 'Fixture', name: 'Multi', material: 'PLA',
        multi_color_hexes: Array(8).fill('ABCDEF'), multi_color_direction: 'coaxial' }} onClose={noop} onSave={noop} />)
      fireEvent.click(screen.getByRole('button', { name: /Material details/i }))
      await checkWidth('Colour 8 hex')
      view.unmount()

      mount(<UseSpoolModal spool={{ id: 1, remaining_weight_g: 500, remaining_length_mm: 167642, can_use_by_length: true }}
        onClose={noop} onUse={noop} />)
      await checkWidth('Weight Used (g)')
      fireEvent.click(screen.getByLabelText('By length (m)'))
      await checkWidth('Length Used (m)')
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it.each(['classic', 'foundry'])('%s: 390px catalogue and failure form targets', async family => {
    document.documentElement.dataset.themeFamily = family
    const view = mount(<div className="p-4 space-y-4">
      <section data-check-targets><CataloguePicker filaments={[]} value="" onChange={noop} /></section>
      <section data-check-targets><FilamentCatalogueSettings /></section>
      <section data-check-targets><PrintFailureControl inline canCorrect printId={1} status="cancelled" endedAt={correction.at} /></section>
      <section data-check-targets><PrintFailureControl inline canCorrect printId={2} status="failed" correction={correction} /></section>
    </div>)
    fireEvent.click(screen.getByRole('button', { name: 'Mark as failed' }))
    fireEvent.click(screen.getByRole('button', { name: 'Back to cancelled' }))
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><style>${css}</style></head><body>${document.body.innerHTML}</body></html>`)
      // The existing tap-target audit measures real control/label bounds, including
      // file choosers; use it rather than treating class names as measured pixels.
      expect((await page.evaluate(inspectFoundryLayout)).smallTargets).toEqual([])
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      const note = page.getByLabel('Note (optional)')
      await note.focus()
      const spacing = await note.evaluate(el => {
        const label = document.querySelector(`label[for="${el.id}"]`)!
        return { gap: el.getBoundingClientRect().top - label.getBoundingClientRect().bottom,
          padding: parseFloat(getComputedStyle(el).paddingLeft) }
      })
      expect(spacing.gap).toBeGreaterThanOrEqual(4)
      expect(spacing.padding).toBeGreaterThan(0)
      expect((await note.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('%s: wrapping at 390px and clamped notes at 1440px', async family => {
    document.documentElement.dataset.themeFamily = family
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(32)
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(320)
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
    client.setQueryData(['filaments'], [{ id: 1, name, brand: 'Synthetic', material: 'ASA-CF', color_hex: '123456' }])
    client.setQueryData(['printers-list'], [])
    client.setQueryData(['print-log', 1, '', '', ''], { total: 1, items: [{ id: 1, print_job_id: 1, status: 'failed', print_name: 'Test print', failure_correction: correction }] })
    const view = mount(<div className="p-4">
      <SpoolCard spool={{ id: 1, status: 'active', filament_brand: 'Synthetic', filament_name: name, color_name: 'Deep blue', filament_material: 'ASA-CF' } as any}
        onLoad={noop} onUnload={noop} onUse={noop} onArchive={noop} onEdit={noop} onDry={noop} />
      <FilamentLibraryView />
      {family === 'foundry' && <div style={{ width: 64 }}><SlotTile variant="compact" slot={{ slot_number: 1, filament_type: 'ASA-CF', catalogue_name: name }} /></div>}
      <PrintLog />
    </div>, client)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    const snapshot = () => page.setContent(`<!doctype html><html data-theme-family="${family}"><head><style>${css}</style></head><body>${document.body.innerHTML}</body></html>`)
    try {
      await page.route('**/*', route => route.abort())
      await snapshot()
      const title = page.locator('h3').filter({ hasText: 'Synthetic ASA-CF' })
      const nameElement = title.locator('span').first()
      expect(await nameElement.evaluate(el => getComputedStyle(el).webkitLineClamp)).toBe('2')
      expect(await page.getByText('Deep blue', { exact: true }).isVisible()).toBe(true)
      const libraryName = page.locator('span.text-sm.break-words').filter({ hasText: name }).first()
      expect(await libraryName.evaluate(el => getComputedStyle(el).whiteSpace)).not.toBe('nowrap')
      if (family === 'foundry') {
        const label = page.locator('.f-slot-label')
        expect(await label.textContent()).toBe('ASA-CF')
        expect((await page.locator('.f-slot').boundingBox())!.height).toBe(92)
      }
      await page.setViewportSize({ width: 1440, height: 900 })
      expect(await nameElement.evaluate(el => getComputedStyle(el).webkitLineClamp)).toBe('3')
      const note = page.locator('td p.whitespace-pre-wrap')
      const collapsedHeight = await note.evaluate(el => el.getBoundingClientRect().height)
      expect(await note.evaluate(el => getComputedStyle(el).webkitLineClamp)).toBe('2')
      expect(await note.evaluate(el => el.getBoundingClientRect().height <= 2 * parseFloat(getComputedStyle(el).lineHeight) + 1)).toBe(true)
      const expand = page.getByRole('button', { name: 'Show full note' })
      expect((await expand.boundingBox())!.height).toBeGreaterThanOrEqual(44)
      expect(await expand.evaluate(el => el.parentElement!.getBoundingClientRect().height)).toBe(20)
      fireEvent.click(screen.getByRole('button', { name: 'Show full note' }))
      await snapshot()
      expect(await note.textContent()).toBe(correction.note)
      expect(await note.evaluate(el => el.getBoundingClientRect().height)).toBe(collapsedHeight)
      const dialog = page.getByRole('dialog', { name: 'Full note' })
      expect(await dialog.locator('p').textContent()).toBe(correction.note)
      expect((await dialog.locator('p').boundingBox())!.width).toBeGreaterThan(400)
      expect(await dialog.evaluate(el => el.closest('td') === null)).toBe(true)
    } finally { await page.close() }
  })
  it.each(['classic', 'foundry'])('%s fits the nozzle labels and mapping warning at 390 px', async family => {
    document.documentElement.dataset.themeFamily = family
    const slot = { slot_number: 5, material_type: 'PLA', filament_type: 'PLA', catalogue_name: name, nozzle: 'right' }
    mount(<div className="p-4">
      <FilamentSlotsPanel printer={{ api_type: 'bambu', filament_slots: [slot] } as any} />
      <AmsMappingEditor enabled valid onChange={noop} onEnabledChange={noop} mapping={[{ source_slot: 2, target_slot: 5 }]}
        preview={{ required: [{ slot: 2, material: 'PLA', color: '#FFFFFF', extruder: 1 }],
          available: [{ slot: 5, material: 'PLA', color: '', color_hex: '', spool_id: null, catalogue_name: name, nozzle: 'right' }],
          suggested_mapping: [] }} />
    </div>)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><meta name="viewport" content="width=device-width"><style>${css}</style></head><body>${document.body.innerHTML}</body></html>`)
      const warning = page.getByText('AMS slot 5 feeds the right nozzle, but filament 2 in this file prints on the left nozzle.')
      expect(await warning.isVisible()).toBe(true)
      expect(await page.getByText('Right nozzle', { exact: true }).first().isVisible()).toBe(true)
      const picker = page.getByLabel('Filament 2 AMS slot')
      expect(await picker.textContent()).toContain('Right nozzle')
      for (const el of [warning, picker]) {
        const box = await el.boundingBox()
        expect(box!.x).toBeGreaterThanOrEqual(0)
        expect(box!.x + box!.width).toBeLessThanOrEqual(390)
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally { await page.close() }
  })

  it.each([4, 16])('%i compact slots keep fixed tile and equal card heights at phone and desktop widths', async count => {
    document.documentElement.dataset.themeFamily = 'foundry'
    const slots = Array.from({ length: count }, (_, i) => ({ slot_number: i + 1, filament_type: 'ASA-CF', catalogue_name: `${name} ${i}` }))
    mount(<div className="f-card-grid">{['One', 'Two'].map((label, i) => <PrinterCard key={label} printer={{ id: i + 1, name: label, api_type: 'bambu', filament_slots: slots.map(slot => ({ ...slot, catalogue_name: i ? 'Short' : slot.catalogue_name })) } as any} />)}</div>)
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const width of [390, 1440]) {
        await page.setViewportSize({ width, height: 900 })
        const snapshot = () => page.setContent(`<!doctype html><html data-theme-family="foundry"><head><style>${css}</style></head><body>${document.body.innerHTML}</body></html>`)
        await snapshot()
        const heights = await page.locator('.f-slot').evaluateAll(tiles => tiles.map(tile => tile.getBoundingClientRect().height))
        expect(heights).toEqual(Array(count * 2).fill(92))
        const cards = await page.locator('.f-card').evaluateAll(cards => cards.map(card => card.getBoundingClientRect().height))
        expect(cards[0]).toBe(cards[1])
        fireEvent.click(screen.getAllByRole('button', { name: 'Filaments' })[0])
        await snapshot()
        expect(await page.locator('.f-card').evaluateAll(cards => cards.map(card => card.getBoundingClientRect().height))).toEqual(cards)
        const labels = page.getByRole('dialog').locator('.f-slot-label')
        expect(await labels.evaluateAll(labels => labels.every(label => label.scrollHeight <= label.clientHeight + 1))).toBe(true)
        fireEvent.click(screen.getByRole('button', { name: 'Close' }))
      }
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('%s: spool columns follow available width in both grids and wrap whole words', async family => {
    document.documentElement.dataset.themeFamily = family
    const spools = Array.from({ length: 6 }, (_, id) => ({ id, status: 'active', filament_brand: 'Bambu Lab', filament_name: 'Support for PLA', filament_material: 'PLA', color_name: 'White', remaining_weight_g: 1000, percent_remaining: 100 })) as any
    const page = await browser.newPage()
    try {
      await page.route('**/*', route => route.abort())
      for (const grouped of [false, true]) {
        const view = mount(<div data-foundry-page="/spools"><SpoolGrid spools={spools} sortBy="printer" groupByPrinter={grouped} searchQuery="" selectedSpools={new Set()} onToggleSelect={noop} onLoad={noop} onUnload={noop} onUse={noop} onArchive={noop} onEdit={noop} onDry={noop} /></div>)
        // Main content after sidebar/padding: 3 old tracks at 1024 left
        // 201px cards after the 28px selection gutter. Test the real constraint.
        for (const [viewport, available, columns] of [[390, 358, 1], [1024, 720, 2], [1440, 1136, 3]]) {
          await page.setViewportSize({ width: viewport, height: 900 })
          await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><style>${css}</style></head><body><main style="width:${available}px">${view.container.innerHTML}</main></body></html>`)
          const grid = page.locator('main .grid').first()
          const widths = await grid.locator(':scope > div').evaluateAll(items => items.map(item => item.querySelector('[style]')!.getBoundingClientRect().width))
          expect(Math.min(...widths)).toBeGreaterThanOrEqual(300)
          expect(await grid.evaluate(el => getComputedStyle(el).gridTemplateColumns.split(' ').length)).toBe(columns)
          const title = page.locator('h3 span').filter({ hasText: 'Bambu Lab' }).first()
          expect(await title.evaluate(el => getComputedStyle(el).wordBreak)).toBe('normal')
          expect(await title.evaluate(el => getComputedStyle(el).overflowWrap)).toBe('break-word')
          // A word that fits must stay on a single line (range per character).
          expect(await title.evaluate(el => {
            const text = el.firstChild!
            const tops = Array.from({ length: 5 }, (_, i) => { const range = document.createRange(); range.setStart(text, i); range.setEnd(text, i + 1); return range.getBoundingClientRect().top })
            return new Set(tops).size
          })).toBe(1)
          expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport)
        }
        view.unmount()
      }
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('%s: all three disclosure close controls measure at least 44px at 1440', async family => {
    document.documentElement.dataset.themeFamily = family
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(32)
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(320)
    const disclosures = [
      { title: 'Full note', trigger: 'Show full note', ui: <ExpandableNote text={name} /> },
      { title: 'Filaments', trigger: 'Filaments', ui: <PrinterCard printer={{ id: 1, name: 'Printer', api_type: 'bambu', filament_slots: [{ slot_number: 1, filament_type: 'PLA' }] } as any} /> },
      { title: 'Filament name', trigger: 'Show full filament name', ui: <SpoolCard spool={{ id: 1, filament_name: name, status: 'active' } as any} onLoad={noop} onUnload={noop} onUse={noop} onArchive={noop} onEdit={noop} onDry={noop} /> },
    ]
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
    try {
      await page.route('**/*', route => route.abort())
      for (const { title, trigger, ui } of disclosures) {
        const view = mount(ui)
        fireEvent.click(screen.getByRole('button', { name: trigger }))
        await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><style>${css}</style></head><body>${document.body.innerHTML}</body></html>`)
        const close = page.getByRole('dialog', { name: title }).getByRole('button', { name: 'Close', exact: true })
        const box = (await close.boundingBox())!
        expect(box.height, title).toBeGreaterThanOrEqual(44)
        expect(box.width, title).toBeGreaterThanOrEqual(44)
        view.unmount()
      }
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('keeps Microsoft 365 settings and commands within 320px in %s', async family => {
    document.documentElement.dataset.themeFamily = family
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      const body = url === '/api/smtp-config' ? { enabled: true, auth: 'microsoft365', tenant_id: 'tenant.example',
        client_id: '11111111-2222-3333-4444-555555555555', username: 'long-mailbox-for-print-notifications@example.test' } : []
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }))
    const page = await browser.newPage({ viewport: { width: 320, height: 740 } })
    try {
      mount(<main className="p-4"><NotificationsTab /></main>)
      await screen.findByLabelText('Client secret')
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><style>${css}</style><body>${document.body.innerHTML}</body></html>`)
      for (const element of [page.getByLabel('Sign in with'), page.getByLabel('Client secret'), page.getByLabel('Mailbox'),
        page.getByText(/New-ServicePrincipal/), page.getByText(/Add-MailboxPermission/), page.getByText(/Set-CASMailbox/),
        page.getByRole('button', { name: 'Send Test Email' })]) {
        const box = (await element.boundingBox())!
        expect(box.x).toBeGreaterThanOrEqual(0)
        expect(box.x + box.width).toBeLessThanOrEqual(320)
      }
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it.each(['classic', 'foundry'])('keeps the mail certificate warning and PEM field within 320px in %s', async family => {
    document.documentElement.dataset.themeFamily = family
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      const body = url === '/api/smtp-config' ? { enabled: true, verify_certificate: null, ca_certificate: 'A'.repeat(64) } : []
      return new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } })
    }))
    const page = await browser.newPage({ viewport: { width: 320, height: 740 } })
    try {
      mount(<main className="p-4"><NotificationsTab /></main>)
      const check = await screen.findByRole('checkbox', { name: /Check the mail server/ })
      await page.route('**/*', route => route.abort())
      for (const element of [page.getByText(/ODIN is not checking/), page.getByLabel('Certificate authority certificate (PEM)')]) {
        await page.setContent(`<!doctype html><html data-theme-family="${family}"><style>${css}</style><body>${document.body.innerHTML}</body></html>`)
        for (const field of [element, page.getByText(/Check the mail server/)]) {
          const box = (await field.boundingBox())!
          expect(box.x).toBeGreaterThanOrEqual(0)
          expect(box.x + box.width).toBeLessThanOrEqual(320)
        }
        fireEvent.click(check)
      }
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it('classic: the password Show button fits the field at 390px and keeps its desktop size at 800px', async () => {
    document.documentElement.dataset.themeFamily = 'classic'
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      let body: unknown = []
      if (url === '/api/alert-preferences') body = []
      else if (url === '/api/smtp-config') body = { enabled: true, host: 'smtp.example.test', port: 587, username: 'odin@example.test' }
      else if (url === '/api/config/pause-reminders') body = { enabled: false, first_hours: 2, repeat_hours: 12 }
      else if (url === '/api/config/temperature-alerts') body = { enabled: false, under_c: 15, over_c: 15, sustain_minutes: 2, warmup_minutes: 5, idle_hot_nozzle_c: 60, idle_hot_bed_c: 50, disabled_printer_ids: [] }
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    }))
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      mount(<main className="p-4 space-y-4">
        <NotificationsTab />
      </main>)
      await screen.findByLabelText('SMTP password')
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html data-theme-family="classic"><head><style>${css}</style></head><body>${document.body.innerHTML}</body></html>`)

      const showButton = page.getByRole('button', { name: 'Show', exact: true })
      const passwordInput = page.getByLabel('SMTP password')
      const showBox = (await showButton.boundingBox())!
      const passwordBox = (await passwordInput.boundingBox())!
      expect(showBox.width).toBeGreaterThanOrEqual(44)
      expect(showBox.height).toBeGreaterThanOrEqual(44)
      expect(passwordBox.height).toBeGreaterThanOrEqual(44)
      expect(showBox.y).toBeGreaterThanOrEqual(passwordBox.y - 1)
      expect(showBox.y + showBox.height).toBeLessThanOrEqual(passwordBox.y + passwordBox.height + 6)
      expect(await passwordInput.evaluate(el => parseFloat(getComputedStyle(el).paddingRight))).toBeGreaterThanOrEqual(showBox.width)

      await page.setViewportSize({ width: 800, height: 900 })
      expect((await showButton.boundingBox())!.height).toBeLessThan(44)
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it('classic: a populated search field clears its 44px phone button and keeps its desktop size at 800px', async () => {
    document.documentElement.dataset.themeFamily = 'classic'
    const view = mount(<main className="p-4"><SearchInput value="benchy" onChange={noop} /></main>)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><html data-theme-family="classic"><head><style>${css}</style></head><body>${view.container.innerHTML}</body></html>`)

      const clearButton = page.getByRole('button', { name: 'Clear search', exact: true })
      const searchInput = page.getByRole('textbox', { name: 'Search', exact: true })
      expect(await searchInput.inputValue()).toBe('benchy')
      const clearBox = (await clearButton.boundingBox())!
      const searchBox = (await searchInput.boundingBox())!
      expect(clearBox.width).toBeGreaterThanOrEqual(44)
      expect(clearBox.height).toBeGreaterThanOrEqual(44)
      expect(searchBox.height).toBeGreaterThanOrEqual(44)
      expect(await searchInput.evaluate(el => parseFloat(getComputedStyle(el).paddingRight))).toBeGreaterThanOrEqual(clearBox.width)

      await page.setViewportSize({ width: 800, height: 900 })
      const desktopClear = (await clearButton.boundingBox())!
      expect(desktopClear.width).toBeLessThan(44)
      expect(desktopClear.height).toBeLessThan(44)
    } finally { await page.close() }
  })

  it.each(['classic', 'foundry'])('%s: custom fields settings, filters, spool card, and form fit at 390px', async family => {
    document.documentElement.dataset.themeFamily = family
    const defs = [
      { id: 1, entity: 'spool' as const, org_id: null, key: 'batch_note', label: 'Batch note with long label', field_type: 'text' as const, choices: null, multi_choice: false, sort_order: 0, created_at: '2026-12-02T00:00:00Z', can_edit: true },
      { id: 2, entity: 'spool' as const, org_id: null, key: 'temp_band', label: 'Temp band', field_type: 'integer_range' as const, choices: null, multi_choice: false, sort_order: 1, created_at: '2026-12-02T00:00:00Z', can_edit: true },
      { id: 3, entity: 'spool' as const, org_id: null, key: 'dried_at', label: 'Last dried', field_type: 'datetime' as const, choices: null, multi_choice: false, sort_order: 2, created_at: '2026-12-02T00:00:00Z', can_edit: true },
      { id: 4, entity: 'spool' as const, org_id: null, key: 'tags', label: 'Tags', field_type: 'choice' as const, choices: ['Verified', 'Dry box', 'Production'], multi_choice: true, sort_order: 3, created_at: '2026-12-02T00:00:00Z', can_edit: true },
    ]
    function Filters() {
      return <SpoolCustomFieldFilters {...useSpoolCustomFilters(defs).controls} />
    }
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false, staleTime: Infinity } } })
    client.setQueryData(['custom-fields', 'spool'], defs)
    client.setQueryData(['custom-fields', 'spool', { spool_id: 1 }], defs)
    client.setQueryData(['config'], { farm_timezone_effective: { zone: 'America/New_York' } })
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      const settingsView = mount(<div className="p-4 space-y-4">
        <CustomFieldsSettings />
        <Filters />
        <SpoolCard
          spool={{ id: 1, status: 'active', filament_brand: 'Fixture', filament_name: 'PLA', filament_material: 'PLA', custom_fields: { batch_note: 'Long-batch-code-'.repeat(4), temp_band: [200, 220], tags: ['Verified', 'Dry box'] } } as any}
          customFieldDefs={[{ ...defs[0], label: 'L'.repeat(80) }, ...defs.slice(1)]}
          onLoad={noop} onUnload={noop} onUse={noop} onArchive={noop} onEdit={noop} onDry={noop}
        />
      </div>, client)
      const showCurrent = () => page.setContent(`<!doctype html><html data-theme-family="${family}"><head><style>${css}</style></head><body>${document.body.innerHTML}</body></html>`)
      await showCurrent()
      const label = page.locator('dt').filter({ hasText: 'L'.repeat(80) })
      expect(await label.count()).toBe(1)
      expect(await label.evaluate(el => {
        const box = el.getBoundingClientRect()
        const row = el.parentElement!.getBoundingClientRect()
        return box.left >= row.left && box.right <= row.right && el.scrollWidth <= el.clientWidth &&
          box.height > parseFloat(getComputedStyle(el).lineHeight)
      })).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      for (const [open, confirm] of [
        ['Add custom field', 'Add field'], ['Edit Temp band', 'Save changes'], ['Delete Temp band', 'Delete field'],
      ]) {
        fireEvent.click(screen.getByRole('button', { name: open }))
        await showCurrent()
        const dialog = page.getByRole('dialog')
        for (const name of ['Close', 'Cancel', confirm]) {
          const action = dialog.getByRole('button', { name, exact: true })
          await action.scrollIntoViewIfNeeded()
          expect(await action.isVisible()).toBe(true)
          const box = await action.boundingBox()
          expect(box).toBeTruthy()
          expect(box!.x).toBeGreaterThanOrEqual(0)
          expect(box!.y).toBeGreaterThanOrEqual(0)
          expect(box!.x + box!.width).toBeLessThanOrEqual(390)
          expect(box!.y + box!.height).toBeLessThanOrEqual(844)
        }
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
      }
      settingsView.unmount()

      const modalView = mount(<EditSpoolModal
        spool={{ id: 1, filament_id: 1, filament_brand: 'Fixture', filament_name: 'PLA', filament_material: 'PLA', remaining_weight_g: 500, spool_weight_g: 250, low_stock_threshold_g: 50, custom_fields: { temp_band: [200, 220], tags: ['Verified'] } }}
        onClose={noop} onSave={noop}
      />, client)
      await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><style>${css}</style></head><body>${document.body.innerHTML}</body></html>`)
      expect(await page.getByRole('dialog').getByLabel('Temp band minimum').isVisible()).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      const form = page.getByRole('dialog').locator('form')
      expect(await form.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      modalView.unmount()
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it.each(['classic', 'foundry'])('%s: spool tags section, Find by tag modal and API token scope fit at 390px', async family => {
    document.documentElement.dataset.themeFamily = family
    vi.spyOn(apiModule.apiTokens, 'list').mockResolvedValue([])
    vi.spyOn(apiModule, 'getEducationMode').mockResolvedValue({ enabled: false } as any)
    vi.spyOn(apiModule.spoolTags, 'lastScan').mockResolvedValue({
      uid: 'E0040108662F6FBC', reader_id: 'bench', scanned_at: 'now', matched_spool_id: null,
      tag: { brand: 'A'.repeat(31), name: 'B'.repeat(63), material: 'PLA', net_weight_g: 1000,
        remaining_weight_g: null, diameter_assumed: true, ignored_values: 0 },
    })
    vi.spyOn(apiModule.spools, 'lookupByTag').mockRejectedValue(Object.assign(new Error('Unknown tag'), { status: 404 }))
    vi.spyOn(apiModule.filaments, 'list').mockResolvedValue([])
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
    const taggedSpool = {
      id: 1, org_id: 1, filament_id: 1, qr_code: 'SPL-0001',
      filament_brand: 'Fixture', filament_name: 'PLA', filament_material: 'PLA',
      remaining_weight_g: 500, spool_weight_g: 250, low_stock_threshold_g: 50,
      status: 'active', org_write_allowed: true,
      tags: [{ uid: '04A1B2C3D4E5F6070809', label: 'Long rim tag label for phone check' }],
    } as any
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      const showCurrent = () => page.setContent(`<!doctype html><html data-theme-family="${family}"><head><style>${css}</style></head><body>${document.body.innerHTML}</body></html>`)

      const editView = mount(<EditSpoolModal spool={taggedSpool} onClose={noop} onSave={noop} />, client)
      await showCurrent()
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      editView.unmount()

      const findView = mount(<FindByTagModal isOpen onClose={noop} spoolsList={[taggedSpool]} />, client)
      await showCurrent()
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      fireEvent.click(screen.getByRole('button', { name: 'Use the last scan from a reader' }))
      fireEvent.click(await screen.findByRole('button', { name: 'Use last scan' }))
      fireEvent.click(await screen.findByRole('button', { name: 'Create a spool from this tag' }))
      await showCurrent()
      expect(await page.getByRole('button', { name: 'Create spool' }).isVisible()).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      findView.unmount()

      const tokenView = mount(<div className="p-4"><APITokenManager /></div>, client)
      const newTokenBtn = await screen.findByText('New Token')
      fireEvent.click(newTokenBtn)
      await showCurrent()
      expect(await page.getByRole('button', { name: /Lets a tag reader report scans/ }).isVisible()).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      tokenView.unmount()
    } finally {
      vi.unstubAllGlobals()
      await page.close()
    }
  })

  it('fits the organization webhook destination and Remove row at 390 px', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
    const destination = 'https://….' + 'long-org-webhook-domain'.repeat(4) + '.example'
    const orgSettings = {
      webhook_url: null,
      webhook_url_set: true,
      webhook_destination: destination,
      webhook_type: 'slack',
      quiet_hours_enabled: false,
    }
    vi.spyOn(apiModule.orgs, 'getSettings').mockResolvedValue(orgSettings)
    client.setQueryData(['orgs'], [{ id: 1, name: 'Phone Org', member_count: 1 }])
    client.setQueryData(['printers-for-orgs'], [])
    client.setQueryData(['org-member-candidates', 1], [])
    client.setQueryData(['org-settings', 1], orgSettings)
    mount(<div className="p-4"><OrgManager /></div>, client)
    fireEvent.click(screen.getByRole('button', { name: 'Organization settings' }))
    await screen.findByText(`Sends to ${destination}`)
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    try {
      await page.route('**/*', route => route.abort())
      await page.setContent(`<!doctype html><meta name="viewport" content="width=device-width"><style>${css}</style>${document.body.innerHTML}`)
      expect(await page.getByText(`Sends to ${destination}`).isVisible()).toBe(true)
      expect(await page.getByRole('button', { name: 'Remove' }).isVisible()).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    } finally {
      await page.close()
    }
  })

})
