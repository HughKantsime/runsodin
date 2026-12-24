/**
 * Cert F / cluster C - F12-12.1-06: Settings and Audit routes guarded by RoleGate.
 *
 * Real App route table, real ProtectedRoute, real permissions module and real RoleGate. The only boundary
 * is window.fetch, which returns the producer wire captured from a real ODIN server
 * (tests/test_contracts/test_cert_F_C_ui_wire.py; the embedded JSON below is checked against that capture).
 * Heavy page bodies are replaced by headings so the test observes which route actually mounted.
 */
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from '../../App'
import { clearSensitiveBrowserState } from '../../permissions'

const WIRE = /*WIRE-BEGIN*/{"roles":{"admin":{"me":{"email":"certadmin@example.test","group_id":null,"has_local_password":true,"id":1,"role":"admin","username":"certadmin"},"permissions":{"action_access":{"alerts.read":["admin","operator","viewer"],"archives.correct_filament":["admin","operator"],"archives.settle_filament":["admin","operator"],"education.classes_assess":["admin","operator","viewer"],"education.classes_manage":["admin","operator","viewer"],"education.classes_read":["admin","operator","viewer"],"education.classes_submit":["admin","operator","viewer"],"education.reorder":["admin","operator","viewer"],"education.roster_manage":["admin"],"education.training_manage":["admin","operator","viewer"],"education.training_read":["admin","operator","viewer"],"education.training_take":["admin","operator","viewer"],"jobs.approve":["admin","operator"],"jobs.cancel":["admin","operator"],"jobs.complete":["admin","operator"],"jobs.create":["admin","operator"],"jobs.delete":["admin","operator"],"jobs.deliver":["admin","operator"],"jobs.edit":["admin","operator"],"jobs.inspect":["admin","operator"],"jobs.inspection_policy":["admin"],"jobs.reject":["admin","operator"],"jobs.resubmit":["admin","operator","viewer"],"jobs.start":["admin","operator"],"jobs.submit":["admin","operator","viewer"],"jobs.traceability":["admin","operator"],"jobs.traceability_fields":["admin"],"maintenance.log":["admin","operator"],"maintenance.tasks":["admin","operator"],"models.create":["admin","operator"],"models.delete":["admin"],"models.edit":["admin","operator"],"models.plates":["admin","operator"],"orders.create":["admin","operator"],"orders.delete":["admin","operator"],"orders.edit":["admin"],"orders.ship":["admin","operator"],"orders.shopify_manage":["admin"],"plate_plans.manage":["admin","operator"],"printers.add":["admin"],"printers.answer_restart_question":["admin","operator"],"printers.delete":["admin"],"printers.dispatch_recovery":["admin"],"printers.edit":["admin","operator"],"printers.plug":["admin","operator"],"printers.power_attest":["admin"],"printers.reorder":["admin","operator"],"printers.slots":["admin","operator"],"products.assortment":["admin"],"products.assortment_preview":["admin","operator"],"products.create":["admin","operator"],"products.delete":["admin"],"products.edit":["admin","operator"],"products.finishing":["admin","operator"],"products.inspections":["admin","operator"],"products.materials_manage":["admin"],"products.materials_preview":["admin","operator"],"products.materials_receive":["admin","operator"],"products.operations":["admin","operator"],"products.outside_prints":["admin","operator"],"products.recipes":["admin","operator"],"products.square_manage":["admin"],"products.square_send":["admin","operator"],"products.square_settle":["admin"],"settings.edit":["admin"],"spools.delete":["admin","operator"],"spools.edit":["admin","operator"],"timeline.move":["admin","operator"],"upload.delete":["admin","operator"],"upload.schedule":["admin","operator"],"upload.upload":["admin","operator"],"users.restore_superadmin":["admin"]},"page_access":{"admin":["admin"],"alerts":["admin","operator","viewer"],"analytics":["admin","operator","viewer"],"audit":["admin"],"branding":["admin"],"calculator":["admin","operator","viewer"],"cameras":["admin","operator","viewer"],"dashboard":["admin","operator","viewer"],"education":["admin","operator","viewer"],"education_reports":["admin","operator"],"jobs":["admin","operator","viewer"],"maintenance":["admin","operator"],"models":["admin","operator","viewer"],"orders":["admin","operator","viewer"],"printers":["admin","operator","viewer"],"products":["admin","operator","viewer"],"settings":["admin"],"spools":["admin","operator","viewer"],"timeline":["admin","operator","viewer"],"upload":["admin","operator"]}}},"operator":{"me":{"email":"ui_operator@example.test","group_id":null,"has_local_password":true,"id":2,"role":"operator","username":"ui_operator"},"permissions":{"action_access":{"alerts.read":["admin","operator","viewer"],"archives.correct_filament":["admin","operator"],"archives.settle_filament":["admin","operator"],"education.classes_assess":["admin","operator","viewer"],"education.classes_manage":["admin","operator","viewer"],"education.classes_read":["admin","operator","viewer"],"education.classes_submit":["admin","operator","viewer"],"education.reorder":["admin","operator","viewer"],"education.roster_manage":["admin"],"education.training_manage":["admin","operator","viewer"],"education.training_read":["admin","operator","viewer"],"education.training_take":["admin","operator","viewer"],"jobs.approve":["admin","operator"],"jobs.cancel":["admin","operator"],"jobs.complete":["admin","operator"],"jobs.create":["admin","operator"],"jobs.delete":["admin","operator"],"jobs.deliver":["admin","operator"],"jobs.edit":["admin","operator"],"jobs.inspect":["admin","operator"],"jobs.inspection_policy":["admin"],"jobs.reject":["admin","operator"],"jobs.resubmit":["admin","operator","viewer"],"jobs.start":["admin","operator"],"jobs.submit":["admin","operator","viewer"],"jobs.traceability":["admin","operator"],"jobs.traceability_fields":["admin"],"maintenance.log":["admin","operator"],"maintenance.tasks":["admin","operator"],"models.create":["admin","operator"],"models.delete":["admin"],"models.edit":["admin","operator"],"models.plates":["admin","operator"],"orders.create":["admin","operator"],"orders.delete":["admin","operator"],"orders.edit":["admin"],"orders.ship":["admin","operator"],"orders.shopify_manage":["admin"],"plate_plans.manage":["admin","operator"],"printers.add":["admin"],"printers.answer_restart_question":["admin","operator"],"printers.delete":["admin"],"printers.dispatch_recovery":["admin"],"printers.edit":["admin","operator"],"printers.plug":["admin","operator"],"printers.power_attest":["admin"],"printers.reorder":["admin","operator"],"printers.slots":["admin","operator"],"products.assortment":["admin"],"products.assortment_preview":["admin","operator"],"products.create":["admin","operator"],"products.delete":["admin"],"products.edit":["admin","operator"],"products.finishing":["admin","operator"],"products.inspections":["admin","operator"],"products.materials_manage":["admin"],"products.materials_preview":["admin","operator"],"products.materials_receive":["admin","operator"],"products.operations":["admin","operator"],"products.outside_prints":["admin","operator"],"products.recipes":["admin","operator"],"products.square_manage":["admin"],"products.square_send":["admin","operator"],"products.square_settle":["admin"],"settings.edit":["admin"],"spools.delete":["admin","operator"],"spools.edit":["admin","operator"],"timeline.move":["admin","operator"],"upload.delete":["admin","operator"],"upload.schedule":["admin","operator"],"upload.upload":["admin","operator"],"users.restore_superadmin":["admin"]},"page_access":{"admin":["admin"],"alerts":["admin","operator","viewer"],"analytics":["admin","operator","viewer"],"audit":["admin"],"branding":["admin"],"calculator":["admin","operator","viewer"],"cameras":["admin","operator","viewer"],"dashboard":["admin","operator","viewer"],"education":["admin","operator","viewer"],"education_reports":["admin","operator"],"jobs":["admin","operator","viewer"],"maintenance":["admin","operator"],"models":["admin","operator","viewer"],"orders":["admin","operator","viewer"],"printers":["admin","operator","viewer"],"products":["admin","operator","viewer"],"settings":["admin"],"spools":["admin","operator","viewer"],"timeline":["admin","operator","viewer"],"upload":["admin","operator"]}}},"viewer":{"me":{"email":"ui_viewer@example.test","group_id":null,"has_local_password":true,"id":3,"role":"viewer","username":"ui_viewer"},"permissions":{"action_access":{"alerts.read":["admin","operator","viewer"],"archives.correct_filament":["admin","operator"],"archives.settle_filament":["admin","operator"],"education.classes_assess":["admin","operator","viewer"],"education.classes_manage":["admin","operator","viewer"],"education.classes_read":["admin","operator","viewer"],"education.classes_submit":["admin","operator","viewer"],"education.reorder":["admin","operator","viewer"],"education.roster_manage":["admin"],"education.training_manage":["admin","operator","viewer"],"education.training_read":["admin","operator","viewer"],"education.training_take":["admin","operator","viewer"],"jobs.approve":["admin","operator"],"jobs.cancel":["admin","operator"],"jobs.complete":["admin","operator"],"jobs.create":["admin","operator"],"jobs.delete":["admin","operator"],"jobs.deliver":["admin","operator"],"jobs.edit":["admin","operator"],"jobs.inspect":["admin","operator"],"jobs.inspection_policy":["admin"],"jobs.reject":["admin","operator"],"jobs.resubmit":["admin","operator","viewer"],"jobs.start":["admin","operator"],"jobs.submit":["admin","operator","viewer"],"jobs.traceability":["admin","operator"],"jobs.traceability_fields":["admin"],"maintenance.log":["admin","operator"],"maintenance.tasks":["admin","operator"],"models.create":["admin","operator"],"models.delete":["admin"],"models.edit":["admin","operator"],"models.plates":["admin","operator"],"orders.create":["admin","operator"],"orders.delete":["admin","operator"],"orders.edit":["admin"],"orders.ship":["admin","operator"],"orders.shopify_manage":["admin"],"plate_plans.manage":["admin","operator"],"printers.add":["admin"],"printers.answer_restart_question":["admin","operator"],"printers.delete":["admin"],"printers.dispatch_recovery":["admin"],"printers.edit":["admin","operator"],"printers.plug":["admin","operator"],"printers.power_attest":["admin"],"printers.reorder":["admin","operator"],"printers.slots":["admin","operator"],"products.assortment":["admin"],"products.assortment_preview":["admin","operator"],"products.create":["admin","operator"],"products.delete":["admin"],"products.edit":["admin","operator"],"products.finishing":["admin","operator"],"products.inspections":["admin","operator"],"products.materials_manage":["admin"],"products.materials_preview":["admin","operator"],"products.materials_receive":["admin","operator"],"products.operations":["admin","operator"],"products.outside_prints":["admin","operator"],"products.recipes":["admin","operator"],"products.square_manage":["admin"],"products.square_send":["admin","operator"],"products.square_settle":["admin"],"settings.edit":["admin"],"spools.delete":["admin","operator"],"spools.edit":["admin","operator"],"timeline.move":["admin","operator"],"upload.delete":["admin","operator"],"upload.schedule":["admin","operator"],"upload.upload":["admin","operator"],"users.restore_superadmin":["admin"]},"page_access":{"admin":["admin"],"alerts":["admin","operator","viewer"],"analytics":["admin","operator","viewer"],"audit":["admin"],"branding":["admin"],"calculator":["admin","operator","viewer"],"cameras":["admin","operator","viewer"],"dashboard":["admin","operator","viewer"],"education":["admin","operator","viewer"],"education_reports":["admin","operator"],"jobs":["admin","operator","viewer"],"maintenance":["admin","operator"],"models":["admin","operator","viewer"],"orders":["admin","operator","viewer"],"printers":["admin","operator","viewer"],"products":["admin","operator","viewer"],"settings":["admin"],"spools":["admin","operator","viewer"],"timeline":["admin","operator","viewer"],"upload":["admin","operator"]}}}}}/*WIRE-END*/

vi.mock('../../api', () => ({ auth: { mfaStatus: async () => ({ mfa_enabled: false }) }, sessions: { list: async () => [] }, apiTokens: { list: async () => [] }, setup: { status: vi.fn().mockResolvedValue({ needs_setup: false }) }, stats: { get: vi.fn().mockResolvedValue({}) }, printers: { list: vi.fn().mockResolvedValue([]) }, pricingConfig: { get: vi.fn().mockResolvedValue({ ui_mode: 'advanced' }) }, getEducationMode: vi.fn().mockResolvedValue({ enabled: false }), fetchAPI: vi.fn().mockResolvedValue({}), config: { getNetwork: vi.fn().mockResolvedValue({}) }, backups: { list: vi.fn().mockResolvedValue([]) } }))
vi.mock('../../BrandingContext', () => ({ useBranding: () => ({ app_name: 'Synthetic farm' }) }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ tier: 'enterprise', isPro: true, hasFeature: () => true, isProPage: () => false }) }))
vi.mock('../../contexts/OrgContext', () => ({ useOrg: () => ({ orgId: null }) }))
vi.mock('../../hooks/useWebSocket', () => ({ default: () => null }))
vi.mock('../../hooks/useKeyboardShortcuts', () => ({ default: () => ({ showHelp: false, setShowHelp: vi.fn() }) }))
vi.mock('../notifications/AlertBell', () => ({ default: () => null }))
vi.mock('../printers/EmergencyStop', () => ({ default: () => null }))
vi.mock('../shared/UpgradeBanner', () => ({ default: () => null }))
vi.mock('../shared/GlobalSearch', () => ({ default: () => null }))
vi.mock('../layout/MobileHeader', () => ({ default: () => null }))
vi.mock('../layout/ThemeToggle', () => ({ default: () => null }))
vi.mock('../printers/CameraPipProvider', () => ({ default: ({ children }: any) => <>{children}</> }))
vi.mock('../shared/KeyboardShortcutsModal', () => ({ default: () => null }))
vi.mock('../../pages/dashboard/Dashboard', () => ({ default: () => <h1>Dashboard page</h1> }))
vi.mock('../../pages/admin/Settings', () => ({ default: () => <h1>Settings page</h1> }))
vi.mock('../../pages/admin/AuditLogs', () => ({ default: () => <h1>Audit page</h1> }))
vi.mock('../../pages/auth/Login', () => ({ default: () => <h1>Login page</h1> }))

type Role = 'admin' | 'operator' | 'viewer'

function serve(role: Role | null) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
    if (role === null) return json(401, { detail: 'Not authenticated' })
    if (url === '/api/auth/me') return json(200, (WIRE.roles as any)[role].me)
    if (url === '/api/permissions') return json(200, (WIRE.roles as any)[role].permissions)
    return json(404, { detail: 'Not Found' })
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function visit(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></QueryClientProvider>)
}

beforeEach(async () => {
  await clearSensitiveBrowserState()
  vi.stubGlobal('__APP_VERSION__', 'synthetic')
  vi.stubGlobal('matchMedia', vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
})
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.unstubAllGlobals() })

for (const role of ['operator', 'viewer'] as const) {
  for (const path of ['/settings', '/audit']) {
    it(`F12-12.1-06 ${role} direct URL ${path} is redirected to the dashboard without mounting the page`, async () => {
      serve(role)
      visit(path)
      expect(await screen.findByRole('heading', { name: 'Dashboard page' })).toBeInTheDocument()
      expect(screen.queryByRole('heading', { name: /Settings page|Audit page/ })).not.toBeInTheDocument()
    })
  }
}

it.each(['admin', 'operator', 'viewer'] as const)('shows Settings in desktop and mobile navigation only when %s has access', async role => {
  serve(role)
  visit('/')
  await screen.findByRole('heading', {name: 'Dashboard page'})
  expect(!!screen.queryByRole('link', {name: 'Settings'})).toBe(role === 'admin')
  fireEvent.click(screen.getByRole('button', {name: 'More'}))
  const menu = within(screen.getByRole('dialog', {name: 'More navigation'}))
  expect(!!menu.queryByRole('link', {name: 'Settings'})).toBe(role === 'admin')
})

it('F12-12.1-06 admin direct URL /settings mounts the Settings page', async () => {
  serve('admin')
  visit('/settings')
  expect(await screen.findByRole('heading', { name: 'Settings page' })).toBeInTheDocument()
})

it.each(['admin', 'operator', 'viewer'] as const)('%s can open Account and manage their own security', async role => {
  serve(role)
  visit('/account')
  expect(await screen.findByRole('link', { name: 'Account' })).toHaveAttribute('href', '/account')
  for (const name of ['Account', 'Two-Factor Authentication', 'API Tokens', 'Active Sessions']) {
    expect(await screen.findByRole('heading', { name })).toBeVisible()
  }
})

it('F12-12.1-06 unauthenticated direct URLs go to login', async () => {
  for (const path of ['/settings', '/audit', '/account']) {
    serve(null)
    visit(path)
    expect(await screen.findByRole('heading', { name: 'Login page' })).toBeInTheDocument()
    cleanup()
  }
})

// Regression for F12-12.1-06 (fixed): App.tsx gates /audit with RoleGate page="audit"; the RBAC map
// (backend/modules/organizations/routes_permissions.py RBAC_DEFAULT_PAGE_ACCESS) had no "audit" key, so admins
// were bounced to the dashboard. The producer wire above now carries "audit": ["admin"].
it('F12-12.1-06 admin direct URL /audit mounts the Audit page', async () => {
  serve('admin')
  visit('/audit')
  expect(await screen.findByRole('heading', { name: 'Audit page' }, { timeout: 1500 })).toBeInTheDocument()
})
