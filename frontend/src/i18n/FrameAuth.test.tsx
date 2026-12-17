import '../test/preloadLocales'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import I18nContext, { I18nProvider, LANGUAGES } from '../contexts/I18nContext'
import ErrorBoundary from '../components/shared/ErrorBoundary'
import MFASetup from '../components/auth/MFASetup'
import APITokenManager from '../components/auth/APITokenManager'
import OIDCBootstrap from '../components/auth/OIDCBootstrap'
import Setup from '../pages/auth/Setup'
import { savedLocale, translator } from './translate'

const api = vi.hoisted(() => ({
  fetchAPI: vi.fn(),
  apiTokens: { list: vi.fn(async () => []), create: vi.fn(async () => ({ token: 'once-only' })) },
  auth: {
    mfaStatus: vi.fn(async () => ({ mfa_enabled: true })),
    recoveryStatus: vi.fn(async () => ({ remaining: 1 })),
    regenerateCodes: vi.fn(async () => ({ recovery_codes: ['example-one', 'example-two'] })),
  },
}))
vi.mock('../api', () => api)
vi.mock('../LicenseContext', () => ({ useLicense: () => ({ hasFeature: () => false }) }))
vi.mock('../permissions', () => ({ refreshPermissions: async () => ({}), getCurrentUser: () => ({ role: 'operator' }) }))

afterEach(() => {
  cleanup()
  localStorage.removeItem('odin-locale')
  history.replaceState(null, '', '/')
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

for (const locale of ['de', 'ja'] as const) {
  const t = translator(locale)
  it(`starts setup in the browser language without an account in ${locale}`, async () => {
    vi.spyOn(navigator, 'language', 'get').mockReturnValue(locale === 'de' ? 'de-DE' : 'ja-JP')
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ has_users: false })))
    render(<I18nProvider localOnly><MemoryRouter><Setup /></MemoryRouter></I18nProvider>)
    expect(screen.getByText(t('setup.welcome'))).toBeVisible()
    expect(screen.getByText(t('wizard.welcome'))).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: t('wizard.start') }))
    fireEvent.click(screen.getByRole('button', { name: t('wizard.create') }))
    expect(await screen.findByText(t('wizard.username'))).toBeVisible()
    expect(api.fetchAPI).not.toHaveBeenCalled()
  })

  it(`uses the saved language for the isolated SSO callback in ${locale}`, async () => {
    localStorage.setItem('odin-locale', locale)
    history.replaceState(null, '', '/login?error=roster_import_required')
    const request = vi.fn()
    vi.stubGlobal('fetch', request)
    render(<OIDCBootstrap>App</OIDCBootstrap>)
    expect(await screen.findByRole('alert')).toHaveTextContent(t('access.roster'))
    expect(screen.getByRole('link', { name: t('access.back') })).toHaveAttribute('href', '/login')
    expect(api.fetchAPI).not.toHaveBeenCalled()
    expect(request).not.toHaveBeenCalled()
  })

  it(`warns before invalidating MFA codes and preserves issued codes in ${locale}`, async () => {
    localStorage.setItem('odin-locale', locale)
    render(<I18nProvider localOnly><MFASetup /></I18nProvider>)
    expect(await screen.findByText(t('access.remaining', { count: 1 }))).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: t('access.regenerate') }))
    expect(screen.getByText(t('access.invalidate'))).toBeVisible()
    fireEvent.change(screen.getByLabelText(t('access.replace')), { target: { value: '123456' } })
    fireEvent.click(screen.getByRole('button', { name: t('access.new_codes') }))
    const dialog = await screen.findByRole('dialog', { name: t('codes.save') })
    expect(dialog).toHaveTextContent(t('codes.warning'))
    expect(dialog).toHaveTextContent('example-one')
    expect(dialog).toHaveTextContent('example-two')
    fireEvent.click(screen.getByRole('button', { name: t('codes.saved') }))
    expect(screen.getByText(t('access.remaining', { count: 2 }))).toBeVisible()
  })

  it(`shows an API token once and submits the original scope in ${locale}`, async () => {
    localStorage.setItem('odin-locale', locale)
    render(<I18nProvider localOnly><APITokenManager /></I18nProvider>)
    fireEvent.click(await screen.findByRole('button', { name: t('apiToken.new') }))
    fireEvent.change(screen.getByLabelText(t('apiToken.name')), { target: { value: 'Studio' } })
    fireEvent.click(screen.getByRole('button', { name: t('apiToken.read_jobs') }))
    fireEvent.click(screen.getByRole('button', { name: t('apiToken.create') }))
    expect(await screen.findByText(t('apiToken.once'))).toBeVisible()
    expect(api.apiTokens.create).toHaveBeenCalledWith({ name: 'Studio', scopes: ['read:jobs'], expires_days: null })
    expect(screen.getByText('once-only')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: t('frame.dismiss') }))
    expect(screen.queryByText('once-only')).toBeNull()
  })
}

it('prefers a saved locale over the browser and falls back for unsupported languages', () => {
  vi.spyOn(navigator, 'language', 'get').mockReturnValue('fr-CA')
  expect(savedLocale()).toBe('en')
  localStorage.setItem('odin-locale', 'ja')
  expect(savedLocale()).toBe('ja')
})

function Crash(): never { throw new Error('Example error') }

it('renders the error screen without a language provider', () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  render(<ErrorBoundary><Crash /></ErrorBoundary>)
  expect(screen.getByRole('heading', { name: 'Something went wrong' })).toBeVisible()
  expect(screen.getByRole('button', { name: 'Reload' })).toBeEnabled()
})

it('keeps the English fallback usable if translation itself throws', () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  const t = Object.assign(() => { throw new Error('Missing catalogue') }, { locale: 'de' as const })
  render(<I18nContext.Provider value={{ t, locale: 'de', setLocale: async () => {}, LANGUAGES }}>
    <ErrorBoundary><Crash /></ErrorBoundary>
  </I18nContext.Provider>)
  fireEvent.click(screen.getByRole('button', { name: 'Show stack trace' }))
  expect(screen.getByRole('button', { name: 'Hide stack trace' })).toBeVisible()
  expect(screen.getByRole('button', { name: 'Download Diagnostics' })).toBeEnabled()
})

it.each(['en', 'de', 'ja'] as const)('continues setup after creating the first admin in %s', async locale => {
  const t = translator(locale)
  localStorage.setItem('odin-locale', locale)
  const request = vi.fn(async (url: string, _options?: RequestInit) => {
    if (url === '/api/settings/language') {
      if (locale === 'ja') throw new Error('Offline')
      return new Promise<Response>(() => {})
    }
    return Response.json(url === '/api/setup/status' ? { has_users: false } : { access_token: 'example' })
  })
  vi.stubGlobal('fetch', request)
  render(<I18nProvider beforeSignIn><MemoryRouter><Setup /></MemoryRouter></I18nProvider>)
  fireEvent.click(screen.getByRole('button', { name: t('wizard.start') }))
  const change = (hint: string, value: string) => fireEvent.change(screen.getByPlaceholderText(hint), { target: { value } })
  change('admin', 'admin')
  change('you@example.com', 'admin@example.test')
  change(t('wizard.hint'), 'SetupTest123!')
  change(t('wizard.repeat'), 'SetupTest123!')
  fireEvent.click(screen.getByRole('button', { name: t('wizard.create') }))
  expect(await screen.findByRole('heading', { name: t('wizard.tier') })).toBeVisible()
  const saves = request.mock.calls.filter(([url]) => url === '/api/settings/language')
  expect(saves).toHaveLength(locale === 'en' ? 0 : 1)
  if (locale !== 'en') expect(saves[0][1]).toMatchObject({ method: 'PUT', body: JSON.stringify({ language: locale }) })
})
