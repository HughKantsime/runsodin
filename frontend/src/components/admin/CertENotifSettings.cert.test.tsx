// Cert-E F13-13.2-01 (per-org quiet hours UI), F13-13.1-03/04/05/06/07 (webhook UI),
// F13-13.1-02 (SMTP UI): real components + real API client replaying responses
// captured from the real backend (tests/test_contracts/test_cert_E_notif_wire.py).
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import * as permissions from '../../permissions'
import { I18nProvider } from '../../contexts/I18nContext'
import { loadLocale } from '../../i18n/translate'
import OrgManager from './OrgManager'
import { FarmAlertQuietHours } from './AlertQuietHoursZone'
import WebhookSettings from './WebhookSettings'
import NotificationsTab from './NotificationsTab'
import orgFixture from '../../test-fixtures/cert-E-notif-org-settings.json'
import catalog from './webhookCatalog.json'
import tiers from '../../test-fixtures/alert-channel-entitlements.json'
import adminFixture from '../../test-fixtures/cert-E-notif-admin.json'
import fjordFixture from '../../../../tests/accessibility/fixtures/fjord.json'

vi.mock('../../permissions', async (importOriginal) => ({ ...(await importOriginal<any>()), canDo: () => true }))
let features: string[] = tiers.pro
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ isPro: features.includes('email_notifications'), hasFeature: (feature: string) => features.includes(feature) }) }))
vi.mock('../../hooks/usePushNotifications', () => ({ default: () => ({ isSupported: false, isSubscribed: false, permission: 'default', loading: false, subscribe: vi.fn(), unsubscribe: vi.fn() }) }))

type Call = { method: string; path: string; body: any }
let calls: Call[] = []
function wire(routes: Record<string, unknown>) {
  calls = []
  globalThis.fetch = vi.fn(async (input: any, init: any = {}) => {
    const method = (init.method || 'GET').toUpperCase()
    const path = String(input).replace(/^\/api/, '')
    calls.push({ method, path, body: typeof init.body === 'string' ? JSON.parse(init.body) : undefined })
    const body = routes[`${method} ${path}`]
    return new Response(JSON.stringify(body ?? { detail: 'unmapped' }), { status: body === undefined ? 500 : 200, headers: { 'Content-Type': 'application/json' } })
  }) as any
}
const withQuery = (node: React.ReactNode) => <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{node}</QueryClientProvider>
afterEach(() => { features = tiers.pro; cleanup(); vi.clearAllMocks() })

// ---------------- Per-org quiet hours ----------------

test.each([orgFixture.settings, { ...orgFixture.settings, quiet_hours_local_timezone: 'Europe/Berlin' }])(
  'CertENotif: org settings confirm $quiet_hours_local_timezone and save an edited window', async settings => {
  wire({ 'GET /orgs': orgFixture.orgs, 'GET /orgs/1/member-candidates': [], 'GET /orgs/2/member-candidates': [], 'GET /printers': [], 'GET /orgs/1/settings': settings,
         'PUT /orgs/1/settings': orgFixture.put_response })
  render(withQuery(<OrgManager />))
  const card = (await screen.findByText('school')).closest('.rounded-md.p-4') as HTMLElement
  fireEvent.click(within(card).getByRole('button', { name: 'Organization settings' }))
  const toggle = await within(card).findByRole('checkbox', { name: 'Quiet hours' })
  await waitFor(() => expect(toggle).toBeChecked())
  expect(within(card).getByDisplayValue('21:30')).toBeInTheDocument()
  const webhookInput = within(card).getByLabelText('Webhook URL') as HTMLInputElement
  expect(webhookInput.value).toBe('')
  expect(webhookInput.placeholder).toBe('Leave blank to keep the current address')
  expect(within(card).getByText('Sends to https://….cert-e.test')).toBeVisible()
  expect(within(card).getByText(`These hours are still read as UTC. Confirm your time zone to apply them in local time. After confirmation, these hours will use ${settings.quiet_hours_local_timezone}.`)).toBeVisible()
  fireEvent.click(within(card).getByRole('button', { name: `Confirm time zone (${settings.quiet_hours_local_timezone})` }))
  expect(calls.some(c => c.method === 'PUT')).toBe(false)
  fireEvent.click(within(card).getByLabelText('Critical alerts ignore quiet hours'))
  fireEvent.click(within(card).getByLabelText('Send a digest when quiet hours end'))
  fireEvent.change(within(card).getByDisplayValue('06:45'), { target: { value: '07:15' } })
  fireEvent.click(within(card).getByRole('button', { name: 'Save Settings' }))
  await waitFor(() => expect(calls.find(c => c.method === 'PUT')).toBeTruthy())
  const put = calls.find(c => c.method === 'PUT')!
  expect(put.path).toBe('/orgs/1/settings')
  expect(put.body).not.toHaveProperty('timezone')
  expect(put.body).not.toHaveProperty('webhook_url')
  expect(put.body).not.toHaveProperty('webhook_url_set')
  expect(put.body).not.toHaveProperty('webhook_destination')
  expect(put.body).toMatchObject({ quiet_hours_enabled: true, quiet_hours_start: '21:30', quiet_hours_end: '07:15', quiet_hours_timezone_confirmed: true,
                                   quiet_hours_critical_override: true, quiet_hours_digest_enabled: false,
                                   webhook_type: 'discord' })
  // The sibling org's settings were never touched.
  expect(calls.some(c => c.path === '/orgs/2/settings')).toBe(false)
})

test('CertENotif: org webhook Remove sends empty string and entering a new address sends it', async () => {
  wire({ 'GET /orgs': orgFixture.orgs, 'GET /orgs/1/member-candidates': [], 'GET /orgs/2/member-candidates': [], 'GET /printers': [],
         'GET /orgs/1/settings': orgFixture.settings, 'PUT /orgs/1/settings': orgFixture.put_response })
  render(withQuery(<OrgManager />))
  const card = (await screen.findByText('school')).closest('.rounded-md.p-4') as HTMLElement
  fireEvent.click(within(card).getByRole('button', { name: 'Organization settings' }))
  const removeBtn = await within(card).findByRole('button', { name: 'Remove' })
  fireEvent.click(removeBtn)
  await waitFor(() => expect(calls.filter(c => c.method === 'PUT')).toHaveLength(1))
  expect(calls.find(c => c.method === 'PUT')!.body).toEqual({ webhook_url: '' })

  const input = within(card).getByLabelText('Webhook URL')
  fireEvent.change(input, { target: { value: 'https://hooks.slack.com/services/t1/b1/new-k' } })
  fireEvent.click(within(card).getByRole('button', { name: 'Save Settings' }))
  await waitFor(() => expect(calls.filter(c => c.method === 'PUT')).toHaveLength(2))
  expect(calls.filter(c => c.method === 'PUT')[1].body).toMatchObject({ webhook_url: 'https://hooks.slack.com/services/t1/b1/new-k' })
})

test('CertENotif: unreadable stored org webhook shows notice and Remove control', async () => {
  wire({ 'GET /orgs': orgFixture.orgs, 'GET /orgs/1/member-candidates': [], 'GET /orgs/2/member-candidates': [], 'GET /printers': [],
         'GET /orgs/1/settings': { ...orgFixture.settings, webhook_url: null, webhook_url_set: true, webhook_destination: '(stored value unreadable)' },
         'PUT /orgs/1/settings': orgFixture.put_response })
  render(withQuery(<OrgManager />))
  const card = (await screen.findByText('school')).closest('.rounded-md.p-4') as HTMLElement
  fireEvent.click(within(card).getByRole('button', { name: 'Organization settings' }))
  expect(await within(card).findByText('(stored value unreadable)')).toBeVisible()
  expect(within(card).getByRole('button', { name: 'Remove' })).toBeVisible()
})

test('farm alert hours stay in UTC until the administrator confirms the displayed zone', async () => {
  const hours = { enabled: true, start: '22:00', end: '07:00', local_timezone: 'America/New_York', timezone_confirmed: false }
  wire({ 'GET /config/quiet-hours': hours, 'PUT /config/quiet-hours': { status: 'ok' } })
  render(<FarmAlertQuietHours />)
  expect(await screen.findByText('Alert quiet hours use UTC.')).toBeVisible()
  expect(screen.getByText('These hours are still read as UTC. Confirm your time zone to apply them in local time. After confirmation, these hours will use America/New_York.')).toBeVisible()
  expect(calls.some(c => c.method === 'PUT')).toBe(false)
  hours.timezone_confirmed = true
  fireEvent.click(screen.getByRole('button', { name: 'Confirm time zone (America/New_York)' }))
  expect(await screen.findByText('Alert quiet hours use America/New_York.')).toBeVisible()
  expect(calls.find(c => c.method === 'PUT')?.body).toEqual({ timezone_confirmed: true })
  expect(screen.queryByText(/These hours are still read as UTC/)).toBeNull()
})

// ---------------- Webhooks UI ----------------

function webhookWire() {
  wire({ 'GET /webhooks': adminFixture.webhooks, 'POST /webhooks': { success: true, message: 'Webhook created' } })
}

test('CertENotif: configured Discord webhook from the real list renders with type and events', async () => {
  webhookWire()
  render(<WebhookSettings />)
  expect(await screen.findByText('Synthetic Discord')).toBeInTheDocument()
  expect(screen.getByText('discord')).toBeInTheDocument()
  expect(screen.getByText('https://….cert-e.test')).toBeVisible()
  expect(screen.getByText('Enabled')).toBeInTheDocument()
})

test('CertENotif: Add Webhook creates a Discord webhook via POST /webhooks', async () => {
  webhookWire()
  render(<WebhookSettings />)
  fireEvent.click(await screen.findByRole('button', { name: /Add Webhook/ }))
  fireEvent.change(screen.getByPlaceholderText('https://discord.com/api/webhooks/...'), { target: { value: 'https://discord.cert-e.test/api/webhooks/2/y' } })
  fireEvent.click(screen.getByRole('button', { name: 'Create Webhook' }))
  await waitFor(() => expect(calls.find(c => c.method === 'POST')).toBeTruthy())
  expect(calls.find(c => c.method === 'POST')!.body).toMatchObject({ url: 'https://discord.cert-e.test/api/webhooks/2/y', webhook_type: 'discord' })
})

// Fixed (was: uppercase event ids that the case-sensitive backend selection never matched).
test.each([['Print Failed', 'print_failed'], ['Printer offline', 'printer_offline'], ['First layer done', 'first_layer_done'], ['Print started', 'print_started'], ['System alerts', 'system']])(
  'CertENotif: selecting %s submits the canonical dispatched event id', async (label, event) => {
  webhookWire()
  render(<WebhookSettings />)
  fireEvent.click(await screen.findByRole('button', { name: /Add Webhook/ }))
  fireEvent.change(screen.getByPlaceholderText('https://discord.com/api/webhooks/...'), { target: { value: 'https://discord.cert-e.test/x' } })
  fireEvent.click(screen.getByRole('button', { name: label }))
  fireEvent.click(screen.getByRole('button', { name: 'Create Webhook' }))
  await waitFor(() => expect(calls.find(c => c.method === 'POST')).toBeTruthy())
  expect(calls.find(c => c.method === 'POST')!.body.alert_types).toEqual([event])
})

// Fixed (was: the selector offered only Discord and Slack).
test('CertENotif: webhook type selector offers every advertised channel', async () => {
  webhookWire()
  render(<WebhookSettings />)
  fireEvent.click(await screen.findByRole('button', { name: /Add Webhook/ }))
  const options = within(screen.getAllByRole('combobox')[0]).getAllByRole('option').map(o => (o as HTMLOptionElement).value)
  expect(options).toEqual(catalog.kinds)
  const subtitle = screen.getByText(/^Send alerts to /)
  for (const option of within(screen.getAllByRole('combobox')[0]).getAllByRole('option')) {
    expect(subtitle).toHaveTextContent(option.textContent!)
  }
  for (const id of catalog.alertTypes) {
    const label = { spool_low: 'Spool Low', maintenance_overdue: 'Maintenance Due', printer_error: 'Printer Errors', system: 'System alerts' }[id] ?? id.split('_').join(' ')
    expect(screen.getByRole('button', { name: new RegExp('^' + label + '$', 'i') })).toBeVisible()
  }
})

test('CertENotif: no selected event submits no selection (receive all alerts)', async () => {
  webhookWire()
  render(<WebhookSettings />)
  fireEvent.click(await screen.findByRole('button', { name: /Add Webhook/ }))
  fireEvent.change(screen.getByPlaceholderText('https://discord.com/api/webhooks/...'), { target: { value: 'https://discord.cert-e.test/all' } })
  fireEvent.click(screen.getByRole('button', { name: 'Create Webhook' }))
  await waitFor(() => expect(calls.find(c => c.method === 'POST')).toBeTruthy())
  expect(calls.find(c => c.method === 'POST')!.body.alert_types).toBeNull()
})

test('CertENotif: Pushover option shows the credential format', async () => {
  webhookWire()
  render(<WebhookSettings />)
  fireEvent.click(await screen.findByRole('button', { name: /Add Webhook/ }))
  fireEvent.change(screen.getAllByRole('combobox')[0], { target: { value: 'pushover' } })
  expect(screen.getByPlaceholderText('user_key|api_token')).toBeInTheDocument()
})

test('Gotify accepts a server address and a password field and clears the token after saving', async () => {
  const address = 'https://alerts.test'
  wire({ 'GET /webhooks': [{ id: 41, name: 'Farm alerts', webhook_type: 'gotify', destination: address, has_credentials: true, has_token: true }],
         'POST /webhooks': { success: true } })
  render(<WebhookSettings />)
  expect(await screen.findByText('Farm alerts')).toBeVisible()
  expect(screen.queryByLabelText('App token')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Add Webhook' }))
  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'gotify' } })
  const input = screen.getByLabelText('App token')
  expect(input).toHaveAttribute('type', 'password')
  expect(input).toHaveValue('')
  fireEvent.change(screen.getByLabelText('Server address'), { target: { value: address } })
  expect(screen.getByRole('button', { name: 'Create Webhook' })).toBeDisabled()
  fireEvent.change(input, { target: { value: 'bad|key' } })
  fireEvent.click(screen.getByRole('button', { name: 'Create Webhook' }))
  expect(calls.some(c => c.method === 'POST')).toBe(false)
  fireEvent.change(input, { target: { value: 'app-key' } })
  fireEvent.click(screen.getByRole('button', { name: 'Create Webhook' }))
  await waitFor(() => expect(screen.queryByLabelText('App token')).toBeNull())
  expect(calls.find(c => c.method === 'POST')?.body).toMatchObject({ webhook_type: 'gotify', url: address + '|app-key' })
  fireEvent.click(screen.getByRole('button', { name: 'Add Webhook' }))
  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'gotify' } })
  expect(screen.getByLabelText('App token')).toHaveValue('')
})

test.each([null, 1])('Private addresses checkbox for an administrator in group %s', async group_id => {
  const user = vi.spyOn(permissions, 'getCurrentUser').mockReturnValue({ username: 'admin', role: 'admin', group_id })
  try {
    wire({ 'GET /webhooks': [], 'GET /webhooks/network-setting': { allow_private: false },
           'PUT /webhooks/network-setting': { allow_private: true } })
    render(<WebhookSettings />)
    await screen.findByText('No webhooks configured')
    const name = 'Allow Gotify, ntfy and generic webhooks to send to private network addresses'
    if (group_id) {
      expect(screen.queryByRole('checkbox', { name })).toBeNull()
      expect(calls.some(c => c.path === '/webhooks/network-setting')).toBe(false)
    } else {
      const checkbox = screen.getByRole('checkbox', { name })
      await waitFor(() => expect(checkbox).toBeEnabled())
      expect(checkbox).not.toBeChecked()
      fireEvent.click(checkbox)
      await waitFor(() => expect(checkbox).toBeChecked())
      expect(calls.find(c => c.method === 'PUT')).toMatchObject({ path: '/webhooks/network-setting', body: { allow_private: true } })
    }
  } finally { user.mockRestore() }
})

// ---------------- SMTP UI ----------------

const certificateLabel = "Check the mail server's certificate (recommended)"
const pemLabel = 'Certificate authority certificate (PEM)'
const warning = "ODIN is not checking your mail server's certificate, so someone on your network could pose as it and read the mail password."
const lastSmtpSave = () => calls.filter(c => c.path === '/smtp-config' && c.method === 'PUT').pop()!.body

test('SMTP encryption uses the saved mode, including on a custom port, and requires saving before testing', async () => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config, encryption: 'implicit' },
    'PUT /smtp-config': { status: 'ok' }, 'POST /alerts/test-email': { status: 'ok' } })
  render(<NotificationsTab />)
  const mode = await screen.findByRole('combobox', { name: 'Encryption' })
  expect(mode).toHaveDisplayValue('Implicit TLS')
  expect(mode).toHaveAccessibleDescription(/STARTTLS.*587.*465/)
  expect(within(mode).getAllByRole('option')).toHaveLength(2)
  const send = screen.getByRole('button', { name: 'Send Test Email' })
  for (const encryption of ['starttls', 'implicit']) {
    fireEvent.change(mode, { target: { value: encryption } })
    expect(send).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
    await waitFor(() => expect(send).toBeEnabled())
    expect(lastSmtpSave()).toMatchObject({ encryption, port: 2525, use_tls: true })
  }
  fireEvent.click(send)
  await waitFor(() => expect(calls.some(c => c.path === '/alerts/test-email')).toBe(true))
})

test.each([
  ['Could not start a secure connection to the mail server (TLS).', /sichere Verbindung.*TLS/],
  ['Could not reach the mail server, or it did not start a secure connection (TLS). Check the port and the encryption mode.',
    /Mailserver.*TLS.*Port.*Verschlüsselung/],
] as const)('legacy port 465 selects implicit TLS and translates the test failure: %s', async (detail, translated) => {
  await loadLocale('de')
  localStorage.setItem('odin-locale', 'de')
  try {
    wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config, port: 465, encryption: undefined } })
    render(<I18nProvider localOnly><NotificationsTab /></I18nProvider>)
    expect(await screen.findByLabelText('Verschlüsselung')).toHaveValue('implicit')
    vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({ detail }),
      { status: 502, headers: { 'Content-Type': 'application/json' } }))
    fireEvent.click(screen.getByRole('button', { name: /Test-E-Mail senden/i }))
    expect(await screen.findByText(translated)).toBeVisible()
  } finally {
    localStorage.removeItem('odin-locale')
  }
})

test('an invalid mail certificate is explained in the chosen language on save', async () => {
  await loadLocale('de')
  localStorage.setItem('odin-locale', 'de')
  try {
    wire({ 'GET /alert-preferences': [], 'GET /smtp-config': adminFixture.smtp_config })
    render(<I18nProvider localOnly><NotificationsTab /></I18nProvider>)
    await screen.findByLabelText('Verschlüsselung')
    vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({
      detail: 'The certificate must be in PEM format.',
    }), { status: 400, headers: { 'Content-Type': 'application/json' } }))
    fireEvent.click(screen.getByRole('button', { name: /SMTP speichern/i }))
    expect(await screen.findByText(/Zertifikat.*PEM-Format/)).toBeVisible()
  } finally {
    localStorage.removeItem('odin-locale')
  }
})

test('changing encryption alone leaves an unset certificate choice alone', async () => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config, verify_certificate: null },
    'PUT /smtp-config': { status: 'ok' } })
  render(<NotificationsTab />)
  const mode = await screen.findByLabelText('Encryption')
  const check = screen.getByLabelText(certificateLabel)
  fireEvent.change(mode, { target: { value: 'implicit' } })
  expect(check).toBeChecked()
  expect(screen.getByLabelText(pemLabel)).toBeVisible()
  fireEvent.change(mode, { target: { value: 'starttls' } })
  expect(check).not.toBeChecked()
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await screen.findByText('SMTP saved!')
  expect(lastSmtpSave()).not.toHaveProperty('verify_certificate')
})

test.each([true, false])('switching from a saved implicit relay respects whether verification was inferred (%s)', async inferred => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config,
    encryption: 'implicit', verify_certificate: true, verify_certificate_inferred: inferred } })
  render(<NotificationsTab />)
  const mode = await screen.findByLabelText('Encryption')
  const check = screen.getByLabelText(certificateLabel)
  expect(check).toBeChecked()
  fireEvent.change(mode, { target: { value: 'starttls' } })
  expect((check as HTMLInputElement).checked).toBe(!inferred)
})

test('typing 4650 only selects implicit TLS while the port is 465', async () => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config, port: 587 },
    'PUT /smtp-config': { status: 'ok' } })
  render(<NotificationsTab />)
  const mode = await screen.findByLabelText('Encryption')
  const port = screen.getByLabelText('Port')
  for (const value of ['4', '46', '465', '4650']) {
    fireEvent.change(port, { target: { value } })
    expect(mode).toHaveValue(value === '465' ? 'implicit' : 'starttls')
  }
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await screen.findByText('SMTP saved!')
  expect(lastSmtpSave()).toMatchObject({ port: 4650, encryption: 'starttls' })
  fireEvent.change(port, { target: { value: '465' } })
  expect(mode).toHaveValue('starttls')
})

test.each(['implicit', 'starttls'])('a stored %s mode stays selected when the port changes', async encryption => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config,
    port: 2525, encryption, encryption_stored: true } })
  render(<NotificationsTab />)
  const mode = await screen.findByLabelText('Encryption')
  for (const value of ['587', '465', '25']) {
    fireEvent.change(screen.getByLabelText('Port'), { target: { value } })
    expect(mode).toHaveValue(encryption)
  }
})

test('the usual ports select encryption until the administrator picks a mode', async () => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config, verify_certificate: null },
    'PUT /smtp-config': { status: 'ok' } })
  render(<NotificationsTab />)
  const mode = await screen.findByLabelText('Encryption')
  const port = screen.getByLabelText('Port')
  const changePort = (value: string) => fireEvent.change(port, { target: { value } })
  expect(mode).toHaveAccessibleDescription(/STARTTLS.*587.*465/)
  changePort('')
  expect(port).toHaveValue(null)
  for (const starttls of ['587', '25']) {
    changePort('465')
    expect(mode).toHaveValue('implicit')
    expect(screen.getByLabelText(certificateLabel)).toBeChecked()
    changePort(starttls)
    expect(mode).toHaveValue('starttls')
    expect(screen.getByLabelText(certificateLabel)).not.toBeChecked()
  }
  fireEvent.change(mode, { target: { value: 'implicit' } })
  changePort('587')
  expect(mode).toHaveValue('implicit')
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await screen.findByText('SMTP saved!')
  expect(lastSmtpSave()).toMatchObject({ port: 587, encryption: 'implicit' })
  expect(lastSmtpSave()).not.toHaveProperty('verify_certificate')
  fireEvent.change(mode, { target: { value: 'starttls' } })
  changePort('465')
  expect(mode).toHaveValue('starttls')
})

test('choosing implicit TLS checks certificates unless the administrator opted out', async () => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config, verify_certificate: null },
    'PUT /smtp-config': { status: 'ok' } })
  render(<NotificationsTab />)
  const mode = await screen.findByLabelText('Encryption')
  const check = screen.getByLabelText(certificateLabel)
  expect(check).not.toBeChecked()
  fireEvent.change(mode, { target: { value: 'implicit' } })
  expect(check).toBeChecked()
  fireEvent.click(check)
  fireEvent.change(mode, { target: { value: 'starttls' } })
  fireEvent.change(mode, { target: { value: 'implicit' } })
  expect(check).not.toBeChecked()
  expect(check).toHaveAccessibleDescription(warning)
  expect(screen.getByText(warning)).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await screen.findByText('SMTP saved!')
  expect(lastSmtpSave()).toMatchObject({ encryption: 'implicit', verify_certificate: false })
})

test('an existing relay with TLS off keeps its settings on save', async () => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config, use_tls: false },
    'PUT /smtp-config': { status: 'ok' } })
  render(<NotificationsTab />)
  await screen.findByLabelText('SMTP Host')
  expect(screen.queryByLabelText('Encryption')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await screen.findByText('SMTP saved!')
  expect(lastSmtpSave().use_tls).toBe(false)
  expect(lastSmtpSave()).not.toHaveProperty('encryption')
})

test('new mail settings check certificates and let the administrator enter or clear a CA', async () => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config, enabled: false, host: '' },
    'PUT /smtp-config': { status: 'ok' } })
  render(<NotificationsTab />)
  await screen.findByLabelText('SMTP Host')
  fireEvent.click(screen.getByRole('switch', { name: 'Email notifications (SMTP)' }))
  expect(screen.getByRole('checkbox', { name: certificateLabel })).toBeChecked()
  const pem = screen.getByRole('textbox', { name: pemLabel })
  expect(pem.tagName).toBe('TEXTAREA')
  expect(pem).toHaveAccessibleDescription('Only needed if your mail server uses its own certificate.')
  for (const value of ['first line\nsecond line', '']) {
    fireEvent.change(pem, { target: { value } })
    fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
    await screen.findByText('SMTP saved!')
    expect(lastSmtpSave().ca_certificate).toBe(value)
  }
})

test.each([null, false])('unchecked certificate setting %s explains the risk and survives unrelated edits', async verify => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config,
    verify_certificate: verify, ca_certificate: 'saved certificate' }, 'PUT /smtp-config': { status: 'ok' } })
  render(<NotificationsTab />)
  const check = await screen.findByRole('checkbox', { name: certificateLabel })
  expect(check).not.toBeChecked()
  expect(check).toHaveAccessibleDescription(warning + (verify === null ? ' Turn the check on, save, and send a test email.' : ''))
  expect(screen.queryByLabelText(pemLabel)).toBeNull()
  fireEvent.change(screen.getByLabelText('SMTP Host'), { target: { value: 'other.example.test' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await screen.findByText('SMTP saved!')
  const body = lastSmtpSave()
  expect(body).not.toHaveProperty('verify_certificate')
  expect(body).not.toHaveProperty('ca_certificate')
  fireEvent.click(check)
  expect(screen.getByLabelText(pemLabel)).toHaveValue('saved certificate')
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await screen.findByText('SMTP saved!')
  expect(lastSmtpSave().verify_certificate).toBe(true)
  fireEvent.click(check)
  expect(check).toHaveAccessibleDescription(warning)
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await screen.findByText('SMTP saved!')
  expect(lastSmtpSave().verify_certificate).toBe(false)
})

test('saving Microsoft 365 resets the password method to system trust when switching back', async () => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config,
    verify_certificate: false, ca_certificate: 'previous CA' }, 'PUT /smtp-config': { status: 'ok' } })
  render(<NotificationsTab />)
  const method = await screen.findByLabelText('Sign in with')
  fireEvent.change(method, { target: { value: 'microsoft365' } })
  fireEvent.click(screen.getByRole('switch', { name: 'Email notifications (SMTP)' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await screen.findByText('SMTP saved!')
  expect(lastSmtpSave()).not.toHaveProperty('verify_certificate')
  expect(lastSmtpSave()).not.toHaveProperty('ca_certificate')
  fireEvent.click(screen.getByRole('switch', { name: 'Email notifications (SMTP)' }))
  fireEvent.change(method, { target: { value: 'password' } })
  expect(screen.getByLabelText(certificateLabel)).toBeChecked()
  expect(screen.getByLabelText(pemLabel)).toHaveValue('')
})

test('CertENotif: SMTP card shows the stored configuration and saves without resending the password', async () => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': adminFixture.smtp_config,
         'PUT /smtp-config': { status: 'ok', message: 'SMTP configuration updated' } })
  render(<NotificationsTab />)
  const host = await screen.findByLabelText('SMTP Host')
  await waitFor(() => expect(host).toHaveValue('smtp.cert-e.test'))
  expect(screen.getByLabelText('Port')).toHaveValue(2525)
  expect(screen.getByPlaceholderText(/\(saved\)$/)).toBeInTheDocument()
  fireEvent.change(host, { target: { value: 'mail.cert-e.test' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await waitFor(() => expect(calls.find(c => c.method === 'PUT')).toBeTruthy())
  const put = calls.find(c => c.method === 'PUT')!
  expect(put.path).toBe('/smtp-config')
  // cert-fix-F: the SMTP card also saves the reset-link base URL (stored value, else this origin).
  expect(put.body).toEqual({ auth: 'password', use_tls: true, encryption: 'starttls', enabled: true, host: 'mail.cert-e.test', port: 2525, username: 'odin', from_address: 'odin@example.test',
    base_url: window.location.origin })
})

test('Fjord A22 education license shows the SMTP host with delivery off', async () => {
  features = fjordFixture['GET /api/license'].features
  wire({
    'GET /alert-preferences': fjordFixture['GET /api/alert-preferences'],
    'GET /smtp-config': fjordFixture['GET /api/smtp-config'],
  })
  render(<NotificationsTab />)
  const host = await screen.findByLabelText('SMTP Host')
  expect(host).toBeVisible()
  expect(host.closest('[inert]')).not.toBeNull()
})

test('pause and cancellation preferences are visible, default on, and preserve a saved opt-out', async () => {
  wire({ 'GET /alert-preferences': [{ alert_type: 'print_paused', in_app: false, browser_push: false, email: false }],
         'GET /smtp-config': adminFixture.smtp_config, 'PUT /alert-preferences': { status: 'ok' } })
  render(<NotificationsTab />)
  await screen.findByText('Print Paused')
  expect(screen.getByText('Print Cancelled')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Save Preferences' }))
  await waitFor(() => expect(calls.find(c => c.path === '/alert-preferences' && c.method === 'PUT')).toBeTruthy())
  const saved = calls.find(c => c.path === '/alert-preferences' && c.method === 'PUT')!.body.preferences
  expect(saved).toContainEqual(expect.objectContaining({ alert_type: 'print_paused', in_app: false, browser_push: false }))
  expect(saved).toContainEqual(expect.objectContaining({ alert_type: 'print_cancelled', in_app: true, browser_push: true }))
})

test('farm administrator can enable quiet hours and save a window, digest and critical alert choice', async () => {
  const hours = { enabled: false, start: '22:00', end: '07:00', digest: true, critical_override: false, timezone_confirmed: true, local_timezone: 'UTC' }
  wire({ 'GET /config/quiet-hours': hours, 'PUT /config/quiet-hours': { status: 'ok' } })
  render(<FarmAlertQuietHours />)
  fireEvent.click(await screen.findByLabelText('Enable farm alert quiet hours'))
  fireEvent.change(screen.getByLabelText('Start'), { target: { value: '21:30' } })
  fireEvent.change(screen.getByLabelText('End'), { target: { value: '06:15' } })
  fireEvent.click(screen.getByLabelText('Send a digest when quiet hours end'))
  fireEvent.click(screen.getByLabelText('Critical alerts ignore quiet hours'))
  fireEvent.click(screen.getByRole('button', { name: 'Save quiet hours' }))
  await waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body).toEqual({
    enabled: true, start: '21:30', end: '06:15', digest: false, critical_override: true,
  }))
})

test.each([true, false])('disabling quiet hours after clearing End saves at phone width %s', async phone => {
  vi.stubGlobal('matchMedia', () => ({ matches: phone }))
  try {
    wire({ 'GET /config/quiet-hours': { enabled: true, start: '22:00', end: '07:00', digest: true, critical_override: true },
           'PUT /config/quiet-hours': { status: 'ok' } })
    render(<FarmAlertQuietHours />)
    expect(await screen.findByLabelText('Critical alerts ignore quiet hours')).toBeChecked()
    fireEvent.change(screen.getByLabelText('End'), { target: { value: '' } })
    fireEvent.click(screen.getByLabelText('Enable farm alert quiet hours'))
    fireEvent.click(screen.getByRole('button', { name: 'Save quiet hours' }))
    await waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body).toEqual({ enabled: false }))
  } finally { vi.unstubAllGlobals() }
})

test.each(Object.entries(tiers))('%s channel controls match the server licence', async (_, channels) => {
  features = channels
  wire({ 'GET /alert-preferences': [], 'GET /webhooks': adminFixture.webhooks })
  render(<><NotificationsTab /><WebhookSettings /></>)
  expect((await screen.findByRole('switch', { name: 'Email alerts for Spool Low' }) as HTMLButtonElement).disabled)
    .toBe(!features.includes('email_notifications'))
  expect((screen.getByRole('switch', { name: 'Push alerts for Spool Low' }) as HTMLButtonElement).disabled)
    .toBe(!features.includes('push_notifications'))
  expect((await screen.findByRole('button', { name: /^(Enabled|Disabled)$/ }) as HTMLButtonElement).disabled)
    .toBe(!features.includes('webhooks'))
  if (!features.includes('email_notifications')) expect(screen.getByText('Email alerts are not part of this plan.')).toBeVisible()
})

const applicationId = '11111111-2222-3333-4444-555555555555'
const mailbox = 'alerts@example.test'

test('Microsoft 365 shows local setup commands and saves only the chosen method before testing', async () => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': adminFixture.smtp_config,
    'PUT /smtp-config': { status: 'ok' }, 'POST /alerts/test-email': { status: 'ok', message: 'The mail server accepted the test email.' } })
  render(<NotificationsTab />)
  const method = await screen.findByRole('combobox', { name: 'Sign in with' })
  expect(method).toHaveDisplayValue('Username and password')
  const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })
  change('SMTP Host', 'smtp.office365.com')
  expect(screen.getByText(/end of December 2026/)).toBeVisible()
  change('SMTP Host', 'smtp-mail.outlook.com')
  expect(screen.queryByText(/end of December 2026/)).toBeNull()
  change('SMTP password', 'unused')
  change('Sign in with', 'microsoft365')
  for (const label of ['SMTP Host', 'Port', 'Encryption', 'SMTP password', 'Username', certificateLabel, pemLabel]) expect(screen.queryByLabelText(label)).toBeNull()
  change('Directory (tenant) ID', 'company.example')
  change('Application (client) ID', applicationId)
  change('Client secret', 'synth-app')
  change('Mailbox', mailbox)
  change('From address', '')
  expect(screen.getByLabelText('Client secret')).toHaveAttribute('type', 'password')
  expect(screen.getByText('SMTP.SendAsApp')).toBeVisible()
  expect(screen.getByText(/security defaults block SMTP/)).toBeVisible()
  expect(screen.getByText(`New-ServicePrincipal -AppId ${applicationId} -ObjectId <object ID from Enterprise applications>`)).toBeVisible()
  expect(screen.getByText(`Add-MailboxPermission -Identity ${mailbox} -User <service principal ID> -AccessRights FullAccess`)).toBeVisible()
  expect(screen.getByText(`Set-CASMailbox -Identity ${mailbox} -SmtpClientAuthenticationDisabled $false`)).toBeVisible()
  expect(calls.every(c => c.method === 'GET')).toBe(true)
  const send = screen.getByRole('button', { name: 'Send Test Email' })
  expect(send).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await waitFor(() => expect(send).toBeEnabled())
  expect(calls.find(c => c.method === 'PUT')?.body).toEqual({
    enabled: true, auth: 'microsoft365', tenant_id: 'company.example', client_id: applicationId,
    client_secret: 'synth-app', username: mailbox, from_address: '', base_url: window.location.origin,
  })
  expect(screen.getByLabelText('Client secret')).toHaveValue('')
  expect(screen.getByLabelText('From address')).toHaveValue('')
  fireEvent.click(send)
  expect(await screen.findByText('The mail server accepted the test email.')).toBeVisible()
})

test('Microsoft 365 keeps a saved secret private and shows a refused test message', async () => {
  wire({ 'GET /alert-preferences': [], 'GET /smtp-config': { ...adminFixture.smtp_config, auth: 'microsoft365',
    username: mailbox, from_address: mailbox, tenant_id: 'company.example', client_id: applicationId, client_secret_set: true, password_set: false },
    'PUT /smtp-config': { status: 'ok' } })
  render(<NotificationsTab />)
  expect(await screen.findByLabelText('Sign in with')).toHaveDisplayValue('Microsoft 365')
  expect(screen.getByLabelText('From address')).toHaveValue('')
  expect(screen.getByLabelText('Client secret')).toHaveAttribute('placeholder', 'Leave blank to keep the saved secret')
  fireEvent.click(screen.getByRole('button', { name: 'Save SMTP' }))
  await screen.findByText('SMTP saved!')
  expect(calls.find(c => c.method === 'PUT')?.body).not.toHaveProperty('client_secret')
  vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'Microsoft refused the sign-in (AADSTS999).' }),
    { status: 502, headers: { 'Content-Type': 'application/json' } }))
  fireEvent.click(screen.getByRole('button', { name: 'Send Test Email' }))
  expect(await screen.findByText('Microsoft refused the sign-in (AADSTS999).')).toBeVisible()
  fireEvent.change(screen.getByLabelText('Directory (tenant) ID'), { target: { value: 'new.example' } })
  expect(screen.getByLabelText('Client secret')).toHaveAttribute('placeholder', 'Enter the secret value')
  expect(screen.queryByText(/Microsoft refused/)).toBeNull()
})
