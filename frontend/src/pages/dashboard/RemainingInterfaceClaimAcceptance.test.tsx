import '../../test/preloadLocales'
import React from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import Dashboard from './Dashboard'
import { I18nProvider, LANGUAGES, useTranslation } from '../../contexts/I18nContext'
import en from '../../i18n/en.json'
import de from '../../i18n/de.json'
import ja from '../../i18n/ja.json'
import es from '../../i18n/es.json'
import itCatalog from '../../i18n/it.json'

const api = vi.hoisted(() => ({ language: vi.fn() }))
vi.mock('../../api', () => ({
  fetchAPI: api.language, stats: { get: vi.fn() }, jobs: { list: vi.fn() }, printers: { list: vi.fn() },
  printJobs: { list: vi.fn() }, alerts: { summary: vi.fn() }, maintenance: { getStatus: vi.fn() },
  archives: { accountingSummary: async () => ({ unresolved: 0, by_cause: [], oldest_completed_at: null }) },
}))
vi.mock('../../permissions', () => ({ getCurrentUser: () => null, canAccessPage: () => true, canDo: () => true }))
const catalogs = { en, de, ja, es, it: itCatalog }
const clients: QueryClient[] = []
function LocaleProbe() {
  const { locale, t, setLocale } = useTranslation()
  return <><output data-testid="locale">{locale}</output><output data-testid="translated">{t('nav.dashboard')}</output><output data-testid="fallback">{t('alerts.mark_all_read')}</output><output data-testid="unknown">{t('missing-test-key', 'Supplied default')}</output><output data-testid="raw">{t('missing-test-key')}</output><button onClick={() => setLocale('it')}>Change to Italian</button><button onClick={() => setLocale('invalid')}>Unsupported locale</button></>
}
function Route() { const l = useLocation(); return <output data-testid="route">{l.pathname}</output> }
function showDashboard(tasks: any[] = []) {
  const c = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } }); clients.push(c)
  c.setQueryData(['stats'], { jobs: {} }); c.setQueryData(['jobs', 'active'], []); c.setQueryData(['print-jobs'], [])
  c.setQueryData(['printers', 'active', null, null], [{ id: 1, name: 'Fixture Alpha', last_seen: new Date().toISOString(), gcode_state: 'IDLE', filament_slots: [] }, { id: 2, name: 'Fixture Beta', last_seen: new Date().toISOString(), gcode_state: 'IDLE', filament_slots: [] }])
  c.setQueryData(['maintenance-status'], [{ printer_id: 1, printer_name: 'Fixture Alpha', tasks }])
  const view = render(<QueryClientProvider client={c}><MemoryRouter><I18nProvider><Route /><Dashboard /></I18nProvider></MemoryRouter></QueryClientProvider>)
  return { ...view, client: c }
}
const due = { task_name: 'Lubricate rails', status: 'overdue', progress_percent: 130, hours_since_service: 120, days_since_service: 30 }
beforeEach(() => { localStorage.clear(); vi.clearAllMocks(); api.language.mockResolvedValue({}) })
afterEach(() => { cleanup(); clients.forEach(c => c.clear()); clients.length = 0; vi.restoreAllMocks() })

it('F16-16.5-01 exposes the advertised five locale codes and 8434 English keys', () => {
  expect(LANGUAGES.map(l => l.code).sort()).toEqual(['de','en','es','it','ja'])
  expect(Object.keys(en)).toHaveLength(8434)
  for (const catalog of Object.values(catalogs)) {
    expect(Object.values(catalog).every(value => typeof value === 'string' && value.length > 0)).toBe(true)
    expect(Object.keys(catalog).sort()).toEqual(Object.keys(en).sort())
    expect(catalog['general.idle_conditions']).toMatch(/OctoPrint.*PrusaLink/)
  }
})
it.each(['en','de','ja','es','it'] as const)('F16-16.5-01 actual provider translates a populated key for %s', locale => {
  localStorage.setItem('odin-locale', locale); render(<I18nProvider><LocaleProbe /></I18nProvider>)
  expect(screen.getByTestId('translated')).toHaveTextContent(catalogs[locale]['nav.dashboard'])
  expect(screen.getByTestId('unknown')).toHaveTextContent('Supplied default'); expect(screen.getByTestId('raw')).toHaveTextContent('missing-test-key')
})
it('F16-16.5-01 translates German keys, saves locale changes and rejects invalid locale', async () => {
  localStorage.setItem('odin-locale', 'de'); render(<I18nProvider><LocaleProbe /></I18nProvider>)
  expect(screen.getByTestId('fallback')).toHaveTextContent(de['alerts.mark_all_read'])
  fireEvent.click(screen.getByRole('button', { name: 'Change to Italian' }))
  expect(screen.getByTestId('translated')).toHaveTextContent(itCatalog['nav.dashboard']); expect(localStorage.getItem('odin-locale')).toBe('it')
  await waitFor(() => expect(api.language).toHaveBeenCalledWith('/settings/language', { method: 'PUT', body: JSON.stringify({ language: 'it' }) }))
  fireEvent.click(screen.getByRole('button', { name: 'Unsupported locale' })); expect(screen.getByTestId('locale')).toHaveTextContent('it')
})
it('F16-16.5-01 initializes from server locale preference', async () => {
  api.language.mockResolvedValue({ language: 'ja' }); render(<I18nProvider><LocaleProbe /></I18nProvider>)
  await waitFor(() => expect(screen.getByTestId('translated')).toHaveTextContent(ja['nav.dashboard']))
  expect(localStorage.getItem('odin-locale')).toBe('ja')
})
it.each(['de','ja','es','it'] as const)('F16-16.5-01 %s covers every advertised English key', locale => {
  expect(Object.keys(catalogs[locale]).sort()).toEqual(Object.keys(en).sort())
})
it.each(['de','ja','es','it'] as const)('F16-16.5-01 actual dashboard uses %s heading and stat translation', locale => {
  localStorage.setItem('odin-locale', locale); showDashboard()
  expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(catalogs[locale]['nav.dashboard'])
  expect(screen.getByText(catalogs[locale]['dashboard.completed_today'])).toBeInTheDocument()
})
it('F16-16.6-01 renders two actual dashboard printer cards with navigation', () => {
  const view = showDashboard(); const fleet = view.container.querySelector('[data-capture="fleet-grid"]')!
  expect(within(fleet as HTMLElement).getByRole('heading', { name: 'Fixture Alpha' })).toBeInTheDocument()
  expect(within(fleet as HTMLElement).getByRole('heading', { name: 'Fixture Beta' })).toBeInTheDocument()
  expect(fleet).toHaveClass('grid-cols-1', 'sm:grid-cols-2', 'lg:grid-cols-3', 'xl:grid-cols-4')
  fireEvent.click(screen.getByRole('heading', { name: 'Fixture Alpha' })); expect(screen.getByTestId('route')).toHaveTextContent('/printers')
})
it('F16-16.6-02 renders clamped progress, overdue badge, near-due task and maintenance navigation', () => {
  showDashboard([due, { ...due, task_name: 'Clean bed', status: 'ok', progress_percent: 80 }, { ...due, task_name: 'Hidden low-progress task', status: 'ok', progress_percent: 74 }])
  const heading = screen.getByRole('heading', { name: 'Maintenance Due' }); const widget = heading.parentElement!
  const bars = within(widget).getAllByRole('progressbar'); expect(bars.map(b => b.getAttribute('aria-valuenow'))).toEqual(['100','80'])
  expect(within(widget).getAllByText('OVERDUE')).toHaveLength(1); expect(within(widget).queryByText('Hidden low-progress task')).not.toBeInTheDocument()
  expect(within(widget).getAllByText('30d since service · 120h printed')).toHaveLength(2)
  fireEvent.click(within(widget).getByText('Lubricate rails')); expect(screen.getByTestId('route')).toHaveTextContent('/maintenance')
})
it('orders maintenance hours and days in Japanese and preserves server details', () => {
  localStorage.setItem('odin-locale', 'ja')
  showDashboard([due, { ...due, hours_since_service: 0 }, { ...due, due_detail: 'check the belt' }])
  expect(screen.getByText('印刷時間 120時間 · 整備から30日')).toBeVisible()
  expect(screen.getByText('整備から30日')).toBeVisible()
  expect(screen.getByText('check the belt')).toBeVisible()
})
it('F16-16.6-02 limits visible maintenance cards to six with remaining count', () => {
  showDashboard(Array.from({ length: 8 }, (_, i) => ({ ...due, task_name: `Task ${i}` })))
  const widget = screen.getByRole('heading', { name: 'Maintenance Due' }).parentElement!
  expect(within(widget).getAllByRole('progressbar')).toHaveLength(6); expect(within(widget).getByText('+2 more')).toBeInTheDocument()
})
it('F16-16.6-02 hides maintenance widget when no task requires attention', () => {
  showDashboard([{ ...due, status: 'ok', progress_percent: 74 }]); expect(screen.queryByRole('heading', { name: 'Maintenance Due' })).not.toBeInTheDocument()
})
it('renders the dashboard without a settlement link when no filament is unaccounted for', async () => {
  const { client } = showDashboard()
  await waitFor(() => expect(client.getQueryState(['archive-accounting-summary'])?.status).toBe('success'))
  expect(screen.queryByRole('link', { name: /filament settled/i })).not.toBeInTheDocument()
  expect(screen.queryByText("This section couldn't load")).not.toBeInTheDocument()
})

it('links the unread subset separately from current warnings and the full history', async () => {
  const { client } = showDashboard()
  client.setQueryData(['dash-alert-summary'], { total: 400, print_failed: 0, spool_low: 399, maintenance_overdue: 1 })
  client.setQueryData(['alert-summary'], { total: 1, print_failed: 0, spool_low: 1, maintenance_overdue: 0 })
  expect(await screen.findByRole('link', { name: /Unread alerts for failed prints.*400/ })).toHaveAttribute('href', '/alerts?filter=dashboard')
  expect(await screen.findByRole('link', { name: /Alert history/ })).toHaveAttribute('href', '/alerts')
  expect(screen.getByRole('link', { name: /1 Spool Low alert/ })).toHaveAttribute('href', '/alerts?filter=current&alert_type=spool_low')
})

it('links a paused print even when it is the only current warning', async () => {
  const { client } = showDashboard()
  client.setQueryData(['alert-summary'], { total: 1, print_paused: 1, print_failed: 0, spool_low: 0, maintenance_overdue: 0 })
  const link = await screen.findByRole('link', { name: '1 paused print' })
  expect(link).toHaveAttribute('href', '/alerts?filter=current&alert_type=print_paused')
  expect(link.querySelector('svg')).toHaveClass('text-[var(--status-warning)]')
  client.setQueryData(['alert-summary'], { total: 3, print_paused: 2, print_failed: 1, spool_low: 0, maintenance_overdue: 0 })
  expect(await screen.findByRole('link', { name: '2 paused prints' })).toBe(link.parentElement!.firstElementChild)
})
