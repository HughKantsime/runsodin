import { DeliveryCount, spoolmanPhoneQuery } from '../inventory/SpoolmanDeliveries'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import type { AppConfig } from '../../api/system'
import EnergyTariffSetting from './EnergyTariffSetting'
import DisplayCurrencySetting from './DisplayCurrencySetting'
import ThemeSettings from './ThemeSettings'
import RemoteAccessStatus from './RemoteAccessStatus'
import { getCurrentUser } from '../../permissions'
import { useTranslation } from '../../contexts/I18nContext'
import { useState, useEffect } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Save, RefreshCw, Database, Clock, Plug, CheckCircle, XCircle, Settings as SettingsIcon, Zap, Wifi, ExternalLink } from 'lucide-react'
import toast from 'react-hot-toast'
import { config as configApi, pricingConfig, fetchAPI, users as usersApi } from '../../api'
import { useLicense } from '../../LicenseContext'
import { getApprovalSetting, setApprovalSetting } from '../../api'
import { getEducationMode, setEducationMode } from '../../api'
import { Button, Input, Switch } from '../ui'
import FarmTimeZoneSetting from './FarmTimeZoneSetting'
import AttendedHoursSetting from './AttendedHoursSetting'
import { browserTimeZone, timeZoneChoices } from '../../utils/farmTime'

function ApprovalToggle() {
  const queryClient = useQueryClient()
  const { data: setting, isLoading } = useQuery({
    queryKey: ["approval-setting"],
    queryFn: getApprovalSetting,
  })

  const toggleMutation = useMutation({
    mutationFn: (enabled) => setApprovalSetting(enabled),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["approval-setting"] }),
    onError: (err: any) => toast.error('Toggle approval failed: ' + (err?.message || 'Unknown error')),
  })

  const enabled = setting?.require_job_approval || false

  return (
    <label className="flex items-center gap-3 cursor-pointer">
      <button
        type="button"
        role="switch"
        aria-checked={enabled}
        onClick={() => !isLoading && toggleMutation.mutate(!enabled)}
        className={`relative w-11 h-6 rounded-full transition-colors ${
          enabled ? "bg-[var(--brand-primary)]" : "bg-[var(--brand-input-bg)]"
        }`}
      >
        <div className={`absolute top-0.5 w-5 h-5 rounded-full bg-white shadow transition-transform ${
          enabled ? "translate-x-[22px]" : "translate-x-0.5"
        }`} />
      </button>
      <span className="text-sm">
        {enabled ? "Approval required for viewer-role users" : "Approval disabled — all users create jobs directly"}
      </span>
    </label>
  )
}

function EducationModeToggle() {
  const queryClient = useQueryClient()
  const { data, isLoading } = useQuery({
    queryKey: ["education-mode"],
    queryFn: getEducationMode,
  })

  const toggleMutation = useMutation({
    mutationFn: (enabled) => setEducationMode(enabled),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["education-mode"] })
    },
    onError: (err: any) => toast.error('Toggle education mode failed: ' + (err?.message || 'Unknown error')),
  })

  const enabled = data?.enabled || false

  return (
    <label className="flex items-center gap-3 cursor-pointer">
      <button
        type="button"
        role="switch"
        aria-checked={enabled}
        onClick={() => !isLoading && toggleMutation.mutate(!enabled)}
        className={`relative w-11 h-6 rounded-full transition-colors ${
          enabled ? "bg-blue-600" : "bg-[var(--brand-input-bg)]"
        }`}
      >
        <div className={`absolute top-0.5 w-5 h-5 rounded-full bg-white shadow transition-transform ${
          enabled ? "translate-x-[22px]" : "translate-x-0.5"
        }`} />
      </button>
      <span className="text-sm">
        {enabled ? "Education mode enabled — Orders, Products hidden" : "Education mode disabled — all features visible"}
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
        <h2 id="settings-camera-network" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">Network & Camera Streaming</h2>
      </div>
      <p className="text-[var(--brand-text-muted)] text-sm mb-4">
        Configure the host IP address for WebRTC camera streaming. This should be the LAN IP of the server running O.D.I.N., reachable from your browser.
      </p>
      <RemoteAccessStatus />
      <div className="space-y-4">
        <div>
          <label className="block text-sm font-medium text-[var(--brand-text-secondary)] mb-1.5">Host IP Address</label>
          <div className="flex gap-2">
            <Input aria-label="Host IP address"
              type="text"
              value={hostIp}
              onChange={e => { setHostIp(e.target.value); setSaved(false) }}
              placeholder="e.g. 192.168.1.100"
              className="flex-1"
            />
            <Button
              variant="primary"
              icon={Save}
              loading={saving}
              disabled={!hostIp}
              onClick={handleSave}
            >
              {saved ? 'Saved!' : t('common.save')}
            </Button>
          </div>
          {detectedIp && <p className="text-xs text-[var(--brand-text-muted)] mt-1">Auto-detected: {detectedIp} {detectedIp.startsWith('172.') && '(Docker internal — use your host LAN IP instead)'}</p>}
        </div>
        {error && (
          <div className="p-3 bg-red-900/30 border border-red-700/50 rounded-md text-sm text-red-300">
            {error}
          </div>
        )}
        <p className="text-xs text-[var(--brand-text-muted)]">
          Without this setting, camera streams may show a black screen. The IP is used for WebRTC ICE candidates so your browser can connect to the go2rtc video relay. Changes take effect immediately.
        </p>
      </div>
    </div>
  )
}


/** One sentence for the scheduler quiet hours. Equal start and end means off. With a saved time
 *  zone the clock times are in that zone all year. Without one (saved before the zone existed, or
 *  the server defaults) the server applies them in UTC, so the sentence also gives the viewer's
 *  own clock time. */
export function quietHoursSummary(start: string, end: string, zone?: string | null, viewerZone?: string): string {
  if (!start || !end || start === end) return 'Quiet hours are off: the scheduler may start jobs at any time.'
  if (zone) return `The scheduler will not start jobs between ${start} and ${end}, ${zone} time, all year (daylight-saving changes are followed). Save to apply.`
  const local = (hhmm: string) => {
    const [h, m] = hhmm.split(':').map(Number)
    const at = new Date(Date.UTC(2026, 0, 15, h, m))
    return at.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', ...(viewerZone ? { timeZone: viewerZone } : {}) })
  }
  return `The scheduler will not start jobs between ${start} and ${end} UTC (${local(start)} to ${local(end)} your time, standard time). Save to apply.`
}

export { browserTimeZone, timeZoneChoices }

const MATERIAL_MODES = [
  { value: 'require', label: 'Require', help: 'A job only goes to a printer whose loaded filament includes every material it needs; if no printer has it, the job stays queued and the scheduler run says which material is missing.' },
  { value: 'prefer', label: 'Prefer', help: 'Printers with the right material are ranked ahead of colour matches, but a job can still go to any printer.' },
  { value: 'off', label: 'Off', help: 'The scheduler ignores material and scores colour only.' },
]

function MaterialRoutingSetting({ saved }: { saved?: string }) {
  const queryClient = useQueryClient()
  const [mode, setMode] = useState(saved || 'require')
  useEffect(() => { if (saved) setMode(saved) }, [saved])
  const save = useMutation({
    mutationFn: (next: string) => configApi.update({ scheduler_material_mode: next }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['config'] }),
    onError: (err: any) => {
      setMode(saved || 'require')
      toast.error('Save failed: ' + (err?.message || 'Unknown error'))
    },
  })
  return (
    <div className="mt-4">
      <label htmlFor="scheduler-material-mode" className="block text-sm font-medium mb-1">Filament routing</label>
      <select id="scheduler-material-mode" value={mode} disabled={save.isPending}
        className="bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded-md p-2"
        onChange={(e) => { setMode(e.target.value); save.mutate(e.target.value) }}>
        {MATERIAL_MODES.map(m => <option key={m.value} value={m.value}>{m.label}</option>)}
      </select>
      <ul className="text-xs text-[var(--brand-text-muted)] mt-2 space-y-1">
        {MATERIAL_MODES.map(m => <li key={m.value}><strong>{m.label}:</strong> {m.help}</li>)}
      </ul>
      <p className="text-xs text-[var(--brand-text-muted)] mt-2">
        Saves automatically. A material that is not recorded for the job or the printer never blocks scheduling.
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
    idleStart: false,
    jobOrder: 'queue' as NonNullable<AppConfig['scheduler_job_order']>,
    gapSeconds: '0',
    blackout_start: '22:30',
    blackout_end: '05:30',
    blackout_timezone: '', // '' = the window has no saved time zone and is applied in UTC
  })
  const [saved, setSaved] = useState(false)
  const [uiMode, setUiMode] = useState('advanced')

  const { data: statsData } = useQuery({ queryKey: ['stats'], queryFn: () => fetchAPI('/stats') })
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
    onError: (err: any) => toast.error('Save failed: ' + (err?.message || 'Unknown error')),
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
    onError: (err: any) => toast.error('Spoolman test failed: ' + (err?.message || 'Unknown error')),
  })

  // SPOOLMAN_URL in the server environment overrides the saved URL; the server refuses to change it.
  const spoolmanFromEnv = configData?.spoolman_url_from_env === true
  // The saved farm time zone, when there is one: what a quiet-hours window with no zone is offered.
  const farmZone = (configData?.farm_timezone as string | null | undefined) || ''
  const gap = Number(settings.gapSeconds)
  const validGap = settings.gapSeconds !== '' && Number.isInteger(gap) && gap >= 0 && gap <= 1800
  const handleSave = () => {
    if (!validGap) return
    const { spoolman_url, reporting, blackout_timezone, gapSeconds, jobOrder, realPrintTimes, autoPlan, idleStart, ...times } = settings
    const scheduling = blackout_timezone ? { ...times, blackout_timezone } : times
    saveSettings.mutate({ ...scheduling, ...(spoolmanFromEnv ? {} : { spoolman_url }),
      ...(canSetReporting && reporting !== (configData?.spoolman_usage_reporting ?? 'legacy') ? { spoolman_usage_reporting: reporting } : {}),
      ...(configData && idleStart !== (configData.idle_start ?? false) ? { idle_start: idleStart } : {}),
      ...(realPrintTimes !== (configData?.scheduler_real_print_times ?? false) ? { scheduler_real_print_times: realPrintTimes } : {}),
      ...(autoPlan !== (configData?.scheduler_auto_plan ?? false) ? { scheduler_auto_plan: autoPlan } : {}),
      ...(jobOrder !== (configData?.scheduler_job_order ?? 'queue') ? { scheduler_job_order: jobOrder } : {}),
      ...(gap !== (configData?.auto_start_gap_seconds ?? 0) ? { auto_start_gap_seconds: gap } : {}) })
  }

  return (
    <div className="max-w-4xl">
      <ThemeSettings />

      {/* This page is long: say what is on it and let people jump. Links that point at a section
          this install does not show simply do nothing. */}
      <nav aria-label="On this page" className="mb-4 flex flex-wrap gap-x-4 gap-y-1 text-sm text-[var(--brand-text-muted)]">
        <span>On this page:</span>
        {[['interface-language', 'Language'], ['settings-spoolman', 'Spoolman'], ['settings-farm-timezone', 'Farm time zone'], ['settings-scheduler', 'Quiet hours'], ['settings-attended-hours', 'Attended hours'], ['settings-interface', 'Interface mode'], ['settings-education', 'Education mode'], ['settings-camera-network', 'Camera network']].map(([id, label]) => (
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
            <h2 className="text-lg font-display font-semibold text-amber-300">Community Edition</h2>
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-4 mb-4 text-sm">
            <div>
              <span className="text-[var(--brand-text-muted)]">Tier:</span>
              <span className="ml-2 font-medium text-[var(--brand-primary)] capitalize">{lic.tier}</span>
            </div>
            <div>
              <span className="text-[var(--brand-text-muted)]">{t('printers.title')}:</span>
              <span className="ml-2 text-[var(--brand-text-primary)]">{statsData?.printers?.total || 0} / {lic.max_printers === null ? 'Unlimited' : (lic.max_printers ?? 5)}</span>
            </div>
            <div>
              <span className="text-[var(--brand-text-muted)]">Users:</span>
              <span className="ml-2 text-[var(--brand-text-primary)]">{usersData?.length || 0} / {lic.max_users === null ? 'Unlimited' : (lic.max_users ?? 1)}</span>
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
              Documentation <ExternalLink size={14} />
            </a>
          </div>
        </div>
      )}

      {/* Spoolman Integration */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4 flex-wrap">
          <Database size={18} className="text-[var(--brand-primary)]" />
          <h2 id="settings-spoolman" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">Spoolman Integration</h2>
          {statsData?.spoolman_connected ? (
            <span className="flex items-center gap-1 text-xs md:text-sm text-green-400 bg-green-900/30 px-2 py-0.5 rounded-md">
              <CheckCircle size={14} /> Connected
            </span>
          ) : (
            <span className="flex items-center gap-1 text-xs md:text-sm text-[var(--brand-text-secondary)] bg-[var(--brand-input-bg)] px-2 py-0.5 rounded-md">
              <XCircle size={14} /> Not Connected
            </span>
          )}
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          Connect to Spoolman to import spools and report filament use.
        </p>
        <div className="flex flex-col sm:flex-row gap-3 md:gap-4">
          <div className="flex-1">
            <Input
              label="Spoolman URL"
              type="text"
              value={settings.spoolman_url}
              onChange={(e) => setSettings(s => ({ ...s, spoolman_url: e.target.value }))}
              placeholder="http://192.168.1.100:7912"
              disabled={spoolmanFromEnv}
            />
            {spoolmanFromEnv && (
              <p className="mt-1 text-xs text-[var(--brand-text-muted)]">Set by the server's SPOOLMAN_URL environment variable; change it there.</p>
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
              Test Connection
            </Button>
          </div>
        </div>
        {principal?.role === 'admin' && <DeliveryCount audience={`${principal.id}:${principal.group_id}`} />}
        {canSetReporting && <div className="mt-4">
          <label htmlFor="spoolman-reporting" className="block text-sm font-medium mb-1">What ODIN reports to Spoolman</label>
          <select id="spoolman-reporting" value={settings.reporting} disabled={!configData || saveSettings.isPending}
            aria-describedby="spoolman-reporting-help"
            className="w-full max-w-md bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded-md p-2"
            onChange={e => setSettings(s => ({ ...s, reporting: e.target.value as typeof s.reporting }))}>
            <option value="legacy">Existing print reports only (default)</option>
            <option value="all">Print deductions and manual changes</option>
            <option value="manual_only">Manual changes only</option>
            <option value="none">Nothing</option>
          </select>
          <div id="spoolman-reporting-help" className="mt-2 space-y-1 text-sm text-[var(--brand-text-secondary)]">
            <p>If your printers already report filament use to Spoolman, choose Manual changes only or Nothing to avoid counting prints twice.</p>
            <p>Manual changes include logging use, weighing a linked spool and editing its remaining weight. Spoolman caps increases at the spool’s initial weight. ODIN keeps the balance you entered.</p>
            <p>Choose <a className="underline" href="#save-scheduling">Save Scheduling Settings</a> below to apply this to future changes. Queued deliveries continue.</p>
          </div>
        </div>}
        {testSpoolman.isSuccess && (
          <p className={`mt-2 text-sm ${testSpoolman.data?.success ? 'text-green-400' : 'text-red-400'}`}>
            {testSpoolman.data?.message || (testSpoolman.data?.success ? 'Connection successful!' : 'Connection failed')}
          </p>
        )}
      </div>

      {principal?.role === 'admin' && configData && <DisplayCurrencySetting key={`${configData.currency_basis}-${configData.currency}`} basis={configData.currency_basis ?? null} saved={configData.currency ?? null} global={principal.group_id == null} />}
      <FarmTimeZoneSetting config={configData} />
      {principal?.role === 'admin' && <EnergyTariffSetting />}

      {isSuperadmin && (
        <section className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
          <label className="flex items-center gap-3 min-h-11 cursor-pointer font-semibold">
            <input type="checkbox" className="h-6 w-6 shrink-0" checked={configData?.allow_ams_drying_start === true}
              disabled={!configData || drying.isPending} aria-describedby="ams-drying-help"
              onChange={event => drying.mutate(event.target.checked)} />
            Allow starting AMS drying (Experimental)
          </label>
          <p id="ams-drying-help" className="text-sm text-[var(--brand-text-secondary)]">
            People who can edit printers can start drying in an AMS 2 Pro or AMS HT while the printer is idle.
            This applies to all printers and turns on a heater. We have not tried it on a real printer yet.
            You can still stop drying when this setting is off.
          </p>
          {drying.isPending && <p role="status">Saving…</p>}
          {drying.isError && <p role="alert">Could not save the drying setting. Try again.</p>}
        </section>
      )}

      {/* Scheduler Settings */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <Clock size={18} className="text-[var(--brand-primary)]" />
          <h2 id="settings-scheduler" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">Scheduler Settings</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          Configure when the scheduler should avoid scheduling prints (e.g., overnight quiet hours).
        </p>
        <div className="mb-4 min-w-0 max-w-md">
          <label htmlFor="scheduler-job-order" className="block text-sm font-medium mb-1">Job order</label>
          <select id="scheduler-job-order" value={settings.jobOrder} disabled={!isSuperadmin || !configData}
            aria-describedby="scheduler-job-order-help"
            className="w-full min-w-0 max-w-full text-sm bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded-md p-2"
            onChange={e => setSettings(s => ({ ...s, jobOrder: e.target.value as typeof s.jobOrder }))}>
            <option value="queue">Queue order</option>
            <option value="shortest_first">Shortest job first</option>
            <option value="attended_finish" disabled={!canOrderByFinish}>Finish when someone is there</option>
          </select>
          <p id="scheduler-job-order-help" className="mt-1 text-xs text-[var(--brand-text-secondary)]">
            {settings.jobOrder === 'attended_finish'
              ? 'Among jobs with the same priority, ODIN starts the one that leaves the printer standing the least after it finishes. It never delays a start.'
              : 'Within the same priority, shorter prints go first. Jobs with no known print time go last. A job created more than two days ago goes ahead of shorter ones. Class (Education) jobs keep their own order.'}
            {!canOrderByFinish && <span className="block mt-1">
              <a href="https://runsodin.com/pricing" target="_blank" rel="noopener noreferrer" className="underline">{t('license.upgrade')}</a> to use Finish when someone is there.
              {settings.jobOrder === 'attended_finish' && configData?.attended_hours?.enabled && ' ODIN is using queue order.'}
            </span>}
            {settings.jobOrder === 'attended_finish' && configData && !configData.attended_hours?.enabled && (
              <span className="block mt-1">Attended hours are off. ODIN will use queue order.{' '}
                <a href="#settings-attended-hours" className="underline">Set attended hours</a>
              </span>
            )}
          </p>
        </div>
        <div className="mb-4 max-w-md">
          <Switch role="switch" className="min-h-11" label="Plan with real print times" checked={settings.realPrintTimes}
            aria-describedby="scheduler-real-print-times-help"
            disabled={!isSuperadmin || !configData || (!canAutoPlan && !settings.realPrintTimes)}
            onChange={e => setSettings(s => ({ ...s, realPrintTimes: e.target.checked }))} />
          <p id="scheduler-real-print-times-help" className="mt-1 text-xs text-[var(--brand-text-secondary)]">
            ODIN compares each printer's last prints with their estimates and adjusts planned end times. A printer needs 8 finished prints first.
            {!canAutoPlan && <span className="block mt-1">
              <a href="https://runsodin.com/pricing" target="_blank" rel="noopener noreferrer" className="underline">{t('license.upgrade')}</a> to plan with real print times.
              {settings.realPrintTimes && ' ODIN is using the original estimates.'}
            </span>}
          </p>
        </div>
        <div className="mb-4 max-w-md">
          <Switch role="switch" label="Plan new jobs automatically" checked={settings.autoPlan}
            aria-describedby="scheduler-auto-plan-help"
            disabled={!isSuperadmin || !configData || (!canAutoPlan && !settings.autoPlan)}
            onChange={e => setSettings(s => ({ ...s, autoPlan: e.target.checked }))} />
          <p id="scheduler-auto-plan-help" className="mt-1 text-xs text-[var(--brand-text-secondary)]">
            ODIN checks every minute for waiting jobs and places them as Run Scheduler does. To start a job on a printer that is already idle without anyone pressing a button, turn on automatic sending and the switch below.
            {!canAutoPlan && <span className="block mt-1">
              <a href="https://runsodin.com/pricing" target="_blank" rel="noopener noreferrer" className="underline">{t('license.upgrade')}</a> to plan jobs automatically.
              {settings.autoPlan && ' Automatic planning is paused.'}
            </span>}
          </p>
        </div>
        <div className="mb-4 max-w-md">
          <Switch role="switch" label="Start planned jobs on printers that are already idle" checked={settings.idleStart}
            aria-describedby="idle-start-help" disabled={!isSuperadmin || !configData || (!configData.auto_dispatch_enabled && !settings.idleStart)}
            onChange={e => setSettings(s => ({ ...s, idleStart: e.target.checked }))} />
          <p id="idle-start-help" className="mt-1 text-xs text-[var(--brand-text-secondary)]">
            Only for printers set to wait for a clear plate, and only when someone confirmed the plate in the last 12 hours and nothing has printed since. Not for PrusaLink or OctoPrint printers, which start as soon as the file arrives.
            {configData?.auto_dispatch_enabled === false && <span className="block mt-1">
              {settings.idleStart ? 'Automatic sending is off. Idle starts are paused.' : 'Turn on automatic sending first.'}
            </span>}
          </p>
        </div>
        <div className="grid grid-cols-2 gap-3 md:gap-4 max-w-md">
          <Input
            label={`Quiet hours start (${settings.blackout_timezone || 'UTC'})`}
            type="time"
            value={settings.blackout_start}
            onChange={(e) => setSettings(s => ({ ...s, blackout_start: e.target.value }))}
          />
          <Input
            label={`Quiet hours end (${settings.blackout_timezone || 'UTC'})`}
            type="time"
            value={settings.blackout_end}
            onChange={(e) => setSettings(s => ({ ...s, blackout_end: e.target.value }))}
          />
        </div>
        <div className="mt-3 max-w-md">
          <label htmlFor="quiet-hours-timezone" className="block text-sm font-medium mb-1">Quiet hours time zone</label>
          <select id="quiet-hours-timezone" value={settings.blackout_timezone}
            className="w-full bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded-md p-2"
            onChange={(e) => setSettings(s => ({ ...s, blackout_timezone: e.target.value }))}>
            {!settings.blackout_timezone && <option value="">UTC (no time zone saved)</option>}
            {timeZoneChoices(settings.blackout_timezone, browserTimeZone(), farmZone).map(z => <option key={z} value={z}>{z}</option>)}
          </select>
        </div>
        {configData && !settings.blackout_timezone && settings.blackout_start !== settings.blackout_end && (
          <div className="mt-3 text-xs text-[var(--brand-text-secondary)]" data-testid="quiet-hours-legacy-notice">
            <p>
              These quiet hours were saved without a time zone, so they are applied in UTC, not in your local time.
              Nothing changes unless you choose a time zone.
            </p>
            <button type="button" className="mt-1 underline"
              onClick={() => setSettings(s => ({ ...s, blackout_timezone: farmZone || browserTimeZone() }))}>
              {farmZone ? `Use the farm time zone, ${farmZone} (keeps the same clock hours)` : 'Use my time zone (keeps the same clock hours)'}
            </button>
          </div>
        )}
        <p className="text-xs text-[var(--brand-text-muted)] mt-2" data-testid="quiet-hours-summary">
          {quietHoursSummary(settings.blackout_start, settings.blackout_end, settings.blackout_timezone)}
        </p>
        {settings.blackout_start !== settings.blackout_end && (
          <button type="button" className="mt-2 text-xs underline text-[var(--brand-text-secondary)]"
            onClick={() => setSettings(s => ({ ...s, blackout_start: '00:00', blackout_end: '00:00' }))}>
            Turn quiet hours off
          </button>
        )}
        <div className="mt-4 max-w-md">
          <Input label="Wait between automatic starts (seconds)" type="number" min={0} max={1800} step={1}
            value={settings.gapSeconds} aria-describedby="auto-start-gap-help"
            disabled={!configData || !configData.auto_dispatch_enabled || !isSuperadmin}
            error={validGap ? undefined : 'Enter a whole number from 0 to 1800.'}
            onChange={e => setSettings(s => ({ ...s, gapSeconds: e.target.value }))} />
          <p id="auto-start-gap-help" className="text-xs text-[var(--brand-text-muted)] mt-2">
            {configData?.auto_dispatch_enabled === false && 'Automatic dispatch is off. '}
            When several printers are ready at once, ODIN starts them this far apart so they do not all heat together.
            Starts you make by hand are never delayed. Set to 0 to turn the wait off. ODIN checks for waiting printers once a minute.
          </p>
        </div>
        <MaterialRoutingSetting saved={configData?.scheduler_material_mode as string | undefined} />
      </div>

      {/* Attended hours: when someone is at the printers */}
      <AttendedHoursSetting config={configData} />

      {/* Job Approval Workflow */}
      {lic.hasFeature('job_approval') && <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <CheckCircle size={18} className="text-[var(--brand-primary)]" />
          <h2 id="settings-approval" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">Job Approval Workflow</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          When enabled, viewer-role users (students) must have their print jobs approved by an operator or admin (teacher) before they can be scheduled. Operators and admins bypass approval.
        </p>
        <ApprovalToggle />
        <p className="text-xs text-[var(--brand-text-muted)] mt-2">Saves automatically when toggled.</p>
      </div>}

      {/* Interface Mode */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <SettingsIcon size={18} className="text-[var(--brand-primary)]" />
          <h2 id="settings-interface" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">Interface Mode</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          Simple mode hides advanced features like Orders, Products, Analytics, and Maintenance for a cleaner sidebar.
        </p>
        <div className="flex gap-3">
          <button
            onClick={() => toggleUiMode('simple')}
            className={`flex-1 px-4 py-3 rounded-md border text-sm font-medium transition-colors ${
              uiMode === 'simple'
                ? 'bg-[var(--brand-primary)]/20 border-[var(--brand-primary)] text-[var(--brand-primary)]'
                : 'bg-[var(--brand-input-bg)] border-[var(--brand-card-border)] text-[var(--brand-text-secondary)] hover:border-[var(--brand-card-border)]'
            }`}
          >
            <div className="font-semibold mb-1">Simple</div>
            <div className="text-xs opacity-70">Essential features only</div>
            {uiMode === 'advanced' && <div className="text-xs text-amber-400/70 mt-1">Vigil AI settings tab will be hidden</div>}
          </button>
          <button
            onClick={() => toggleUiMode('advanced')}
            className={`flex-1 px-4 py-3 rounded-md border text-sm font-medium transition-colors ${
              uiMode === 'advanced'
                ? 'bg-[var(--brand-primary)]/20 border-[var(--brand-primary)] text-[var(--brand-primary)]'
                : 'bg-[var(--brand-input-bg)] border-[var(--brand-card-border)] text-[var(--brand-text-secondary)] hover:border-[var(--brand-card-border)]'
            }`}
          >
            <div className="font-semibold mb-1">Advanced</div>
            <div className="text-xs opacity-70">All features visible</div>
          </button>
        </div>
      </div>
      {/* Education Mode */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <SettingsIcon size={18} className="text-blue-400" />
          <h2 id="settings-education" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">Education Mode</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          When enabled, commerce features (Orders, Products, Consumables) are hidden from the sidebar and UI. Ideal for educational environments that don't need e-commerce functionality.
        </p>
        <EducationModeToggle />
        <p className="text-xs text-[var(--brand-text-muted)] mt-2">Saves automatically when toggled. Users may need to refresh their browser.</p>
      </div>

      {/* Network — merged into General tab */}
      <NetworkSection />

      {/* Save Button - General */}
      <div className="flex items-center gap-4">
        <Button id="save-scheduling" variant="primary" icon={Save} loading={saveSettings.isPending} disabled={!validGap} onClick={handleSave}>
          Save Scheduling Settings
        </Button>
        {saved && (
          <span className="flex items-center gap-1 text-green-400 text-sm">
            <CheckCircle size={14} /> Settings saved!
          </span>
        )}
      </div>

    </div>
  )
}
