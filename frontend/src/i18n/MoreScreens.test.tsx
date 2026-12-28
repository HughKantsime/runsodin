import '../test/preloadLocales'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { I18nProvider, useTranslation } from '../contexts/I18nContext'
import Upload from '../pages/jobs/Upload'
import PrinterDetail from '../pages/printers/PrinterDetail'
import Alerts from '../pages/notifications/Alerts'
import Login from '../pages/auth/Login'
import ResetPassword from '../pages/auth/ResetPassword'
import { alerts } from '../api'
import { PrinterFitLine } from '../components/models/FileFacts'
import { translator } from './translate'
import de from './de.json'
import ja from './ja.json'

vi.mock('../permissions', () => ({ canDo: () => false, canAccessPage: () => false, getCurrentUser: () => ({ role: 'operator' }) }))
vi.mock('../BrandingContext', () => ({ useBranding: () => ({ app_name: 'ODIN', app_subtitle: 'Workshop' }) }))
vi.mock('../api', async original => ({
  ...await original<object>(),
  fetchAPI: vi.fn(async () => ({})),
  auth: { capabilities: async () => ({ smtp_enabled: true }) },
  alerts: { list: vi.fn() },
  printers: { powerBlockers: async () => [], dispatchRecovery: async () => ({ state: 'no_retained_claim' }) },
}))

let client: QueryClient
beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false, staleTime: Infinity } } })
  vi.stubGlobal('__APP_VERSION__', 'test')
  vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({ enabled: true }) })))
})
afterEach(() => {
  cleanup()
  client.clear()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
})

function ChangeLanguage() {
  const { setLocale } = useTranslation()
  return <button onClick={() => void setLocale('ja')}>日本語</button>
}

function mount(locale: string, content: React.ReactNode, path = '/') {
  localStorage.setItem('odin-locale', locale)
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}>
    <I18nProvider>{content}<ChangeLanguage /></I18nProvider>
  </MemoryRouter></QueryClientProvider>)
}

for (const [locale, messages] of [['de', de], ['ja', ja]] as const) {
  const t = translator(locale)

  it(`renders the ${locale} upload form and the full incompatible printer warning`, () => {
    mount(locale, <><Upload /><PrinterFitLine fit={{ count: 0, printers: [], sliced_for: 'Model {X}' }} /></>)
    expect(screen.getByRole('heading', { name: messages['upload.heading'] })).toBeVisible()
    expect(screen.getByLabelText(messages['upload.target'])).toHaveValue('')
    expect(screen.getByText(t('upload.drop', { types: '.3mf, .gcode', last: '.bgcode' }))).toBeVisible()
    expect(screen.getByText(t('fit.sliced', { model: 'Model {X}' }))).toBeVisible()
  })

  it(`renders the ${locale} printer header and urgent AMS heat warning`, () => {
    client.setQueryData(['printer', '3'], { id: 3, name: 'Orion', api_type: 'octoprint', gcode_state: 'IDLE',
      last_seen: new Date().toISOString(), ams_drying: [{ unit: 0, status: 'heat_out_of_control' }] })
    client.setQueryData(['printer-maintenance', 3], { state: 'ok' })
    client.setQueryData(['printer-telemetry', '3'], [])
    client.setQueryData(['printer-jobs', '3'], [])
    mount(locale, <Routes><Route path="/printers/:id" element={<PrinterDetail />} /></Routes>, '/printers/3')
    expect(screen.getByRole('heading', { name: 'Orion' })).toBeVisible()
    expect(screen.getByTitle(messages['detail.help_title'])).toBeVisible()
    expect(screen.getByRole('button', { name: messages['detail.back'] })).toBeVisible()
    expect(screen.getByTitle(messages['support.badge'])).toHaveTextContent(messages['support.experimental'])
    expect(screen.getByText(messages['drying.heat'], { exact: false })).toHaveAttribute('role', 'alert')
  })

  it(`renders ${locale} alert actions, leaves server text alone and filters by type code`, async () => {
    const row = { id: 12, title: 'Printer event', message: 'Last seen at 01:00 UTC. Check Orion.',
      alert_type: 'printer_offline', metadata_json: { last_seen: '2026-01-02T01:00:00Z' },
      severity: 'warning', is_read: false, is_dismissed: false, created_at: '2026-01-02T02:00:00Z' }
    vi.mocked(alerts.list).mockResolvedValue([row] as any)
    mount(locale, <Alerts />, '/alerts')
    expect(await screen.findByText(row.title)).toBeVisible()
    expect(screen.getByTitle(messages['alerts.config'])).toBeVisible()
    expect(screen.getByText(row.message)).toBeVisible()
    expect(screen.getByRole('button', { name: messages['alerts.delete'] })).toBeVisible()
    expect(screen.getByRole('option', { name: messages['alert_type.printer_offline'] })).toHaveValue('printer_offline')
    fireEvent.change(screen.getByLabelText(messages['alerts.type']), { target: { value: 'printer_offline' } })
    await waitFor(() => expect(alerts.list).toHaveBeenLastCalledWith(expect.objectContaining({ alert_type: 'printer_offline' }), expect.any(AbortSignal)))
  })

  it(`renders the ${locale} sign-in form before authentication`, async () => {
    mount(locale, <Login />)
    expect(screen.getByLabelText(messages['login.username'])).toHaveAttribute('placeholder', messages['login.enter_user'])
    expect(screen.getByLabelText(messages['login.password'])).toHaveAttribute('type', 'password')
    expect(screen.getByRole('button', { name: messages['login.sign_in'] })).toBeVisible()
    fireEvent.click(await screen.findByText(messages['login.forgot']))
    expect(screen.getByLabelText(messages['login.email'])).toBeVisible()
    expect(await screen.findByText(messages['login.provider'])).toBeVisible()
  })

  it(`renders ${locale} reset guidance when the link is incomplete`, () => {
    mount(locale, <ResetPassword />)
    expect(screen.getByText(messages['reset.invalid'])).toBeVisible()
    expect(screen.getByRole('link', { name: messages['reset.back'] })).toHaveAttribute('href', '/login')
  })
}

it('switches grouped alert controls in place without refetching the alerts', async () => {
  const row = { title: 'Orion', alert_type: 'printer_error', severity: 'warning', is_read: false,
    is_dismissed: false, printer_id: 1, created_at: '2026-01-02T02:00:00Z' }
  vi.mocked(alerts.list).mockResolvedValue([{ ...row, id: 1 }, { ...row, id: 2, is_read: true }] as any)
  mount('de', <Alerts />)
  expect(await screen.findByRole('button', { name: '1 Meldung als gelesen markieren' })).toBeVisible()
  fireEvent.click(screen.getByText('日本語'))
  expect(await screen.findByRole('button', { name: 'アラート 2 件を非表示にする' })).toBeVisible()
  expect(alerts.list).toHaveBeenCalledTimes(1)
})
