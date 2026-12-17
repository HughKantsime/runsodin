import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import { useState, useEffect, useRef, type ChangeEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import type { User } from '../../types/user'
import { FileText, Key, Download, Sparkles, RefreshCw } from 'lucide-react'
import { license as licenseApi, downloadBlob } from '../../api'
import { licenseRefresh, type LicenseWithRefresh, type RefreshResult } from '../../api/licenseRefresh'
import { LICENSE_REFRESH_EVENT } from '../../api/licenseEvents'
import { Button, Card, Input } from '../ui'
import LicenseSelection from './LicenseSelection'
import LicenseRenewalBanner, { renewalBannerState, formatLicenseDate } from './LicenseRenewalBanner'

function titleCase(value: string): string {
  return value ? value.charAt(0).toUpperCase() + value.slice(1) : value
}

/** The portal's answer to "Refresh license", in plain words. */
function refreshSummary(data: RefreshResult, t: Translate, formatLocale?: string): string {
  switch (data.refresh_status) {
    case 'renewed':
      if (!data.valid) return t('license.license_refreshed_this_license_has_already_ended')
      return data.expires_at
        ? t('license.license_refreshed_value_is_active_until_value1', { value: titleCase(data.tier), value1: formatLicenseDate(data.expires_at, formatLocale) })
        : t('license.license_refreshed_value_is_active', { value: titleCase(data.tier) })
    case 'not_renewed_yet':
      return t('license.the_license_portal_does_not_show_a')
    case 'canceled':
      return t('license.the_license_portal_reports_that_your_subscription')
    case 'not_entitled':
      return t('license.the_license_portal_reports_that_this_license')
    default:
      return t('license.license_refreshed')
  }
}

export default function LicenseTab() {
  const { t, formatLocale } = useTranslation()
  const queryClient = useQueryClient()
  const { data: principal } = useQuery<User | null>({ queryKey: ['auth', 'me'], enabled: false })
  const audience = (user: User | null | undefined) => user?.role === 'admin' && Number.isInteger(user.id) && user.id > 0 ? JSON.stringify([user.id, user.role, user.group_id ?? null]) : null
  const currentAudience = audience(principal)
  // Refresh and the portal's last answer are platform-level: the server allows them to an
  // administrator with no organization (superadmin) only.
  const isSuperadmin = Boolean(currentAudience) && (principal?.group_id ?? null) === null
  const generation = useRef(0)
  const [installation, setInstallation] = useState<{ audience: string; id: string; device: string | null; error?: string | null } | null>(null)
  const [idBusy, setIdBusy] = useState(false)
  const [idMessage, setIdMessage] = useState<string | null>(null)
  useEffect(() => {
    generation.current += 1
    setInstallation(null)
    setIdBusy(false)
    setIdMessage(null)
    return () => { generation.current += 1 }
  }, [currentAudience])
  const stillCurrent = (owner: string, stamp: number) => generation.current === stamp && audience(queryClient.getQueryData<User | null>(['auth', 'me'])) === owner
  const showInstallId = async () => {
    const owner = audience(queryClient.getQueryData<User | null>(['auth', 'me']))
    if (!owner || owner !== currentAudience || idBusy) return
    const stamp = generation.current
    setIdBusy(true)
    setIdMessage(null)
    try {
      const data = await licenseApi.getInstallationId()
      if (stillCurrent(owner, stamp)) {
        if (typeof data.installation_id !== 'string' || !data.installation_id) throw new Error('Invalid identity response')
        setInstallation({ audience: owner, id: data.installation_id, device: typeof data.device_fingerprint === 'string' ? data.device_fingerprint : null, error: data.license_error })
      }
    } catch {
      if (stillCurrent(owner, stamp)) setIdMessage(t('license.could_not_load_installation_id_try_again'))
    } finally {
      if (stillCurrent(owner, stamp)) setIdBusy(false)
    }
  }
  const [licenseInfo, setLicenseInfo] = useState<LicenseWithRefresh | null>(null)
  const [uploading, setUploading] = useState(false)
  const [activating, setActivating] = useState(false)
  const [requestBound, setRequestBound] = useState(false)
  const [licenseKey, setLicenseKey] = useState('')
  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [refreshResult, setRefreshResult] = useState<{ type: 'success' | 'error'; text: string } | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    loadLicense()
  }, [isSuperadmin])

  const loadSeq = useRef(0)
  const loadLicense = async () => {
    const seq = ++loadSeq.current
    try {
      const data = await licenseApi.get()
      // The portal's last answer is billing state, so it is not on the public license
      // answer; a superadmin reads it separately. Anyone else sees the expiry window only.
      let last_refresh = null
      if (isSuperadmin && data?.license_sha256) {
        try {
          const answer = await licenseRefresh.lastRefresh()
          // A replacement between these reads must not attach another file's billing state.
          if (answer.license_sha256 === data.license_sha256) last_refresh = answer.last_refresh
        } catch { last_refresh = null }
      }
      if (seq !== loadSeq.current) return  // A newer load started (for example once the user resolved).
      setLicenseInfo({ ...data, last_refresh })
    } catch (e) { console.error('Failed to fetch license:', e) }
  }

  const handleRefresh = async () => {
    if (refreshing) return
    setRefreshing(true)
    setRefreshResult(null)
    try {
      const data = await licenseRefresh.reactivate()
      setRefreshResult({ type: 'success', text: refreshSummary(data, t, formatLocale) })
      window.dispatchEvent(new Event(LICENSE_REFRESH_EVENT))
      await loadLicense()
    } catch (err) {
      const reason = err instanceof Error ? err.message : t('common.unknown_error')
      if (/^Could not reach/i.test(reason)) {
        const keepsWorking = licenseInfo?.valid === true && licenseInfo.expires_at
          ? t('license.your_license_keeps_working_until_date', { date: formatLicenseDate(licenseInfo.expires_at, formatLocale) }) : ''
        setRefreshResult({ type: 'error', text: t('license.could_not_reach_the_license_portal_try', { keepsWorking }) })
      } else {
        setRefreshResult({ type: 'error', text: t('license.refresh_failed_reason', { reason }) })
      }
    } finally {
      setRefreshing(false)
    }
  }

  const handleActivate = async () => {
    if (!licenseKey.trim()) return
    setActivating(true)
    setMessage(null)
    try {
      const data = await licenseApi.activate(licenseKey.trim(), requestBound ? 'device-v1' : undefined)
      setMessage({ type: 'success', text: t('license.license_activated_tier_tier', { tier: data.tier }) })
      setLicenseKey('')
      setInstallation(null)
      loadLicense()
    } catch (err) {
      setMessage({ type: 'error', text: t('license.activation_failed_message', { message: err instanceof Error ? err.message : t('common.unknown_error') }) })
    } finally {
      setActivating(false)
    }
  }

  const handleUpload = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    setUploading(true)
    setMessage(null)
    try {
      const data = await licenseApi.upload(file)
      setMessage({ type: 'success', text: t('license.license_activated_tier_tier', { tier: data.tier }) })
      loadLicense()
    } catch (err) {
      setMessage({ type: 'error', text: t('license.upload_failed_message', { message: err instanceof Error ? err.message : t('common.unknown_error') }) })
    } finally {
      setUploading(false)
      if (fileInputRef.current) fileInputRef.current.value = ''
    }
  }

  const handleRemove = async () => {
    if (!confirm(t('license.remove_license_and_revert_to_community_tier'))) return
    try {
      await licenseApi.remove()
      setMessage({ type: 'success', text: t('license.license_removed_reverted_to_community_tier') })
      loadLicense()
    } catch (err) {
      setMessage({ type: 'error', text: t('license.failed_to_remove_license') })
    }
  }

  const [trialEmail, setTrialEmail] = useState('')
  const [trialBusy, setTrialBusy] = useState<'online' | 'offline' | null>(null)
  const [trialResult, setTrialResult] = useState<{ sentTo?: string; code?: string; minutes?: number; error?: string; installationId?: string; device?: string } | null>(null)
  const requestTrial = async (offline: boolean) => {
    const email = trialEmail.trim()
    if (!email || trialBusy) return
    setTrialBusy(offline ? 'offline' : 'online')
    setTrialResult(null)
    try {
      const data = await licenseApi.requestTrial(email, offline)
      const identity = { installationId: data.installation_id, device: data.device_fingerprint }
      setTrialResult(offline ? { code: data.request_code, minutes: data.expires_in_minutes, ...identity } : { sentTo: email, ...identity })
    } catch (err) {
      setTrialResult({ error: err instanceof Error ? err.message : t('license.trial_request_failed') })
    } finally {
      setTrialBusy(null)
    }
  }

  const [challengeCode, setChallengeCode] = useState('')
  const [exporting, setExporting] = useState<'activation' | 'unactivation' | null>(null)

  const saveJson = (data: unknown, filename: string) => {
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
  }

  const handleExportActivationRequest = async () => {
    if (!licenseKey.trim() || !challengeCode.trim()) return
    setExporting('activation')
    setMessage(null)
    try {
      const data = await licenseApi.getActivationRequest(licenseKey.trim(), challengeCode.trim(), requestBound ? 'device-v1' : undefined)
      saveJson(data, 'odin-activation-request.json')
      setMessage({ type: 'success', text: t('license.activation_request_downloaded_upload_it_on_the') })
    } catch (err) {
      setMessage({ type: 'error', text: t('license.failed_to_export_activation_request_message', { message: err instanceof Error ? err.message : t('common.unknown_error') }) })
    } finally {
      setExporting(null)
    }
  }

  const handleExportUnactivationRequest = async () => {
    if (!challengeCode.trim()) return
    if (!confirm(t('license.generating_the_unactivation_request_removes_the_license'))) return
    setExporting('unactivation')
    setMessage(null)
    try {
      const data = await licenseApi.getUnactivationRequest(challengeCode.trim())
      saveJson(data, 'odin-unactivation-request.json')
      setMessage({ type: 'success', text: t('license.unactivation_request_downloaded_and_the_license_was') })
      loadLicense()
    } catch (err) {
      setMessage({ type: 'error', text: t('license.failed_to_export_unactivation_request_message', { message: err instanceof Error ? err.message : t('common.unknown_error') }) })
    } finally {
      setExporting(null)
    }
  }

  const copyInstallId = async () => {
    const owner = audience(queryClient.getQueryData<User | null>(['auth', 'me']))
    if (!owner || owner !== currentAudience || installation?.audience !== owner || idBusy) return
    const stamp = generation.current
    setIdBusy(true)
    setIdMessage(null)
    try {
      if (!navigator.clipboard?.writeText) throw new Error('Clipboard unavailable')
      await navigator.clipboard.writeText(installation.id)
      if (stillCurrent(owner, stamp)) setIdMessage(t('license.installation_id_copied_to_clipboard'))
    } catch {
      if (stillCurrent(owner, stamp)) setIdMessage(t('license.could_not_copy_select_the_installation_id'))
    } finally {
      if (stillCurrent(owner, stamp)) setIdBusy(false)
    }
  }

  const tier = licenseInfo?.tier || 'community'
  const trialActive = licenseInfo?.trial === true && licenseInfo.valid === true
  const trialEnded = licenseInfo?.trial === true && licenseInfo.expired === true
  const trialDaysLeft = licenseInfo?.trial_days_left ?? 0
  const managedExternally = licenseInfo?.managed_externally === true
  const tierColors: Record<string, string> = {
    community: 'text-[var(--brand-text-secondary)]',
    pro: 'text-[var(--brand-primary)]',
    education: 'text-blue-400',
    enterprise: 'text-purple-400',
  }

  // "Refresh license": administrators, a signed non-trial license installed (also
  // once it has ended, so a restored entitlement can be picked up), not read-only.
  const canRefresh = isSuperadmin && !managedExternally && licenseInfo?.trial !== true && Boolean(licenseInfo?.license_sha256)
  const nowMs = Date.now()
  // Only a superadmin can act on the banner (Refresh license), so only a superadmin sees it.
  const bannerState = isSuperadmin ? renewalBannerState(licenseInfo, nowMs) : null
  const [beforePortal, afterPortal] = t('license.offline_paste_this_code_on_link_within', { link: '{link}', minutes: trialResult?.minutes ?? 15 }).split('{link}')
  const refreshButton = (
    <Button variant="secondary" icon={RefreshCw} loading={refreshing} disabled={refreshing} onClick={handleRefresh}>
      {t('license.refresh_license')}
    </Button>
  )

  return (
    <div className={t.locale === 'en' ? 'space-y-6' : 'space-y-6 [overflow-wrap:anywhere] [&_button]:max-w-full [&_button]:whitespace-normal'}>
      <Card padding="lg">
        {licenseInfo && !licenseInfo.trial && (licenseInfo.valid || licenseInfo.device_bound) && <p role="status">{licenseInfo.device_bound ? t('license.device_bound_license') : t('license.legacy_license')}</p>}
        <p className="text-sm text-[var(--brand-text-secondary)]">{t('license.preserve_the_installation_id_and_odin_device')}</p>
        <div className="flex items-center gap-2 mb-4">
          <FileText size={18} className="text-[var(--brand-primary)]" />
          <h3 className="font-semibold" style={{ color: 'var(--brand-text-primary)' }}>{t('license.current_license')}</h3>
        </div>
        {bannerState && (
          <LicenseRenewalBanner license={licenseInfo} nowMs={nowMs} actions={canRefresh ? refreshButton : null} />
        )}
        {(trialActive || trialEnded) && (
          <div
            role="status"
            data-testid="license-trial-status"
            className={`mb-4 flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm ${trialActive ? 'border-[var(--brand-primary)]/40 bg-[var(--brand-primary)]/10' : 'border-amber-500/40 bg-amber-500/10'}`}
          >
            <div>
              <p className="font-semibold text-[var(--brand-text-primary)]">
                {trialActive ? t('license.pro_trial_count_day_left_pro_trial', { count: trialDaysLeft }) : t('license.trial_ended')}
              </p>
              <p className="text-xs text-[var(--brand-text-secondary)]">
                {trialActive
                  ? t('license.all_pro_features_are_on_until_the')
                  : t('license.pro_features_no_longer_accept_new_or')}
              </p>
            </div>
            <a
              href="https://runsodin.com/pricing"
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs font-medium text-[var(--brand-primary)] underline"
            >
              {t('license.buy_a_license')}
            </a>
          </div>
        )}
        <div className="grid grid-cols-2 gap-4 text-sm">
          <div>
            <span className="text-[var(--brand-text-muted)]">{t('general.tier')}</span>
            <span className={`ml-2 font-semibold capitalize ${tierColors[tier] || 'text-[var(--brand-text-secondary)]'}`}>{tier}</span>
          </div>
          <div>
            <span className="text-[var(--brand-text-muted)]">{t('license.license')}</span>
            <span className="ml-2 text-[var(--brand-text-primary)]">{t('license.bsl_1_1_converts_to_apache_2')}</span>
          </div>
          {licenseInfo?.expires_at && (
            <div>
              <span className="text-[var(--brand-text-muted)]">{t('license.expires')}</span>
              <span className="ml-2 text-[var(--brand-text-primary)]">{licenseInfo.expires_at}</span>
            </div>
          )}
          <div>
            <span className="text-[var(--brand-text-muted)]">{t('license.max_printers')}</span>
            <span className="ml-2 text-[var(--brand-text-primary)]">{licenseInfo?.max_printers === null ? t('general.unlimited') : (licenseInfo?.max_printers ?? 5)}</span>
          </div>
          <div>
            <span className="text-[var(--brand-text-muted)]">{t('license.max_users')}</span>
            <span className="ml-2 text-[var(--brand-text-primary)]">{licenseInfo?.max_users === null ? t('general.unlimited') : (licenseInfo?.max_users ?? 1)}</span>
          </div>
        </div>

        {canRefresh && (
          <div className="mt-4 pt-4 border-t border-[var(--brand-card-border)]">
            {!bannerState && refreshButton}
            <p className="mt-2 text-xs text-[var(--brand-text-secondary)]">
              {t('license.contacts_the_o_d_i_n_license')}
            </p>
            {refreshResult && (
              <div
                role={refreshResult.type === 'error' ? 'alert' : 'status'}
                data-testid="license-refresh-result"
                className={`mt-3 text-sm px-3 py-2 rounded-md ${refreshResult.type === 'success' ? 'bg-green-900/30 text-green-400' : 'bg-red-900/30 text-red-400'}`}
              >
                {refreshResult.text}
              </div>
            )}
          </div>
        )}

        {installation?.audience === currentAudience && installation?.error && <p role="alert">{installation.error}</p>}
        {currentAudience && (
          <div className="mt-4 pt-4 border-t border-[var(--brand-card-border)]">
            <span className="text-[var(--brand-text-muted)] text-sm">{t('license.installation_id')}</span>
            <div className={t.locale === 'en' ? 'flex items-center gap-2 mt-1' : 'flex flex-wrap items-center gap-2 mt-1'}>
              <code className="text-xs text-[var(--brand-text-secondary)] bg-[var(--brand-card-bg)] px-2 py-1 rounded font-mono flex-1 select-all">{installation?.audience === currentAudience ? installation.id : ''}</code>
              <button disabled={idBusy} onClick={installation?.audience === currentAudience ? copyInstallId : showInstallId} className="text-xs text-[var(--brand-primary)] hover:text-[var(--brand-primary)] transition-colors px-2 py-1">{installation?.audience === currentAudience ? t('codes.copy') : t('license.show_installation_id')}</button>
            </div>
            {installation?.audience === currentAudience && installation.device && (
              <p className="mt-2 text-xs text-[var(--brand-text-muted)]" data-testid="device-key">
                {t('license.device_key')} <code className="font-mono text-[var(--brand-text-secondary)]">{installation.device}</code>
                {' '}{t('license.a_pro_trial_confirmation_email_and_page')}
              </p>
            )}
          </div>
        )}
      </Card>

      {isSuperadmin && principal?.group_id === null && licenseInfo?.fleet_lock_rollout_enabled === true && (
        <LicenseSelection audience={currentAudience} key={JSON.stringify([currentAudience, licenseInfo.license_sha256, licenseInfo.expired])} />
      )}

      {idMessage && <p role="status">{idMessage}</p>}

      {!managedExternally && licenseInfo && licenseInfo.valid !== true && licenseInfo.trial !== true && (
        <Card padding="lg">
          <div className="flex items-center gap-2 mb-3">
            <Sparkles size={18} className="text-[var(--brand-primary)]" />
            <h3 className="font-semibold" style={{ color: 'var(--brand-text-primary)' }}>{t('license.start_14_day_pro_trial')}</h3>
          </div>
          <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
            {t('license.odin_signs_the_request_with_this_installation')}
          </p>
          <div className="flex flex-wrap gap-2">
            <Input aria-label={t('license.trial_email')} type="email" value={trialEmail} onChange={e => setTrialEmail(e.target.value)}
              placeholder="you@example.com" className={t.locale === 'en' ? 'flex-1 min-w-[14rem] bg-[var(--brand-card-bg)]' : 'flex-1 min-w-[min(100%,14rem)] bg-[var(--brand-card-bg)]'} autoComplete="email" />
            <Button variant="primary" loading={trialBusy === 'online'} disabled={!trialEmail.trim() || trialBusy !== null} onClick={() => requestTrial(false)}>
              {t('license.send_trial_request')}
            </Button>
            <Button variant="secondary" loading={trialBusy === 'offline'} disabled={!trialEmail.trim() || trialBusy !== null} onClick={() => requestTrial(true)}>
              {t('license.get_request_code')}
            </Button>
          </div>
          {trialResult?.sentTo && (
            <p role="status" className="mt-3 text-sm text-green-400">
              {t('license.check_email_for_a_confirmation_link_it', { email: trialResult.sentTo })}
            </p>
          )}
          {trialResult?.code && (
            <div className="mt-3 space-y-2">
              <p className="text-xs text-[var(--brand-text-secondary)]">
                {beforePortal}<a href="https://runsodin.com/portal/trial" target="_blank" rel="noopener noreferrer" className="text-[var(--brand-primary)] underline">runsodin.com/portal/trial</a>{afterPortal}
              </p>
              <textarea aria-label={t('license.trial_request_code')} readOnly value={trialResult.code} rows={3}
                className="w-full font-mono text-xs rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-2 text-[var(--brand-text-primary)]"
                onFocus={e => e.currentTarget.select()} />
            </div>
          )}
          {(trialResult?.sentTo || trialResult?.code) && trialResult.installationId && (
            <div data-testid="trial-identity" className="mt-3 rounded-md border border-[var(--brand-card-border)] p-3 text-xs text-[var(--brand-text-secondary)]">
              <p className="mb-1">{t('license.the_confirmation_email_and_page_show_this')}</p>
              <p>{t('license.installation_id')} <code className="font-mono text-[var(--brand-text-primary)]">{trialResult.installationId}</code></p>
              <p>{t('license.device_key')} <code className="font-mono text-[var(--brand-text-primary)]">{trialResult.device}</code></p>
              <p className="mt-1 font-medium text-[var(--brand-text-primary)]">{t('license.only_confirm_if_this_matches_settings_license')}</p>
            </div>
          )}
          {trialResult?.error && (
            <p role="alert" className="mt-3 text-sm text-red-400">{t('license.trial_request_failed_message', { message: trialResult.error })}</p>
          )}
        </Card>
      )}

      {managedExternally ? (
        <Card padding="lg">
          <div className="flex items-center gap-2 mb-3">
            <Key size={18} className="text-blue-400" />
            <h3 className="font-semibold" style={{ color: 'var(--brand-text-primary)' }}>{t('license.externally_managed_license')}</h3>
          </div>
          <p className="text-sm text-[var(--brand-text-secondary)]">
            {t('license.this_deployment_mounts_its_signed_license_read')}
          </p>
        </Card>
      ) : <Card padding="lg">
        <div className="flex items-center gap-2 mb-4">
          <Key size={18} className="text-[var(--brand-primary)]" />
          <h3 className="font-semibold" style={{ color: 'var(--brand-text-primary)' }}>{t('license.activate_license')}</h3>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          {t('license.enter_your_license_key_to_activate_online')}
        </p>
        <p className="text-sm">{t('license.to_convert_an_existing_purchase_to_device')}</p>
        <label className="block text-sm mb-3"><input type="checkbox" checked={requestBound} onChange={e => setRequestBound(e.target.checked)} /> {t('license.request_device_bound_activation_device_binding_is')}</label>

        <div className={t.locale === 'en' ? 'flex gap-2' : 'flex flex-wrap gap-2'}>
          <Input aria-label={t('license.license_key')}
            type="text"
            value={licenseKey}
            onChange={e => setLicenseKey(e.target.value)}
            placeholder="ODIN-XXXX-XXXX-XXXX"
            className="flex-1 bg-[var(--brand-card-bg)]"
            onKeyDown={e => e.key === 'Enter' && handleActivate()}
          />
          <Button
            variant="primary"
            loading={activating}
            disabled={!licenseKey.trim()}
            onClick={() => handleActivate()}
          >
            {t('spools.activate')}
          </Button>
        </div>

        <div className="mt-4 rounded-md border border-[var(--brand-card-border)] p-3">
          <h4 className="text-sm font-medium text-[var(--brand-text-primary)] mb-1">{t('license.offline_air_gapped_activation')}</h4>
          <p className="text-xs text-[var(--brand-text-secondary)] mb-3">
            {t('license.on_a_machine_with_internet_access_open')}
          </p>
          <div className="flex flex-wrap gap-2 items-center">
            <Input
              type="text"
              aria-label={t('license.challenge_code')}
              value={challengeCode}
              onChange={e => setChallengeCode(e.target.value)}
              placeholder={t('license.challenge_code_from_the_license_portal')}
              className={t.locale === 'en' ? 'flex-1 min-w-[12rem] bg-[var(--brand-card-bg)]' : 'flex-1 min-w-[min(100%,12rem)] bg-[var(--brand-card-bg)]'}
              spellCheck={false}
              autoComplete="off"
            />
            <Button
              variant="secondary"
              icon={Download}
              loading={exporting === 'activation'}
              disabled={!licenseKey.trim() || !challengeCode.trim() || exporting !== null}
              onClick={handleExportActivationRequest}
            >
              {t('license.download_activation_request')}
            </Button>
            {licenseInfo?.valid === true && (
              <Button
                variant="secondary"
                icon={Download}
                loading={exporting === 'unactivation'}
                disabled={!challengeCode.trim() || exporting !== null}
                onClick={handleExportUnactivationRequest}
              >
                {t('license.download_unactivation_request')}
              </Button>
            )}
          </div>
        </div>

        <div className="relative my-5">
          <div className="absolute inset-0 flex items-center">
            <div className="w-full border-t border-[var(--brand-card-border)]" />
          </div>
          <div className="relative flex justify-center text-xs">
            <span className="px-3 text-[var(--brand-text-muted)]" style={{ backgroundColor: 'var(--brand-card-bg)' }}>{t('license.or_upload_license_file')}</span>
          </div>
        </div>

        <div className="flex gap-3">
          <label className="flex-1">
            <input
              ref={fileInputRef}
              type="file"
              accept=".license"
              onChange={handleUpload}
              className="hidden"
            />
            <div className={`w-full px-4 py-3 rounded-md border-2 border-dashed text-center cursor-pointer transition-colors text-sm ${uploading ? 'border-[var(--brand-card-border)] text-[var(--brand-text-muted)]' : 'border-[var(--brand-card-border)] text-[var(--brand-text-secondary)] hover:border-[var(--brand-primary)] hover:text-[var(--brand-primary)]'}`}>
              {uploading ? t('upload.uploading') : t('license.click_to_select_license_file')}
            </div>
          </label>
        </div>
        {tier !== 'community' && (
          <button
            onClick={handleRemove}
            className="mt-3 text-xs text-red-400 hover:text-red-300 transition-colors"
          >
            {t('license.remove_license_revert_to_community')}
          </button>
        )}
        {message && (
          <div role={message.type === 'error' ? 'alert' : 'status'} className={`mt-3 text-sm px-3 py-2 rounded-md ${message.type === 'success' ? 'bg-green-900/30 text-green-400' : 'bg-red-900/30 text-red-400'}`}>
            {message.text}
          </div>
        )}
      </Card>}
    </div>
  )
}
