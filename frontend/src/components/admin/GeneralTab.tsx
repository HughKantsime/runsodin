import { english } from '../../i18n/translate'
import { DeliveryCount, spoolmanPhoneQuery } from '../inventory/SpoolmanDeliveries'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import ConfirmModal from '../shared/ConfirmModal'
import type { Printer } from '../../types/printer'
import type { AppConfig } from '../../api/system'
import EnergyTariffSetting from './EnergyTariffSetting'
import MqttBrokerSettings from './MqttBrokerSettings'
import DisplayCurrencySetting from './DisplayCurrencySetting'
import InvoiceTaxSetting from './InvoiceTaxSetting'
import ThemeSettings from './ThemeSettings'
import RemoteAccessStatus from './RemoteAccessStatus'
import { getCurrentUser } from '../../permissions'
import { useTranslation } from '../../contexts/I18nContext'
import { useState, useEffect } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Save, RefreshCw, Database, Clock, Plug, CheckCircle, XCircle, Settings as SettingsIcon, Zap, Wifi, ExternalLink } from 'lucide-react'
import toast from 'react-hot-toast'
import { config as configApi, pricingConfig, fetchAPI, users as usersApi, type StatsData } from '../../api'
import { useLicense } from '../../LicenseContext'
import { getApprovalSetting, setApprovalSetting } from '../../api'
import { getEducationMode, setEducationMode } from '../../api'
import { Button, Input, Switch } from '../ui'
import FarmTimeZoneSetting from './FarmTimeZoneSetting'
import PowerCircuits from './PowerCircuits'
import AttendedHoursSetting from './AttendedHoursSetting'
import { browserTimeZone, timeZoneChoices } from '../../utils/farmTime'

function ApprovalToggle() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { data: setting, isLoading } = useQuery({
    queryKey: ["approval-setting"],
    queryFn: getApprovalSetting,
  })

  const toggleMutation = useMutation({
    mutationFn: (enabled: boolean) => setApprovalSetting(enabled),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["approval-setting"] }),
    onError: (err: any) => toast.error(t('general.toggle_approval_failed_error', { error: err?.message || t('common.unknown_error') })),
  })

  const enabled = setting?.require_job_approval || false

  return (
    <label className="flex items-center gap-3 cursor-pointer">
      <button
        type="button"
        role="switch"
        aria-checked={enabled}
        onClick={() => !isLoading && toggleMutation.mutate(!enabled)}
        className={`relative shrink-0 w-11 h-6 rounded-full transition-colors ${
          enabled ? "bg-[var(--brand-primary)]" : "bg-[var(--brand-input-bg)]"
        }`}
      >
        <div className={`absolute top-0.5 w-5 h-5 rounded-full bg-white shadow transition-transform ${
          enabled ? "translate-x-[22px]" : "translate-x-0.5"
        }`} />
      </button>
      <span className="text-sm">
        {enabled ? t('general.approval_required_for_viewer_role_users') : t('general.approval_disabled_all_users_create_jobs_directly')}
      </span>
    </label>
  )
}

function EducationModeToggle() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { data, isLoading } = useQuery({
    queryKey: ["education-mode"],
    queryFn: getEducationMode,
  })

  const toggleMutation = useMutation({
    mutationFn: (enabled: boolean) => setEducationMode(enabled),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["education-mode"] })
    },
    onError: (err: any) => toast.error(t('general.toggle_education_mode_failed_error', { error: err?.message || t('common.unknown_error') })),
  })

  const enabled = data?.enabled || false

  return (
    <label className="flex items-center gap-3 cursor-pointer">
      <button
        type="button"
        role="switch"
        aria-checked={enabled}
        onClick={() => !isLoading && toggleMutation.mutate(!enabled)}
        className={`relative shrink-0 w-11 h-6 rounded-full transition-colors ${
          enabled ? "bg-blue-600" : "bg-[var(--brand-input-bg)]"
        }`}
      >
        <div className={`absolute top-0.5 w-5 h-5 rounded-full bg-white shadow transition-transform ${
          enabled ? "translate-x-[22px]" : "translate-x-0.5"
        }`} />
      </button>
      <span className="text-sm">
        {enabled ? t('general.education_mode_enabled_orders_products_hidden') : t('general.education_mode_disabled_all_features_visible')}
      </span>
    </label>
  )
}

function NetworkSection() {
  const { t } = useTranslation()
  const [hostIp, setHostIp] = useState('')
  const [detectedIp, setDetectedIp] = useState('')
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    configApi.getNetwork()
      .then(data => {
        setDetectedIp(data.detected_ip || '')
        const configuredRow = data.configured_ip
        if (configuredRow) setHostIp(configuredRow)
        else if (data.detected_ip) setHostIp(data.detected_ip)
      })
      .catch(() => {})
    fetchAPI('/admin/oidc').catch(() => {})
  }, [])

  const handleSave = async () => {
    setError('')
    setSaving(true)
    setSaved(false)
    try {
      await configApi.saveNetwork({ host_ip: hostIp })
      setSaved(true)
      setTimeout(() => setSaved(false), 3000)
    } catch (err) {
      setError(err.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
      <div className="flex items-center gap-2 md:gap-3 mb-4">
        <Wifi size={18} className="text-[var(--brand-primary)]" />
        <h2 id="settings-camera-network" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">{t('general.network_camera_streaming')}</h2>
      </div>
      <p className="text-[var(--brand-text-muted)] text-sm mb-4">
        {t('general.configure_the_host_ip_address_for_webrtc')}
      </p>
      <RemoteAccessStatus />
      <div className="space-y-4">
        <div>
          <label className="block text-sm font-medium text-[var(--brand-text-secondary)] mb-1.5">{t('general.host_ip_address')}</label>
          <div className="flex gap-2 max-sm:flex-col">
            <Input aria-label={t('general.host_ip_input')}
              type="text"
              value={hostIp}
              onChange={e => { setHostIp(e.target.value); setSaved(false) }}
              placeholder={t('general.e_g_192_168_1_100')}
              className="flex-1"
            />
            <Button
              variant="primary"
              icon={Save}
              loading={saving}
              disabled={!hostIp}
              onClick={handleSave}
            >
              {saved ? t('general.saved') : t('common.save')}
            </Button>
          </div>
          {detectedIp && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{detectedIp.startsWith('172.') ? t('general.auto_detected_ip_docker_internal_use_your', { ip: detectedIp }) : t('general.detected_ip', { ip: detectedIp })}</p>}
        </div>
        {error && (
          <div className="p-3 bg-red-900/30 border border-red-700/50 rounded-md text-sm text-red-300">
            {error}
          </div>
        )}
        <p className="text-xs text-[var(--brand-text-muted)]">
          {t('general.without_this_setting_camera_streams_may_show')}
        </p>
      </div>
    </div>
  )
}


/** One sentence for the scheduler quiet hours. Equal start and end means off. With a saved time
 *  zone the clock times are in that zone all year. Without one (saved before the zone existed, or
 *  the server defaults) the server applies them in UTC, so the sentence also gives the viewer's
 *  own clock time. */
export function quietHoursSummary(start: string, end: string, zone?: string | null, viewerZone?: string, t = english): string {
  if (!start || !end || start === end) return t('general.quiet_hours_are_off_the_scheduler_may')
  if (zone) return t('general.quiet_zone', { start, end, zone })
  const local = (hhmm: string) => {
    const [h, m] = hhmm.split(':').map(Number)
    const at = new Date(Date.UTC(2026, 0, 15, h, m))
    return at.toLocaleTimeString(t.locale === 'en' ? [] : t.locale, { hour: 'numeric', minute: '2-digit', ...(viewerZone ? { timeZone: viewerZone } : {}) })
  }
  return t('general.quiet_utc', { start, end, localStart: local(start), localEnd: local(end) })
}

export { browserTimeZone, timeZoneChoices }

function MaterialRoutingSetting({ saved }: { saved?: string }) {
  const { t } = useTranslation()
  const MATERIAL_MODES = [
    { value: 'require', label: t('general.require'), help: t('general.a_job_only_goes_to_a_printer') },
    { value: 'prefer', label: t('general.prefer'), help: t('general.printers_with_the_right_material_are_ranked') },
    { value: 'off', label: t('general.off'), help: t('general.the_scheduler_ignores_material_and_scores_colour') },
  ]
  const queryClient = useQueryClient()
  const [mode, setMode] = useState(saved || 'require')
  useEffect(() => { if (saved) setMode(saved) }, [saved])
  const save = useMutation({
    mutationFn: (next: string) => configApi.update({ scheduler_material_mode: next }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['config'] }),
    onError: (err: any) => {
      setMode(saved || 'require')
      toast.error(t('general.save_failed_error', { error: err?.message || t('common.unknown_error') }))
    },
  })
  return (
    <div className="mt-4">
      <label htmlFor="scheduler-material-mode" className="block text-sm font-medium mb-1">{t('general.filament_routing')}</label>
      <select id="scheduler-material-mode" value={mode} disabled={save.isPending}
        className="bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded-md p-2"
        onChange={(e) => { setMode(e.target.value); save.mutate(e.target.value) }}>
        {MATERIAL_MODES.map(m => <option key={m.value} value={m.value}>{m.label}</option>)}
      </select>
      <ul className="text-xs text-[var(--brand-text-muted)] mt-2 space-y-1">
        {MATERIAL_MODES.map(m => <li key={m.value}><strong>{m.label}:</strong> {m.help}</li>)}
      </ul>
      <p className="text-xs text-[var(--brand-text-muted)] mt-2">
        {t('general.saves_automatically_a_material_that_is_not')}
      </p>
    </div>
  )
}

export default function GeneralTab() {
  const { locale, setLocale, t, LANGUAGES } = useTranslation()
  const [languageSaving, setLanguageSaving] = useState(false)
  const [languageError, setLanguageError] = useState(false)
  const principal = getCurrentUser()
  const isSuperadmin = principal?.role === 'admin' && principal?.group_id == null
  const phone = useMediaQuery(spoolmanPhoneQuery)
  const canSetReporting = isSuperadmin && !phone
  const queryClient = useQueryClient()
  const lic = useLicense()
  const canAutoPlan = lic.hasFeature('auto_planning')
  const canOrderByFinish = lic.hasFeature('attended_finish')
  const [settings, setSettings] = useState({
    spoolman_url: '',
    reporting: 'legacy' as NonNullable<AppConfig['spoolman_usage_reporting']>,
    realPrintTimes: false,
    autoPlan: false,
    offlineHours: null as string | null,
    sending: false,
    idleStart: false,
    jobOrder: 'queue' as NonNullable<AppConfig['scheduler_job_order']>,
    gapSeconds: '0',
    blackout_start: '22:30',
    blackout_end: '05:30',
    blackout_timezone: '', // '' = the window has no saved time zone and is applied in UTC
  })
  const [saved, setSaved] = useState(false)
  const [confirmSending, setConfirmSending] = useState(false)
  // Only count a complete fleet. An organisation filter can hide affected printers.
  const fleet = confirmSending && (queryClient.getQueryData<Printer[]>(['sidebar-printers', null])
    ?? queryClient.getQueryData<Printer[]>(['printers', null])
    ?? queryClient.getQueryData<Printer[]>(['printers']))
  const withoutWait = Array.isArray(fleet) ? fleet.filter(p => p.is_active && !p.wait_for_plate_clear).length : 0
  const [uiMode, setUiMode] = useState('advanced')

  const { data: statsData } = useQuery({ queryKey: ['stats'], queryFn: () => fetchAPI<StatsData>('/stats') })
  const { data: configData } = useQuery({ queryKey: ['config'], queryFn: configApi.get })
  const { data: usersData } = useQuery({ queryKey: ['users-count'], queryFn: usersApi.list, enabled: !lic.isPro })

  useEffect(() => {
    if (configData) {
      const start = configData.blackout_start || '22:30'
      const end = configData.blackout_end || '05:30'
      setSettings({
        spoolman_url: configData.spoolman_url || '',
        reporting: configData.spoolman_usage_reporting ?? 'legacy',
        realPrintTimes: configData.scheduler_real_print_times ?? false,
        autoPlan: configData.scheduler_auto_plan ?? false,
        offlineHours: configData.scheduler_skip_offline_hours ? String(configData.scheduler_skip_offline_hours) : null,
        sending: configData.auto_dispatch_enabled ?? false,
        idleStart: configData.idle_start ?? false,
        jobOrder: configData.scheduler_job_order ?? 'queue',
        gapSeconds: String(configData.auto_start_gap_seconds ?? 0),
        blackout_start: start,
        blackout_end: end,
        // A window that is on and has no saved zone keeps meaning UTC until the admin says otherwise.
        // With quiet hours off there is nothing to reinterpret, so a new window starts in this browser's zone.
        blackout_timezone: configData.blackout_timezone || (start === end ? browserTimeZone() : ''),
      })
    }
  }, [configData])

  // Fetch UI mode
  useEffect(() => {
    pricingConfig.get()
      .then(d => { if (d.ui_mode) setUiMode(d.ui_mode) }).catch(() => {})
  }, [])

  const toggleUiMode = async (mode) => {
    setUiMode(mode)
    try {
      // Send the mode alone: the server keeps every other saved setting, and a save that
      // carries pricing numbers would mark pricing as set up when nobody set it.
      await pricingConfig.update({ ui_mode: mode })
      queryClient.invalidateQueries({ queryKey: ['pricing-config'] })
    } catch (e) { console.error('Failed to save UI mode:', e) }
  }

  const saveSettings = useMutation({
    mutationFn: (data: Parameters<typeof configApi.update>[0]) => configApi.update(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['config'] })
      queryClient.invalidateQueries({ queryKey: ['stats'] })
      queryClient.invalidateQueries({ queryKey: ['spoolman-deliveries'] })
      setSaved(true)
      setTimeout(() => setSaved(false), 3000)
    },
    // v1.8.8 audit: don't let server-side validation errors vanish
    // into "nothing happened" from the operator's POV.
    onError: (err: any) => toast.error(t('general.save_failed_error', { error: err?.message || t('common.unknown_error') })),
  })

  const dropFolders = useMutation({
    mutationFn: (enabled: boolean) => configApi.update({ drop_folders: enabled }),
    retry: false,
    onSuccess: (_, enabled) => {
      queryClient.setQueryData<AppConfig>(['config'], old => ({ ...old, drop_folders: enabled }))
    },
  })

  const drying = useMutation({
    mutationFn: (enabled: boolean) => configApi.update({ allow_ams_drying_start: enabled }),
    retry: false,
    onSuccess: (_, enabled) => {
      queryClient.setQueryData<AppConfig>(['config'], old => ({ ...old, allow_ams_drying_start: enabled }))
      queryClient.invalidateQueries({ queryKey: ['ams-current'] })
    },
  })

  const testSpoolman = useMutation({
    mutationFn: () => configApi.testSpoolman(),
    onError: (err: any) => toast.error(t('general.spoolman_test_failed_error', { error: err?.message || t('common.unknown_error') })),
  })

  // SPOOLMAN_URL in the server environment overrides the saved URL; the server refuses to change it.
  const spoolmanFromEnv = configData?.spoolman_url_from_env === true
  // The saved farm time zone, when there is one: what a quiet-hours window with no zone is offered.
  const farmZone = (configData?.farm_timezone as string | null | undefined) || ''
  const gap = Number(settings.gapSeconds)
  const readableGap = settings.gapSeconds !== '' && Number.isInteger(gap) && gap >= 0 && gap <= 1800
  // The field is disabled while sending is off: a half-typed value there must not block Save.
  const validGap = readableGap || !settings.sending
  const hours = settings.offlineHours === null ? 0 : Number(settings.offlineHours)
  const validHours = settings.offlineHours === null || (Number.isInteger(hours) && hours >= 1 && hours <= 720)
  const handleSave = (confirmed = false) => {
    if (!validGap || !validHours) return
    if (settings.sending && !configData?.auto_dispatch_enabled && !confirmed) {
      setConfirmSending(true)
      return
    }
    setConfirmSending(false)
    const { spoolman_url, sending, reporting, blackout_timezone, gapSeconds, jobOrder, realPrintTimes, autoPlan, idleStart, offlineHours, ...times } = settings
    const scheduling = blackout_timezone ? { ...times, blackout_timezone } : times
    saveSettings.mutate({ ...scheduling, ...(spoolmanFromEnv ? {} : { spoolman_url }),
      ...(canSetReporting && reporting !== (configData?.spoolman_usage_reporting ?? 'legacy') ? { spoolman_usage_reporting: reporting } : {}),
      ...(isSuperadmin && configData && sending !== (configData.auto_dispatch_enabled ?? false) ? { auto_dispatch_enabled: sending } : {}),
      ...(configData && idleStart !== (configData.idle_start ?? false) ? { idle_start: idleStart } : {}),
      ...(realPrintTimes !== (configData?.scheduler_real_print_times ?? false) ? { scheduler_real_print_times: realPrintTimes } : {}),
      ...(autoPlan !== (configData?.scheduler_auto_plan ?? false) ? { scheduler_auto_plan: autoPlan } : {}),
      ...(hours !== (configData?.scheduler_skip_offline_hours ?? 0) ? { scheduler_skip_offline_hours: hours } : {}),
      ...(jobOrder !== (configData?.scheduler_job_order ?? 'queue') ? { scheduler_job_order: jobOrder } : {}),
      ...(readableGap && gap !== (configData?.auto_start_gap_seconds ?? 0) ? { auto_start_gap_seconds: gap } : {}) })
  }

  return (
    <div className="max-w-4xl [overflow-wrap:anywhere]">
      <ThemeSettings />

      {/* This page is long: say what is on it and let people jump. Links that point at a section
          this install does not show simply do nothing. */}
      <nav aria-label={t('general.on_this_page')} className="mb-4 flex flex-wrap gap-x-4 gap-y-1 text-sm text-[var(--brand-text-muted)]">
        <span>{t('general.on_page_heading')}</span>
        {[['interface-language', t('settings.language')], ['settings-spoolman', 'Spoolman'],
          ...(isSuperadmin ? [['settings-mqtt', t('mqtt.title')]] : []),
          ['settings-farm-timezone', t('general.farm_time_zone')], ['settings-scheduler', t('waiting.quiet')], ['settings-attended-hours', t('general.attended_hours')], ['settings-interface', t('general.interface_mode')], ['settings-education', t('general.education_mode')], ['settings-camera-network', t('general.camera_network')]].map(([id, label]) => (
          <a key={id} href={`#${id}`} className="underline hover:text-[var(--brand-text-primary)]"
            onClick={e => { const target = document.getElementById(id); if (target) { e.preventDefault(); target.scrollIntoView({ behavior: 'smooth', block: 'start' }) } }}>{label}</a>
        ))}
      </nav>

      <section className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <label htmlFor="interface-language" className="block font-semibold mb-2">{t('settings.language')}</label>
        <p className="text-sm text-[var(--brand-text-muted)] mb-3">{t('settings.language_desc')}</p>
        <p className="text-xs text-[var(--brand-text-muted)] mb-3">{t('settings.everyone')}</p>
        <select id="interface-language" value={locale} disabled={!isSuperadmin || languageSaving}
          className="bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded-md p-2"
          onChange={async event => {
            setLanguageSaving(true)
            setLanguageError(false)
            try { await setLocale(event.target.value) }
            catch { setLanguageError(true) }
            finally { setLanguageSaving(false) }
          }}>
          {LANGUAGES.map(language => <option key={language.code} value={language.code}>{language.name}</option>)}
        </select>
        {locale !== 'en' && <p className="mt-2 text-sm text-[var(--brand-text-muted)]">{t('settings.machine_notice')}</p>}
        {languageSaving && <p role="status">{t('common.loading')}</p>}
        {languageError && <p role="alert">{t('settings.save_language_error')}</p>}
      </section>
      {/* Upgrade Card (Community only) */}
      {!lic.isPro && (
        <div className="bg-amber-900/20 rounded-md border border-amber-700/30 p-4 md:p-6 mb-4 md:mb-6">
          <div className="flex items-center gap-2 mb-3">
            <Zap size={18} className="text-[var(--brand-primary)]" />
            <h2 className="text-lg font-display font-semibold text-amber-300">{t('general.community_edition')}</h2>
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-4 mb-4 text-sm">
            <div>
              <span className="text-[var(--brand-text-muted)]">{t('general.tier')}</span>
              <span className="ml-2 font-medium text-[var(--brand-primary)] capitalize">{lic.tier}</span>
            </div>
            <div>
              <span className="text-[var(--brand-text-muted)]">{t('printers.title')}:</span>
              <span className="ml-2 text-[var(--brand-text-primary)]">{statsData?.printers?.total || 0} / {lic.max_printers === null ? t('general.unlimited') : (lic.max_printers ?? 5)}</span>
            </div>
            <div>
              <span className="text-[var(--brand-text-muted)]">{t('general.users')}</span>
              <span className="ml-2 text-[var(--brand-text-primary)]">{usersData?.length || 0} / {lic.max_users === null ? t('general.unlimited') : (lic.max_users ?? 1)}</span>
            </div>
          </div>
          <div className="flex flex-wrap gap-3">
            <a
              href="https://runsodin.com/pricing"
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-2 px-4 py-2 bg-amber-500 hover:bg-amber-400 text-[var(--brand-content-bg)] font-semibold rounded-md text-sm transition-colors"
            >
              {t('license.upgrade')} <ExternalLink size={14} />
            </a>
            <a
              href="https://docs.runsodin.com"
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-2 px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] font-semibold rounded-md text-sm transition-colors border border-[var(--brand-card-border)]"
            >
              {t('general.documentation')} <ExternalLink size={14} />
            </a>
          </div>
        </div>
      )}

      {/* Spoolman Integration */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4 flex-wrap">
          <Database size={18} className="text-[var(--brand-primary)]" />
          <h2 id="settings-spoolman" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">{t('general.spoolman_integration')}</h2>
          {statsData?.spoolman_connected ? (
            <span className="flex items-center gap-1 text-xs md:text-sm text-green-400 bg-green-900/30 px-2 py-0.5 rounded-md">
              <CheckCircle size={14} /> {t('setupPrinter.connected')}
            </span>
          ) : (
            <span className="flex items-center gap-1 text-xs md:text-sm text-[var(--brand-text-secondary)] bg-[var(--brand-input-bg)] px-2 py-0.5 rounded-md">
              <XCircle size={14} /> {t('general.not_connected')}
            </span>
          )}
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          {t('general.connect_to_spoolman_to_import_spools_and')}
        </p>
        <div className="flex flex-col sm:flex-row gap-3 md:gap-4">
          <div className="flex-1">
            <Input
              label={t('general.spoolman_url')}
              type="text"
              value={settings.spoolman_url}
              onChange={(e) => setSettings(s => ({ ...s, spoolman_url: e.target.value }))}
              placeholder="http://192.168.1.100:7912"
              disabled={spoolmanFromEnv}
            />
            {spoolmanFromEnv && (
              <p className="mt-1 text-xs text-[var(--brand-text-muted)]">{t('general.set_by_the_server_s_spoolman_url')}</p>
            )}
          </div>
          <div className="flex items-end">
            <Button
              variant="tertiary"
              icon={Plug}
              onClick={() => testSpoolman.mutate()}
              disabled={!settings.spoolman_url}
              className="w-full sm:w-auto"
            >
              {t('setupPrinter.test_connection')}
            </Button>
          </div>
        </div>
        {principal?.role === 'admin' && <DeliveryCount audience={`${principal.id}:${principal.group_id}`} />}
        {canSetReporting && <div className="mt-4">
          <label htmlFor="spoolman-reporting" className="block text-sm font-medium mb-1">{t('general.what_odin_reports_to_spoolman')}</label>
          <select id="spoolman-reporting" value={settings.reporting} disabled={!configData || saveSettings.isPending}
            aria-describedby="spoolman-reporting-help"
            className="w-full max-w-md bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded-md p-2"
            onChange={e => setSettings(s => ({ ...s, reporting: e.target.value as typeof s.reporting }))}>
            <option value="legacy">{t('general.existing_print_reports_only_default')}</option>
            <option value="all">{t('general.print_deductions_and_manual_changes')}</option>
            <option value="manual_only">{t('general.manual_changes_only')}</option>
            <option value="none">{t('general.nothing')}</option>
          </select>
          <div id="spoolman-reporting-help" className="mt-2 space-y-1 text-sm text-[var(--brand-text-secondary)]">
            <p>{t('general.if_your_printers_already_report_filament_use')}</p>
            <p>{t('general.manual_changes_include_logging_use_weighing_a')}</p>
            <p>{t('general.apply_reporting').split('{link}')[0]}<a className="underline" href="#save-scheduling">{t('general.save_scheduling_settings')}</a>{t('general.apply_reporting').split('{link}')[1]}</p>
          </div>
        </div>}
        {testSpoolman.isSuccess && (
          <p className={`mt-2 text-sm ${testSpoolman.data?.success ? 'text-green-400' : 'text-red-400'}`}>
            {testSpoolman.data?.message || (testSpoolman.data?.success ? t('general.connection_successful') : t('setupPrinter.connection_failed'))}
          </p>
        )}
      </div>

      {isSuperadmin && <MqttBrokerSettings key={principal.id} />}
      {principal?.role === 'admin' && configData && <>
        <DisplayCurrencySetting key={`${configData.currency_basis}-${configData.currency}`} basis={configData.currency_basis ?? null} saved={configData.currency ?? null} global={principal.group_id == null} />
        {isSuperadmin && <InvoiceTaxSetting />}
      </>}
      <FarmTimeZoneSetting config={configData} />
      {principal?.role === 'admin' && <EnergyTariffSetting />}

      {isSuperadmin && (
        <section className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
          <label className="flex items-center gap-3 min-h-11 cursor-pointer font-semibold">
            <input type="checkbox" className="h-6 w-6 shrink-0" checked={configData?.allow_ams_drying_start === true}
              disabled={!configData || drying.isPending} aria-describedby="ams-drying-help"
              onChange={event => drying.mutate(event.target.checked)} />
            {t('general.allow_starting_ams_drying_experimental')}
          </label>
          <p id="ams-drying-help" className="text-sm text-[var(--brand-text-secondary)]">
            {t('general.drying_warning')}
          </p>
          {drying.isPending && <p role="status">{t('common.saving')}</p>}
          {drying.isError && <p role="alert">{t('general.could_not_save_the_drying_setting_try')}</p>}
        </section>
      )}

      {isSuperadmin && (
        <section className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
          {lic.tier === 'education' ? <p>{t('drop.education')}</p> : <>
            <label className="flex items-center gap-3 min-h-11 cursor-pointer font-semibold">
              <input type="checkbox" className="h-6 w-6 shrink-0" checked={configData?.drop_folders === true}
                disabled={!configData || dropFolders.isPending} aria-describedby="drop-help"
                onChange={event => dropFolders.mutate(event.target.checked)} />
              {t('drop.settings')}
            </label>
            <p id="drop-help" className="text-sm text-[var(--brand-text-secondary)]">{t('drop.help')}</p>
            {dropFolders.isPending && <p role="status">{t('common.saving')}</p>}
            {dropFolders.isError && <p role="alert">{t('drop.failed')}</p>}
          </>}
        </section>
      )}

      {/* Scheduler Settings */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <Clock size={18} className="text-[var(--brand-primary)]" />
          <h2 id="settings-scheduler" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">{t('general.scheduler_settings')}</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          {t('general.configure_when_the_scheduler_should_avoid_scheduling')}
        </p>
        <div className="mb-4 min-w-0 max-w-md">
          <label htmlFor="scheduler-job-order" className="block text-sm font-medium mb-1">{t('general.job_order')}</label>
          <select id="scheduler-job-order" value={settings.jobOrder} disabled={!isSuperadmin || !configData}
            aria-describedby="scheduler-job-order-help"
            className="w-full min-w-0 max-w-full text-sm bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded-md p-2"
            onChange={e => setSettings(s => ({ ...s, jobOrder: e.target.value as typeof s.jobOrder }))}>
            <option value="queue">{t('jobs.queue_order')}</option>
            <option value="shortest_first">{t('general.shortest_job_first')}</option>
            <option value="attended_finish" disabled={!canOrderByFinish}>{t('general.finish_when_someone_is_there')}</option>
          </select>
          <p id="scheduler-job-order-help" className="mt-1 text-xs text-[var(--brand-text-secondary)]">
            {settings.jobOrder === 'attended_finish'
              ? t('general.among_jobs_with_the_same_priority_odin')
              : t('general.within_the_same_priority_shorter_prints_go')}
            {!canOrderByFinish && <span className="block mt-1">
              {t('general.upgrade_finish').split('{link}')[0]}<a href="https://runsodin.com/pricing" target="_blank" rel="noopener noreferrer" className="underline">{t('license.upgrade')}</a>{t('general.upgrade_finish').split('{link}')[1]}
              {settings.jobOrder === 'attended_finish' && configData?.attended_hours?.enabled && t('general.odin_is_using_queue_order')}
            </span>}
            {settings.jobOrder === 'attended_finish' && configData && !configData.attended_hours?.enabled && (
              <span className="block mt-1">{t('general.attended_hours_are_off_odin_will_use')}{' '}
                <a href="#settings-attended-hours" className="underline">{t('general.set_attended_hours')}</a>
              </span>
            )}
          </p>
        </div>
        <div className="mb-4 max-w-md">
          <Switch role="switch" className="min-h-11" label={t('general.plan_with_real_print_times')} checked={settings.realPrintTimes}
            aria-describedby="scheduler-real-print-times-help"
            disabled={!isSuperadmin || !configData || (!canAutoPlan && !settings.realPrintTimes)}
            onChange={e => setSettings(s => ({ ...s, realPrintTimes: e.target.checked }))} />
          <p id="scheduler-real-print-times-help" className="mt-1 text-xs text-[var(--brand-text-secondary)]">
            {t('general.odin_compares_each_printer_s_last_prints')}
            {!canAutoPlan && <span className="block mt-1">
              {t('general.upgrade_real_times').split('{link}')[0]}<a href="https://runsodin.com/pricing" target="_blank" rel="noopener noreferrer" className="underline">{t('license.upgrade')}</a>{t('general.upgrade_real_times').split('{link}')[1]}
              {settings.realPrintTimes && t('general.odin_is_using_the_original_estimates')}
            </span>}
          </p>
        </div>
        <div className="mb-4 max-w-md">
          <Switch role="switch" label={t('general.plan_new_jobs_automatically')} checked={settings.autoPlan}
            aria-describedby="scheduler-auto-plan-help"
            disabled={!isSuperadmin || !configData || (!canAutoPlan && !settings.autoPlan)}
            onChange={e => setSettings(s => ({ ...s, autoPlan: e.target.checked }))} />
          <p id="scheduler-auto-plan-help" className="mt-1 text-xs text-[var(--brand-text-secondary)]">
            {t('general.odin_checks_every_minute_for_waiting_jobs')}
            {!canAutoPlan && <span className="block mt-1">
              {t('general.upgrade_planning').split('{link}')[0]}<a href="https://runsodin.com/pricing" target="_blank" rel="noopener noreferrer" className="underline">{t('license.upgrade')}</a>{t('general.upgrade_planning').split('{link}')[1]}
              {settings.autoPlan && t('general.automatic_planning_is_paused')}
            </span>}
          </p>
        </div>
        <div className="mb-4 max-w-md">
          <Switch role="switch" label={t('general.auto_send')} checked={settings.sending}
            aria-describedby="auto-send-help" disabled={!isSuperadmin || !configData}
            onChange={e => setSettings(s => ({ ...s, sending: e.target.checked }))} />
          <p id="auto-send-help" className="mt-1 text-xs text-[var(--brand-text-secondary)]">{t('general.auto_send_help')}</p>
        </div>
        <ConfirmModal open={confirmSending} title={t('general.auto_send_title')} message={t('general.auto_send_starts')}
          confirmVariant="success" confirmText={t('general.turn_on')} onCancel={() => setConfirmSending(false)}
          onConfirm={() => handleSave(true)}>
          <p className="mb-4 text-sm">{t('general.auto_send_plate', { setting: t('setupPrinter.wait_for_plate_cleared_before_the') })}</p>
          {withoutWait > 0 && <p className="mb-4 text-sm font-semibold">{t('general.auto_send_count', { count: withoutWait })}</p>}
        </ConfirmModal>
        <div className="mb-4 max-w-md">
          <Switch role="switch" label={t('general.start_planned_jobs_on_printers_that_are')} checked={settings.idleStart}
            aria-describedby="idle-start-help" disabled={!isSuperadmin || !configData || (!settings.sending && !settings.idleStart)}
            onChange={e => setSettings(s => ({ ...s, idleStart: e.target.checked }))} />
          <p id="idle-start-help" className="mt-1 text-xs text-[var(--brand-text-secondary)]">
            {t('general.idle_conditions')}
            {configData && !settings.sending && <span className="block mt-1">
              {settings.idleStart ? t('general.automatic_sending_is_off_idle_starts_are') : t('general.turn_on_automatic_sending_first')}
            </span>}
          </p>
        </div>
        <div className="mb-4 max-w-md">
          <Switch role="switch" label={t('general.skip_offline')} checked={settings.offlineHours !== null}
            aria-describedby="scheduler-offline-help" disabled={!isSuperadmin || !configData}
            onChange={e => setSettings(s => ({ ...s, offlineHours: e.target.checked ? String(configData?.scheduler_skip_offline_hours || 72) : null }))} />
          <p id="scheduler-offline-help" className="mt-1 text-xs text-[var(--brand-text-secondary)]">
            {t('general.skip_offline_help')}
          </p>
          {settings.offlineHours !== null && (
            <Input wrapperClassName="mt-2" label={t('general.hours_offline')} type="number" min={1} max={720} step={1}
              disabled={!isSuperadmin || !configData} value={settings.offlineHours}
              error={validHours ? undefined : t('general.offline_hours_range')}
              onChange={e => setSettings(s => ({ ...s, offlineHours: e.target.value }))} />
          )}
        </div>
        <div className="grid grid-cols-2 gap-3 md:gap-4 max-w-md">
          <Input
            label={t('general.quiet_hours_start_zone', { zone: settings.blackout_timezone || 'UTC' })}
            type="time"
            value={settings.blackout_start}
            onChange={(e) => setSettings(s => ({ ...s, blackout_start: e.target.value }))}
          />
          <Input
            label={t('general.quiet_hours_end_zone', { zone: settings.blackout_timezone || 'UTC' })}
            type="time"
            value={settings.blackout_end}
            onChange={(e) => setSettings(s => ({ ...s, blackout_end: e.target.value }))}
          />
        </div>
        <div className="mt-3 max-w-md">
          <label htmlFor="quiet-hours-timezone" className="block text-sm font-medium mb-1">{t('general.quiet_hours_time_zone')}</label>
          <select id="quiet-hours-timezone" value={settings.blackout_timezone}
            className="w-full bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded-md p-2"
            onChange={(e) => setSettings(s => ({ ...s, blackout_timezone: e.target.value }))}>
            {!settings.blackout_timezone && <option value="">{t('general.utc_no_time_zone_saved')}</option>}
            {timeZoneChoices(settings.blackout_timezone, browserTimeZone(), farmZone).map(z => <option key={z} value={z}>{z}</option>)}
          </select>
        </div>
        {configData && !settings.blackout_timezone && settings.blackout_start !== settings.blackout_end && (
          <div className="mt-3 text-xs text-[var(--brand-text-secondary)]" data-testid="quiet-hours-legacy-notice">
            <p>
              {t('general.these_quiet_hours_were_saved_without_a')}
            </p>
            <button type="button" className="mt-1 underline"
              onClick={() => setSettings(s => ({ ...s, blackout_timezone: farmZone || browserTimeZone() }))}>
              {farmZone ? t('general.use_the_farm_time_zone_farmzone_keeps', { farmZone }) : t('general.use_my_time_zone_keeps_the_same')}
            </button>
          </div>
        )}
        <p className="text-xs text-[var(--brand-text-muted)] mt-2" data-testid="quiet-hours-summary">
          {quietHoursSummary(settings.blackout_start, settings.blackout_end, settings.blackout_timezone, undefined, t)}
        </p>
        {settings.blackout_start !== settings.blackout_end && (
          <button type="button" className="mt-2 text-xs underline text-[var(--brand-text-secondary)]"
            onClick={() => setSettings(s => ({ ...s, blackout_start: '00:00', blackout_end: '00:00' }))}>
            {t('general.turn_quiet_hours_off')}
          </button>
        )}
        <div className="mt-4 max-w-md">
          <Input label={t('general.wait_between_automatic_starts_seconds')} type="number" min={0} max={1800} step={1}
            value={settings.gapSeconds} aria-describedby="auto-start-gap-help"
            disabled={!configData || !settings.sending || !isSuperadmin}
            error={validGap ? undefined : t('general.enter_a_whole_number_from_0_to')}
            onChange={e => setSettings(s => ({ ...s, gapSeconds: e.target.value }))} />
          <p id="auto-start-gap-help" className="text-xs text-[var(--brand-text-muted)] mt-2">
            {configData && !settings.sending && t('general.automatic_dispatch_is_off')}
            {t('general.when_several_printers_are_ready_at_once')}
          </p>
        </div>
        <MaterialRoutingSetting saved={configData?.scheduler_material_mode as string | undefined} />
      </div>

      <PowerCircuits canEdit={isSuperadmin} />

      {/* Attended hours: when someone is at the printers */}
      <AttendedHoursSetting config={configData} />

      {/* Job Approval Workflow */}
      {lic.hasFeature('job_approval') && <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <CheckCircle size={18} className="text-[var(--brand-primary)]" />
          <h2 id="settings-approval" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">{t('general.job_approval_workflow')}</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          {t('general.when_enabled_viewer_role_users_students_must')}
        </p>
        <ApprovalToggle />
        <p className="text-xs text-[var(--brand-text-muted)] mt-2">{t('general.saves_automatically_when_toggled')}</p>
      </div>}

      {/* Interface Mode */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <SettingsIcon size={18} className="text-[var(--brand-primary)]" />
          <h2 id="settings-interface" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">{t('general.interface_heading')}</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          {t('general.simple_mode_hides_advanced_features_like_orders')}
        </p>
        <div className="flex gap-3 max-sm:flex-col">
          <button
            onClick={() => toggleUiMode('simple')}
            className={`flex-1 px-4 py-3 rounded-md border text-sm font-medium transition-colors ${
              uiMode === 'simple'
                ? 'bg-[var(--brand-primary)]/20 border-[var(--brand-primary)] text-[var(--brand-primary)]'
                : 'bg-[var(--brand-input-bg)] border-[var(--brand-card-border)] text-[var(--brand-text-secondary)] hover:border-[var(--brand-card-border)]'
            }`}
          >
            <div className="font-semibold mb-1">{t('general.simple')}</div>
            <div className="text-xs opacity-70">{t('general.essential_features_only')}</div>
            {uiMode === 'advanced' && <div className="text-xs text-amber-400/70 mt-1">{t('general.vigil_ai_settings_tab_will_be_hidden')}</div>}
          </button>
          <button
            onClick={() => toggleUiMode('advanced')}
            className={`flex-1 px-4 py-3 rounded-md border text-sm font-medium transition-colors ${
              uiMode === 'advanced'
                ? 'bg-[var(--brand-primary)]/20 border-[var(--brand-primary)] text-[var(--brand-primary)]'
                : 'bg-[var(--brand-input-bg)] border-[var(--brand-card-border)] text-[var(--brand-text-secondary)] hover:border-[var(--brand-card-border)]'
            }`}
          >
            <div className="font-semibold mb-1">{t('settings.advanced')}</div>
            <div className="text-xs opacity-70">{t('general.all_features_visible')}</div>
          </button>
        </div>
      </div>
      {/* Education Mode */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <SettingsIcon size={18} className="text-blue-400" />
          <h2 id="settings-education" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">{t('general.education_heading')}</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          {t('general.when_enabled_commerce_features_orders_products_consumables')}
        </p>
        <EducationModeToggle />
        <p className="text-xs text-[var(--brand-text-muted)] mt-2">{t('general.saves_automatically_when_toggled_users_may_need')}</p>
      </div>

      {/* Network — merged into General tab */}
      <NetworkSection />

      {/* Save Button - General */}
      <div className="flex items-center gap-4 flex-wrap">
        <Button id="save-scheduling" variant="primary" icon={Save} loading={saveSettings.isPending} disabled={!validGap || !validHours} onClick={() => handleSave()}>
          {t('general.save_scheduling_settings')}
        </Button>
        {saved && (
          <span className="flex items-center gap-1 text-green-400 text-sm">
            <CheckCircle size={14} /> {t('general.settings_saved')}
          </span>
        )}
      </div>

    </div>
  )
}
