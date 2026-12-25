import '../../test/preloadLocales'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { I18nProvider } from '../../contexts/I18nContext'
import { translator } from '../../i18n/translate'
import { describePushTestDevice, type PushTestDevice } from '../../api/notifications'
import RequiresLicense from '../../components/shared/RequiresLicense'
import Settings from './Settings'

vi.mock('../../permissions', () => ({ getCurrentUser: () => ({ id: 1, role: 'admin', group_id: null }) }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ isPro: true, hasFeature: () => true }) }))
vi.mock('../../hooks/usePushNotifications', () => ({
  default: () => ({ isSupported: true, isSubscribed: false, permission: 'default', loading: false }),
}))

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.removeItem('odin-locale')
})

function show(locale: 'de' | 'ja', tab = 'general') {
  localStorage.setItem('odin-locale', locale)
  const writes: { path: string; data: unknown }[] = []
  const responses: Record<string, unknown> = {
    '/api/settings/language': { language: locale },
    '/api/settings/remote-access': { configured: false },
    '/api/alert-preferences': [],
    '/api/alert-preferences/first-layer-support': [{ name: 'Printer A', support: 'slicer' }],
    '/api/smtp-config': { enabled: true, use_tls: true, verify_certificate: false },
    '/api/config/pause-reminders': { enabled: true, first_hours: 1, repeat_hours: 2 },
    '/api/config/printer-offline': { grace_minutes: 5 },
    '/api/config/temperature-alerts': { enabled: true },
    '/api/power-circuits': [],
  }
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (init.method && init.method !== 'GET') writes.push({ path, data: JSON.parse(String(init.body || '{}')) })
    return Response.json(responses[path] ?? {})
  }))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, enabled: false } } })
  client.setQueryData(['config'], { scheduler_material_mode: 'prefer', blackout_timezone: 'Europe/Rome' })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/settings?tab=' + tab]}>
    <I18nProvider><Settings /></I18nProvider>
  </MemoryRouter></QueryClientProvider>)
  return writes
}

for (const locale of ['de', 'ja'] as const) {
  const t = translator(locale)
  it(`keeps the tier in the translated ${locale} license notice`, () => {
    localStorage.setItem('odin-locale', locale)
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ language: locale })))
    const what = t('settings.custom_role_permissions')
    const view = render(<I18nProvider><RequiresLicense what={what} /></I18nProvider>)
    expect(view.container).toHaveTextContent(t('settings.requires_license', { what, tier: 'Pro' }))
    expect(screen.getByText('Pro')).toBeVisible()
  })

  it(`renders general settings in ${locale} and saves the stored routing code`, async () => {
    const writes = show(locale)
    expect(screen.getByText(t('general.drying_warning'))).toBeVisible()
    expect(screen.getByRole('link', { name: t('general.farm_time_zone') })).toHaveAttribute('href', '#settings-farm-timezone')
    expect(screen.getByLabelText(t('general.quiet_hours_time_zone'))).toHaveValue('Europe/Rome')
    const mode = screen.getByLabelText(t('general.filament_routing'))
    expect(mode).toHaveDisplayValue(t('general.prefer'))
    fireEvent.change(mode, { target: { value: 'require' } })
    await waitFor(() => expect(writes).toContainEqual({ path: '/api/config', data: { scheduler_material_mode: 'require' } }))
    fireEvent.click(screen.getByRole('button', { name: t('settings.notifications') }))
    expect(await screen.findByText(t('notify.alert_preferences'))).toBeVisible()
  })

  it(`names notification switches in ${locale} and saves the original alert type`, async () => {
    const writes = show(locale, 'notifications')
    const label = t('alert_type.printer_error')
    expect(await screen.findByText(label)).toBeVisible()
    expect(await screen.findByText(t('notify.certificate_warning'))).toBeVisible()
    expect(await screen.findByText(t('heatAlert.temperature_warning'))).toBeVisible()
    expect(await screen.findByText(t('notify.needs_layer_information_from_the_slicer_names', { names: 'Printer A' }))).toBeVisible()
    fireEvent.click(screen.getByRole('switch', { name: t('notify.email_alerts_for_label', { label }) }))
    fireEvent.click(screen.getByRole('button', { name: t('notify.save_preferences') }))
    await waitFor(() => expect(writes).toContainEqual({ path: '/api/alert-preferences', data: {
      preferences: expect.arrayContaining([expect.objectContaining({ alert_type: 'printer_error', email: true })]),
    } }))
  })

  it(`warns about all browsers before push key rotation in ${locale}`, async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const writes = show(locale, 'notifications')
    fireEvent.click(await screen.findByRole('button', { name: t('notify.rotate_push_keys') }))
    expect(confirm).toHaveBeenCalledWith(t('notify.rotate_confirm'))
    expect(writes).toEqual([])
  })

  it(`updates the remote access status and navigation when switching from ${locale} to English`, async () => {
    show(locale)
    expect(await screen.findByText(t('accessStatus.remote_access_is_not_configured'))).toBeVisible()
    fireEvent.change(screen.getByLabelText(t('settings.language')), { target: { value: 'en' } })
    expect(await screen.findByText('Remote access is not configured.')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Notifications' })).toBeVisible()
    expect(screen.getByLabelText('Filament routing')).toHaveValue('prefer')
  })
}

it.each(['de', 'es', 'it', 'ja'] as const)('keeps phone results distinct and server reasons intact in %s', locale => {
  const t = translator(locale)
  const result = (status: string) => describePushTestDevice({
    status, device_id: 17, reason: 'Server_DETAIL', token_fingerprint: '', apns_id: null,
  } as PushTestDevice, t)
  const known = ['sent', 'not_configured', 'bad_device_token', 'topic_mismatch', 'auth_error', 'education_scope', 'other']
  expect(new Set(known.map(result)).size).toBe(known.length)
  expect(result('sent')).toContain(t('phoneTest.sent_check_the_phone'))
  expect(result('sent')).not.toContain('Server_DETAIL')
  for (const status of ['NEW_status', 'constructor', '__proto__']) {
    expect(result(status)).toContain(t('phoneTest.push_unexpected'))
    expect(result(status)).toContain('Server_DETAIL')
  }
})
