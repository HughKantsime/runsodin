import '../../test/preloadLocales'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { I18nProvider } from '../../contexts/I18nContext'
import { translator } from '../../i18n/translate'
import LicenseTab from './LicenseTab'

const lastRefresh = vi.hoisted(() => vi.fn())
vi.mock('../../api/licenseRefresh', () => ({ licenseRefresh: { lastRefresh } }))
const api = vi.hoisted(() => ({ get: vi.fn(), remove: vi.fn() }))
vi.mock('../../api', () => ({ fetchAPI: async () => ({ language: localStorage.getItem('odin-locale') }), license: api }))

beforeEach(() => {
  lastRefresh.mockReset().mockResolvedValue({ license_sha256: 'same', last_refresh: null })
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  localStorage.removeItem('odin-locale')
})

for (const locale of ['de', 'ja'] as const) {
  const t = translator(locale)
  function show(valid: boolean, trial = true) {
    const client = new QueryClient()
    client.setQueryData(['auth', 'me'], { id: 1, role: 'admin', group_id: null })
    localStorage.setItem('odin-locale', locale)
    api.get.mockResolvedValue({ tier: valid ? 'pro' : 'community', trial, valid, expired: !valid, trial_days_left: valid ? 1 : 0, license_sha256: 'same', tier_name: 'Pro' })
    render(<QueryClientProvider client={client}><I18nProvider><LicenseTab /></I18nProvider></QueryClientProvider>)
  }

  it.each([true, false])(`distinguishes future and past stops for a cancelled subscription in ${locale} (valid %s)`, async valid => {
    const expires_at = valid ? '2099-08-24' : '2001-08-24'
    lastRefresh.mockResolvedValue({
      license_sha256: 'same', last_refresh: { status: 'canceled', at: '2000-01-01T00:00:00Z', expires_at },
    })
    show(valid, false)
    const banner = await screen.findByTestId('license-renewal-banner')
    const date = new Date(expires_at).toLocaleDateString(locale, { year: 'numeric', month: 'long', day: 'numeric', timeZone: 'UTC' })
    const values = { tier: 'Pro', date }
    const sentence = valid ? t('licenseRenewalBanner.tier_features_stop_on_date', values) : t('licenseRenewalBanner.tier_features_stopped_on_date', values)
    expect(banner).toHaveTextContent(sentence.trim())
    expect(banner).toHaveTextContent(locale === 'de' ? 'Es wird nichts gelöscht.' : '削除されるものはありません。')
    expect(screen.getByRole('button', { name: t('license.refresh_license') })).toBeVisible()
  })

  it(`explains the expired trial in ${locale} and keeps the purchase address`, async () => {
    show(false)
    const status = await screen.findByTestId('license-trial-status')
    expect(status).toHaveTextContent(locale === 'de' ? 'Testphase beendet' : '試用期間が終了しました')
    expect(status).toHaveTextContent(t('license.pro_features_no_longer_accept_new_or'))
    expect(screen.queryByTestId('license-renewal-banner')).toBeNull()
    expect(screen.getByRole('link', { name: t('license.buy_a_license') })).toHaveAttribute('href', 'https://runsodin.com/pricing')
  })

  it(`shows the valid trial and confirms removal in ${locale}`, async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    show(true)
    const status = await screen.findByTestId('license-trial-status')
    expect(status).toHaveTextContent(locale === 'de' ? 'Pro-Testphase – noch 1 Tag' : 'Pro 試用期間 — 残り1日')
    expect(status).toHaveTextContent(t('license.all_pro_features_are_on_until_the'))
    expect(screen.queryByTestId('license-renewal-banner')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: t('license.remove_license_revert_to_community') }))
    expect(confirm).toHaveBeenCalledWith(t('license.remove_license_and_revert_to_community_tier'))
    expect(api.remove).not.toHaveBeenCalled()
  })
}
