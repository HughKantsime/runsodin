import { useTranslation } from '../../contexts/I18nContext'
import { english, type Translate } from '../../i18n/translate'
import PageState from '../ui/PageState'
import { useState, useEffect, useId } from 'react'
import { ServerCrash, WifiOff, Play, Bell, Mail, Save, CheckCircle, AlertTriangle, RefreshCw, XCircle, Wrench, FileText, XOctagon, Thermometer, ListPlus, SkipForward } from 'lucide-react'
import usePushNotifications from '../../hooks/usePushNotifications'
import { alertPreferences, smtpConfig, pushKeys, pushTest, describePushTestDevice } from '../../api'
import { getCurrentUser } from '../../permissions'
import toast from 'react-hot-toast'
import { useLicense } from '../../LicenseContext'
import type { SmtpConfig } from '../../types'
import { Button, Input, Select, Card, Textarea } from '../ui'
import TemperatureAlertsCard from './TemperatureAlertsCard'
import { FarmAlertQuietHours } from './AlertQuietHoursZone'
import OfflineAlertDelay from './OfflineAlertDelay'
import PauseRemindersCard from './PauseRemindersCard'
import { microsoftMailCommands } from './microsoftMailCommands'

// The mail endpoints return fixed, customer-safe messages in English.
function mailError(message: string, t: Translate) {
  if (message === english('notify.smtp_tls_failed')) return t('notify.smtp_tls_failed')
  if (message === english('notify.smtp_implicit_timeout')) return t('notify.smtp_implicit_timeout')
  if (message === english('notify.smtp_certificate_expired')) return t('notify.smtp_certificate_expired')
  if (message === english('notify.smtp_certificate_name')) return t('notify.smtp_certificate_name')
  if (message === english('notify.smtp_certificate_issuer')) return t('notify.smtp_certificate_issuer')
  if (message === english('notify.smtp_certificate_failed')) return t('notify.smtp_certificate_failed')
  if (message === english('notify.smtp_certificate_pem')) return t('notify.smtp_certificate_pem')
  return message
}

function MicrosoftMailSetup({ clientId, mailbox }: { clientId: string; mailbox: string }) {
  const { t } = useTranslation()
  const commands = microsoftMailCommands(clientId, mailbox)
  return (
    <div className="min-w-0 space-y-2 text-sm [overflow-wrap:anywhere]">
      <h3 className="font-semibold">{t('notify.set_up_microsoft_365')}</h3>
      <p>{t('notify.ask_your_microsoft_365_administrator_to_follow')}</p>
      <ol className="list-decimal pl-5 space-y-2">
        <li>{t('notify.register_app').split('{permission}')[0]}<code>SMTP.SendAsApp</code>{t('notify.register_app').split('{permission}')[1]}</li>
        <li>{t('notify.in_exchange_online_powershell_register_the_app')}
          <code className="block mt-1 whitespace-normal">{commands.register}</code>
        </li>
        <li>{t('notify.give_the_service_principal_access_to_the')}
          <code className="block mt-1 whitespace-normal">{commands.grant}</code>
        </li>
        <li>{t('notify.allow_smtp_for_the_mailbox')}
          <code className="block mt-1 whitespace-normal">{commands.allow}</code>
        </li>
      </ol>
    </div>
  )
}

function FirstLayerSupport() {
  const { t } = useTranslation()
  const [printers, setPrinters] = useState<Awaited<ReturnType<typeof alertPreferences.firstLayerSupport>> | null>([])
  useEffect(() => {
    let active = true
    alertPreferences.firstLayerSupport().then(data => {
      if (active) setPrinters(Array.isArray(data) ? data : null)
    }).catch(() => {
      if (active) setPrinters(null)
    })
    return () => { active = false }
  }, [])
  const style = 'mt-1 ml-6 text-xs text-[var(--brand-text-secondary)]'
  if (!printers) return <p className={style}>{t('notify.printer_layer_information_could_not_be_loaded')}</p>
  const types = new Set(['yes', 'slicer', 'no', ...printers.map(p => p.support)])
  return Array.from(types, support => {
    const group = printers.filter(p => p.support === support).map(p => p.name)
    if (!group.length) return null
    const names = group.join(t.locale === 'ja' ? '、' : ', ')
    const line = support === 'yes' ? t('notify.works_on_names', { names })
      : support === 'slicer' ? t('notify.needs_layer_information_from_the_slicer_names', { names })
        : support === 'no' ? t('notify.not_available_the_printer_does_not_report', { names })
          : support + ': ' + names
    return <p key={support} className={style}>{line}</p>
  })
}

export default function NotificationsTab() {
  const { t } = useTranslation()
  const descriptionId = useId()
  const lic = useLicense()
  const emailAvailable = lic.hasFeature('email_notifications')
  const { isSupported: pushSupported, isSubscribed: pushSubscribed, permission: pushPermission,
          loading: pushLoading, subscribe: subscribePush, unsubscribe: unsubscribePush } = usePushNotifications()

  const [alertPrefs, setAlertPrefs] = useState([])
  const [alertPrefsLoading, setAlertPrefsLoading] = useState(true)
  const [alertPrefsSaved, setAlertPrefsSaved] = useState(false)
  const [alertPrefsError, setAlertPrefsError] = useState(null)

  // Load alert preferences
  useEffect(() => {
    const loadAlertPrefs = async () => {
      try {
        const data = await alertPreferences.get()
        // Backfill newly supported alert types when older servers omit them.
        const types = ['print_started', 'print_complete', 'print_failed', 'print_paused', 'print_cancelled', 'printer_error', 'printer_offline', 'spool_low', 'maintenance_overdue', 'bed_cooled', 'first_layer_done', 'queue_added', 'queue_skipped', 'queue_failed_start', 'system']
        const prefs = types.map(type => {
          const existing = data.find(p => p.alert_type.toLowerCase() === type)
          return existing ? { ...existing, alert_type: type } : { alert_type: type, in_app: !['print_started', 'first_layer_done'].includes(type), browser_push: ['print_paused', 'print_cancelled', 'printer_error', 'printer_offline'].includes(type), email: false, threshold_value: type === 'spool_low' ? 100 : null }
        })
        setAlertPrefs(prefs)
      } catch (err) {
        console.error('Failed to load alert preferences:', err)
        // Set defaults if no prefs exist
        setAlertPrefs([
          { alert_type: 'print_started', in_app: false, browser_push: false, email: false, threshold_value: null },
          { alert_type: 'print_complete', in_app: true, browser_push: false, email: false, threshold_value: null },
          { alert_type: 'print_paused', in_app: true, browser_push: true, email: false, threshold_value: null },
          { alert_type: 'print_cancelled', in_app: true, browser_push: true, email: false, threshold_value: null },
          { alert_type: 'print_failed', in_app: true, browser_push: true, email: false, threshold_value: null },
          { alert_type: 'printer_error', in_app: true, browser_push: true, email: false, threshold_value: null },
          { alert_type: 'printer_offline', in_app: true, browser_push: true, email: false, threshold_value: null },
          { alert_type: 'spool_low', in_app: true, browser_push: false, email: false, threshold_value: 100 },
          { alert_type: 'maintenance_overdue', in_app: true, browser_push: false, email: false, threshold_value: null },
          { alert_type: 'first_layer_done', in_app: false, browser_push: false, email: false, threshold_value: null },
          { alert_type: 'bed_cooled', in_app: true, browser_push: false, email: false, threshold_value: 40 },
          { alert_type: 'queue_added', in_app: false, browser_push: false, email: false, threshold_value: null },
          { alert_type: 'queue_skipped', in_app: true, browser_push: false, email: false, threshold_value: null },
          { alert_type: 'queue_failed_start', in_app: true, browser_push: true, email: false, threshold_value: null },
          { alert_type: 'system', in_app: true, browser_push: false, email: false, threshold_value: null },
        ])
      } finally {
        setAlertPrefsLoading(false)
      }
    }
    loadAlertPrefs()
  }, [])

  const toggleAlertPref = (alertType, field) => {
    setAlertPrefs(prev => prev.map(p =>
      (p.alert_type === alertType || p.alert_type === alertType.toUpperCase())
        ? { ...p, [field]: !p[field] }
        : p
    ))
  }

  const setThreshold = (alertType, value) => {
    setAlertPrefs(prev => prev.map(p =>
      (p.alert_type === alertType || p.alert_type === alertType.toUpperCase())
        ? { ...p, threshold_value: value }
        : p
    ))
  }

  const saveAlertPrefs = async () => {
    try {
      setAlertPrefsError(null)
      await alertPreferences.update(alertPrefs)
      setAlertPrefsSaved(true)
      setTimeout(() => setAlertPrefsSaved(false), 3000)
    } catch (err) {
      setAlertPrefsError(t('notify.failed_to_save_alert_preferences'))
      console.error(err)
    }
  }

  const alertTypeLabels = {
    'print_started': { label: t('alert_type.print_started'), desc: t('notify.when_a_printer_begins_a_print_whether'), icon: Play, color: 'var(--status-printing)' },
    'print_complete':      { label: t('alerts.print_complete'),       desc: t('notify.when_a_print_job_finishes_successfully'),          icon: CheckCircle,    color: 'var(--status-completed)' },
    'print_paused':        { label: t('notify.print_paused'),         desc: t('notify.when_a_print_pauses_including_before_printing'), icon: AlertTriangle,  color: 'var(--status-failed)' },
    'print_cancelled':     { label: t('notify.print_cancelled'),      desc: t('notify.when_a_printer_or_user_cancels_a'),         icon: XCircle,        color: 'var(--status-warning)' },
    'print_failed':        { label: t('alerts.print_failed'),         desc: t('notify.when_a_print_fails_or_errors_out'),                icon: XCircle,        color: 'var(--status-failed)' },
    'printer_error':      { label: t('alert_type.printer_error'), desc: t('notify.a_printer_reports_an_error_a_temperature'), icon: AlertTriangle, color: 'var(--status-failed)' },
    'printer_offline': { label: t('alert_type.printer_offline'), desc: t('notify.when_a_printer_stops_reporting'), icon: WifiOff, color: 'var(--status-warning)' },
    'spool_low':           { label: t('alerts.spool_low'),            desc: t('notify.when_filament_drops_below_threshold'),             icon: AlertTriangle,  color: 'var(--status-warning)' },
    'maintenance_overdue': { label: t('alerts.maintenance_due'),      desc: t('notify.when_printer_maintenance_is_overdue'),             icon: Wrench,         color: 'var(--brand-text-muted)' },
    'job_submitted':       { label: t('notify.job_submitted'),        desc: t('notify.when_a_user_submits_a_job_for'),          icon: FileText,       color: 'var(--brand-text-muted)' },
    'job_approved':        { label: t('notify.job_approved'),         desc: t('notify.when_a_submitted_job_is_approved'),                icon: CheckCircle,    color: 'var(--status-printing)' },
    'job_rejected':        { label: t('notify.job_rejected'),         desc: t('notify.when_a_submitted_job_is_rejected'),                icon: XOctagon,       color: 'var(--status-failed)' },
    'first_layer_done': { label: t('alert_type.first_layer_done'), desc: t('notify.when_a_print_starts_its_second_layer'), icon: CheckCircle, color: 'var(--status-printing)' },
    'bed_cooled':          { label: t('notify.bed_cooled'),           desc: t('notify.when_the_bed_cools_below_the_set'),  icon: Thermometer,    color: 'var(--status-printing)' },
    'queue_added':         { label: t('notify.job_queued'),           desc: t('notify.when_a_job_enters_the_print_queue'),               icon: ListPlus,       color: 'var(--brand-text-muted)' },
    'queue_skipped':       { label: t('notify.job_skipped'),          desc: t('notify.when_a_job_is_skipped_filament_printer'), icon: SkipForward,   color: 'var(--brand-text-muted)' },
    'queue_failed_start':  { label: t('notify.job_failed_to_start'),  desc: t('notify.when_a_job_fails_to_dispatch_to'),         icon: AlertTriangle,  color: 'var(--status-failed)' },
    'system': { label: t('alert_type.system'), desc: t('notify.system_alerts'), icon: ServerCrash, color: 'var(--status-warning)' },
  }

  const normalizeType = (type) => type.toLowerCase()

  // SMTP config state
  const [smtp, setSmtp] = useState<SmtpConfig>({
    auth: 'password', enabled: false, host: '', port: 587, use_tls: true, username: '', password: '',
    encryption: 'starttls', verify_certificate: true, ca_certificate: '',
    tenant_id: '', client_id: '', client_secret: '', from_address: '', base_url: '',
  })
  const [savedCertificate, setSavedCertificate] = useState({ verify: true as boolean | undefined, pem: '' })
  const [encryptionChosen, setEncryptionChosen] = useState(false)
  const verifyCertificate = smtp.verify_certificate ?? (smtp.encryption === 'implicit')
  const [passwordSet, setPasswordSet] = useState(false)
  const [savedApp, setSavedApp] = useState<{ tenant: string; client: string } | null>(null)
  const [smtpDirty, setSmtpDirty] = useState(false)
  const [smtpSaving, setSmtpSaving] = useState(false)
  const microsoft = smtp.auth === 'microsoft365'
  const secretSet = savedApp?.tenant === smtp.tenant_id.trim() && savedApp?.client === smtp.client_id.trim()
  const [smtpLoading, setSmtpLoading] = useState(true)
  const [smtpSaved, setSmtpSaved] = useState(false)
  const [smtpError, setSmtpError] = useState<string | null>(null)
  const [smtpTesting, setSmtpTesting] = useState(false)
  const [smtpTestResult, setSmtpTestResult] = useState<{ success: boolean; message: string } | null>(null)
  const [showSmtpPassword, setShowSmtpPassword] = useState(false)

  useEffect(() => {
    const loadSmtp = async () => {
      try {
        const data = await smtpConfig.get()
        setEncryptionChosen(!!data.encryption_stored)
        const verify = data.verify_certificate_inferred ? undefined : data.verify_certificate ?? undefined
        setSavedCertificate({ verify, pem: data.ca_certificate || '' })
        setPasswordSet(!!data.password_set)
        if (data.client_secret_set) setSavedApp({ tenant: data.tenant_id, client: data.client_id })
        setSmtp({
          auth: data.auth || 'password',
          tenant_id: data.tenant_id || '',
          client_id: data.client_id || '',
          client_secret: '',
          use_tls: data.use_tls ?? true,
          encryption: data.encryption ?? (data.port === 465 ? 'implicit' : 'starttls'),
          verify_certificate: verify,
          ca_certificate: data.ca_certificate || '',
          enabled: data.enabled || false,
          host: data.host || '',
          port: data.port || 587,
          username: data.username || '',
          password: '',
          // Blank means the mailbox itself, so a changed mailbox is not sent as the old one.
          from_address: data.auth === 'microsoft365' && data.from_address === data.username ? '' : data.from_address || '',
          // Password-reset links need the address users open ODIN at; suggest this page's origin.
          base_url: data.base_url || window.location.origin,
        })
      } catch (err) {
        console.error('Failed to load SMTP config:', err)
      } finally {
        setSmtpLoading(false)
      }
    }
    loadSmtp()
  }, [])

  const editSmtp = (changes: Partial<SmtpConfig>) => {
    setSmtp(s => ({ ...s, ...changes }))
    setSmtpDirty(true)
    setSmtpSaved(false)
    setSmtpTestResult(null)
    setSmtpError(null)
  }

  const editSmtpPort = (port: number) => {
    if (!encryptionChosen) {
      editSmtp({ port, encryption: port === 465 ? 'implicit' : 'starttls' })
    } else {
      editSmtp({ port })
    }
  }

  const saveSmtp = async () => {
    try {
      setSmtpSaving(true)
      setSmtpError(null)
      setSmtpTestResult(null)
      const { auth, enabled, username, from_address, base_url, host, port, use_tls, password,
        tenant_id, client_id, client_secret, verify_certificate, ca_certificate } = smtp
      await smtpConfig.update({
        auth, enabled, username, from_address, base_url,
        ...(microsoft ? { tenant_id, client_id, client_secret: client_secret || undefined }
          : { host, port, use_tls, encryption: use_tls ? smtp.encryption : undefined, password: password || undefined,
            verify_certificate: verify_certificate === savedCertificate.verify ? undefined : verify_certificate,
            ca_certificate: ca_certificate === savedCertificate.pem ? undefined : ca_certificate }),
      })
      setPasswordSet(!microsoft && (!!password || passwordSet))
      const tenant = tenant_id.trim(), client = client_id.trim()
      setSavedApp(microsoft && (client_secret || secretSet) ? { tenant, client } : null)
      setSmtp(s => ({ ...s, password: '', client_secret: '',
        ...(microsoft ? { tenant_id: tenant, client_id: client, username: username.trim(),
          use_tls: true, encryption: 'starttls' as const, verify_certificate: true, ca_certificate: '',
          from_address: from_address.trim() === username.trim() ? '' : from_address.trim() }
          : { from_address: from_address.trim() || username.trim() }) }))
      setSavedCertificate(microsoft ? { verify: true, pem: '' } : { verify: verify_certificate, pem: ca_certificate })
      setEncryptionChosen(!microsoft && use_tls)
      setShowSmtpPassword(false)
      setSmtpDirty(false)
      setSmtpSaved(true)
      setTimeout(() => setSmtpSaved(false), 3000)
    } catch (err) {
      setSmtpError(err instanceof Error ? t('notify.smtp_save_detail', { message: mailError(err.message, t) }) : t('notify.failed_to_save_smtp_configuration'))
    } finally {
      setSmtpSaving(false)
    }
  }

  const testEmail = async () => {
    try {
      setSmtpTesting(true)
      setSmtpTestResult(null)
      const result = await smtpConfig.testEmail()
      setSmtpTestResult({ success: true, message: result.message || t('notify.test_email_sent') })
    } catch (err) {
      const message = err instanceof Error ? mailError(err.message, t) : t('notify.failed_to_send_test_email')
      setSmtpTestResult({ success: false, message })
    } finally {
      setSmtpTesting(false)
    }
  }

  const currentUser = getCurrentUser()
  const isSuperadmin = currentUser?.role === 'admin' && !currentUser?.group_id
  const [rotating, setRotating] = useState(false)
  const rotatePushKeys = async () => {
    if (!window.confirm(t('notify.rotate_confirm'))) return
    setRotating(true)
    try {
      const result = await pushKeys.rotate()
      toast.success(t('notify.rotated', { count: result.subscriptions_invalidated }))
      if (pushSubscribed) await subscribePush()
    } catch (err: any) {
      toast.error(t('notify.push_key_rotation_failed_error', { error: err?.message || t('common.unknown_error') }))
    } finally {
      setRotating(false)
    }
  }

  const isAdmin = currentUser?.role === 'admin'
  const [phoneTesting, setPhoneTesting] = useState(false)
  const [phoneTestLines, setPhoneTestLines] = useState<string[] | null>(null)
  const sendPhoneTest = async () => {
    setPhoneTesting(true)
    setPhoneTestLines(null)
    try {
      const result = await pushTest.send()
      setPhoneTestLines(result.devices.length
        ? result.devices.map(device => describePushTestDevice(device, t))
        : [t('notify.no_phones_are_registered_to_your_account')])
    } catch (err: any) {
      setPhoneTestLines([t('notify.test_failed_error', { error: err?.message || t('common.unknown_error') })])
    } finally {
      setPhoneTesting(false)
    }
  }

  return (
    <div className="max-w-4xl [overflow-wrap:anywhere]">
      {/* Phone (ODIN app) test notification: not gated on browser push support, so it works from iOS Safari */}
      {isAdmin && (
        <div className="mb-6 p-4 bg-[var(--brand-card-bg)] rounded-md">
          <div className="flex items-center justify-between max-sm:flex-wrap max-sm:gap-3 gap-3">
            <div>
              <h4 className="font-medium">{t('notify.phone_notifications')}</h4>
              <p className="text-sm text-[var(--brand-text-secondary)] mt-1">{t('notify.send_a_test_notification_to_each_phone')}</p>
            </div>
            <Button variant="secondary" loading={phoneTesting} onClick={sendPhoneTest}>{t('notify.send_test_notification')}</Button>
          </div>
          {phoneTestLines && (
            <ul className="mt-3 space-y-1 text-sm" role="status">
              {phoneTestLines.map((line, i) => <li key={i}>{line}</li>)}
            </ul>
          )}
        </div>
      )}
      {/* Push Notification Status */}
      {pushSupported && (
        <div className="mb-6 p-4 bg-[var(--brand-card-bg)] rounded-md">
          <div className="flex items-center justify-between max-sm:flex-wrap max-sm:gap-3">
            <div>
              <h4 className="font-medium">{t('notify.browser_push_notifications')}</h4>
              <p className="text-sm text-[var(--brand-text-secondary)] mt-1">
                {pushSubscribed
                  ? t('notify.push_notifications_are_enabled_for_this_browser')
                  : pushPermission === 'denied'
                    ? t('notify.push_notifications_are_blocked_enable_in_browser')
                    : t('notify.enable_to_receive_alerts_even_when_the')}
              </p>
            </div>
            <Button
              variant={pushSubscribed ? 'tertiary' : 'primary'}
              loading={pushLoading}
              disabled={pushPermission === 'denied'}
              onClick={() => pushSubscribed ? unsubscribePush() : subscribePush()}
            >
              {pushSubscribed ? t('notify.disable_push') : t('notify.enable_push')}
            </Button>
          </div>
          {isSuperadmin && (
            <div className="mt-3 flex items-center justify-between max-sm:flex-wrap max-sm:gap-3 border-t border-[var(--brand-card-border)] pt-3">
              <p className="text-xs text-[var(--brand-text-muted)]">{t('notify.rotating_the_push_keys_signs_out_every')}</p>
              <Button variant="tertiary" size="sm" loading={rotating} onClick={rotatePushKeys}>{t('notify.rotate_push_keys')}</Button>
            </div>
          )}
        </div>
      )}


      {isSuperadmin && <FarmAlertQuietHours />}

      {/* Alert Preferences */}
      <Card padding="lg" className="mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <Bell size={18} className="text-[var(--brand-primary)]" />
          <h2 className="text-lg md:text-xl font-display font-semibold">{t('notify.alert_preferences')}</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          {t('notify.choose_how_you_want_to_be_notified')}
        </p>

        {alertPrefsLoading ? (
          <PageState kind="loading" className="text-center text-[var(--brand-text-secondary)] py-6 text-sm">{t('notify.loading_preferences')}</PageState>
        ) : (
          <>
            <span id={`${descriptionId}-push`} className="sr-only">{t('notify.requires_browser_push_setup')}</span>

            {/* Header row */}
            <div className="hidden md:grid md:grid-cols-[1fr_80px_80px_80px] gap-3 mb-2 px-3">
              <div className="text-xs text-[var(--brand-text-muted)] uppercase tracking-wider">{t('notify.alert_type')}</div>
              <div className="text-xs text-[var(--brand-text-muted)] uppercase tracking-wider text-center">{t('notify.in_app')}</div>
              <div className="text-xs text-[var(--brand-text-muted)] uppercase tracking-wider text-center">{t('notify.push')}</div>
              <div className="text-xs text-[var(--brand-text-muted)] uppercase tracking-wider text-center">{t('notify.email')}</div>
            </div>

            <div className="space-y-2">
              {alertPrefs.map((pref) => {
                const typeKey = normalizeType(pref.alert_type)
                const meta = Object.prototype.hasOwnProperty.call(alertTypeLabels, typeKey) ? alertTypeLabels[typeKey] : { label: pref.alert_type, desc: '', icon: Bell, color: 'var(--brand-text-muted)' }
                const AlertIcon = meta.icon
                return (
                  <div key={typeKey} className="bg-[var(--brand-card-bg)] rounded-md p-3">
                    <div className="md:grid md:grid-cols-[1fr_80px_80px_80px] gap-3 items-center">
                      {/* Label */}
                      <div>
                        <div className="flex items-center gap-2">
                          <AlertIcon size={14} style={{ color: meta.color }} />
                          <span className="text-sm font-medium">{meta.label}</span>
                        </div>
                        <p className="text-xs text-[var(--brand-text-muted)] mt-0.5 ml-6 md:ml-0">{meta.desc}</p>
                      </div>

                      {/* Toggles */}
                      <div className="flex md:justify-center items-center gap-4 md:gap-0 mt-2 md:mt-0 ml-6 md:ml-0">
                        <span className="text-xs text-[var(--brand-text-muted)] md:hidden mr-1">{t('notify.in_app')}</span>
                        <button
                          type="button"
                          role="switch"
                          aria-checked={pref.in_app}
                          aria-label={t('notify.in_app_alerts_for_label', { label: meta.label })}
                          onClick={() => toggleAlertPref(pref.alert_type, 'in_app')}
                          className={`w-10 h-5 rounded-full transition-colors relative ${pref.in_app ? 'bg-[var(--brand-primary)]' : 'bg-[var(--brand-surface)]'}`}
                        >
                          <span className={`absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform ${pref.in_app ? 'left-5' : 'left-0.5'}`} />
                        </button>
                      </div>

                      <div className="flex md:justify-center items-center gap-4 md:gap-0 mt-1 md:mt-0 ml-6 md:ml-0">
                        <span className="text-xs text-[var(--brand-text-muted)] md:hidden mr-1">{t('notify.push')}</span>
                        <button
                          type="button"
                          role="switch"
                          aria-checked={pref.browser_push}
                          aria-label={t('notify.push_alerts_for_label', { label: meta.label })}
                          aria-describedby={`${descriptionId}-push`}
                          onClick={() => toggleAlertPref(pref.alert_type, 'browser_push')}
                          className={`w-10 h-5 rounded-full transition-colors relative ${pref.browser_push ? 'bg-[var(--brand-primary)]' : 'bg-[var(--brand-surface)]'}`}
                          title={t('notify.requires_browser_push_setup')}
                        >
                          <span className={`absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform ${pref.browser_push ? 'left-5' : 'left-0.5'}`} />
                        </button>
                      </div>

                      <div className="flex md:justify-center items-center gap-4 md:gap-0 mt-1 md:mt-0 ml-6 md:ml-0">
                        <span className="text-xs text-[var(--brand-text-muted)] md:hidden mr-1">{t('notify.email')}</span>
                        <button
                          type="button"
                          role="switch"
                          disabled={!emailAvailable}
                          aria-checked={emailAvailable && pref.email}
                          aria-label={t('notify.email_alerts_for_label', { label: meta.label })}
                          aria-describedby={`${descriptionId}-email`}
                          onClick={() => toggleAlertPref(pref.alert_type, 'email')}
                          className={`w-10 h-5 rounded-full transition-colors relative ${emailAvailable && pref.email ? 'bg-[var(--brand-primary)]' : 'bg-[var(--brand-surface)]'}`}
                          title={emailAvailable ? t('notify.requires_smtp_configuration') : t('notify.email_alerts_are_not_part_of_this')}
                        >
                          <span className={`absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform ${emailAvailable && pref.email ? 'left-5' : 'left-0.5'}`} />
                        </button>
                      </div>
                    </div>

                    {typeKey === 'first_layer_done' && <FirstLayerSupport />}
                    {typeKey === 'printer_offline' && isAdmin && <OfflineAlertDelay editable={isSuperadmin} />}
                    {typeKey === 'print_paused' && <PauseRemindersCard editable={isAdmin} />}

                    {/* Threshold for spool_low */}
                    {typeKey === 'spool_low' && (
                      <div className="mt-3 pt-3 border-t border-[var(--brand-border)] ml-6 md:ml-0">
                        <div className="flex items-center gap-3 flex-wrap">
                          <label className="text-xs text-[var(--brand-text-secondary)] whitespace-nowrap max-sm:whitespace-normal">{t('notify.label_threshold', { label: meta.label })}</label>
                          <input aria-label={t('notify.threshold_input', { label: meta.label })}
                            aria-describedby={`${descriptionId}-spool-low`}
                            type="range"
                            min="50"
                            max="500"
                            step="25"
                            value={pref.threshold_value || 100}
                            onChange={(e) => setThreshold(pref.alert_type, parseInt(e.target.value))}
                            className="flex-1 min-w-20 accent-[var(--brand-primary)] max-w-[200px]"
                          />
                          <span className="text-sm font-mono text-[var(--brand-primary)] w-14 text-right">{pref.threshold_value || 100}g</span>
                        </div>
                        <p id={`${descriptionId}-spool-low`} className="mt-1 text-xs text-[var(--brand-text-secondary)]">
                          {t('notify.spool_low_threshold_help')}
                        </p>
                      </div>
                    )}
                  </div>
                )
              })}
            </div>

            <div className="flex items-center gap-4 mt-4 flex-wrap">
              <Button variant="primary" icon={Save} onClick={saveAlertPrefs}>
                {t('notify.save_preferences')}
              </Button>
              {alertPrefsSaved && (
                <span className="flex items-center gap-1 text-green-400 text-sm">
                  <CheckCircle size={14} /> {t('notify.preferences_saved')}
                </span>
              )}
              {alertPrefsError && (
                <span className="flex items-center gap-1 text-red-400 text-sm">
                  <AlertTriangle size={14} /> {alertPrefsError}
                </span>
              )}
            </div>

            <p className="text-xs text-[var(--brand-text-muted)] mt-3">
              {t('notify.push_notifications_require_browser_permission')} <span id={`${descriptionId}-email`}>{emailAvailable ? t('notify.email_notifications_require_smtp_configuration_below') : t('notify.email_alerts_are_not_part_of_this')}</span>
            </p>
          </>
        )}
      </Card>

      {isSuperadmin && <TemperatureAlertsCard />}

      {/* SMTP Email Configuration — merged into Notifications tab */}
      {emailAvailable && <>
      <Card padding="lg" className="mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <Mail size={18} className="text-[var(--brand-primary)]" />
          <h2 className="text-lg md:text-xl font-display font-semibold">{t('notify.email_notifications_smtp')}</h2>
          <button
            type="button"
            role="switch"
            aria-checked={smtp.enabled}
            aria-label={t('notify.smtp_switch')}
            disabled={smtpSaving || smtpTesting}
            onClick={() => editSmtp({ enabled: !smtp.enabled })}
            className={`ml-auto shrink-0 w-10 h-5 rounded-full transition-colors relative ${smtp.enabled ? 'bg-[var(--brand-primary)]' : 'bg-[var(--brand-surface)]'}`}
          >
            <span className={`absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform ${smtp.enabled ? 'left-5' : 'left-0.5'}`} />
          </button>
        </div>

        {smtpLoading ? (
          <PageState kind="loading" className="text-center text-[var(--brand-text-secondary)] py-6 text-sm">{t('common.loading')}</PageState>
        ) : (
          <>
            <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
              {t('notify.configure_an_smtp_server_to_receive_alert')}
              {!smtp.enabled && t('notify.enable_the_toggle_above_to_activate_email')}
            </p>

            <div ref={node => { node?.toggleAttribute('inert', !smtp.enabled || smtpSaving || smtpTesting) }}
              className={`space-y-3 ${!smtp.enabled ? 'opacity-50 pointer-events-none' : ''}`}>
              <Select label={t('notify.sign_in_with')} value={smtp.auth} onChange={e => {
                editSmtp({ auth: e.target.value === 'microsoft365' ? 'microsoft365' : 'password', password: '', client_secret: '' })
                setShowSmtpPassword(false)
              }}>
                <option value="password">{t('notify.username_and_password')}</option>
                <option value="microsoft365">Microsoft 365</option>
              </Select>
              {microsoft ? (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <Input label={t('notify.directory_tenant_id')} value={smtp.tenant_id}
                    onChange={e => editSmtp({ tenant_id: e.target.value })} />
                  <Input label={t('notify.application_client_id')} value={smtp.client_id}
                    onChange={e => editSmtp({ client_id: e.target.value })} />
                  <Input label={t('shopify.client_secret')} type="password" autoComplete="new-password" value={smtp.client_secret}
                    placeholder={secretSet ? t('notify.leave_blank_to_keep_the_saved_secret') : t('notify.enter_the_secret_value')}
                    onChange={e => editSmtp({ client_secret: e.target.value })} />
                  <Input label={t('notify.mailbox')} type="email" value={smtp.username}
                    onChange={e => editSmtp({ username: e.target.value })} />
                </div>
              ) : (
                <>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <Input
                      label={t('notify.smtp_host')}
                      type="text"
                      value={smtp.host}
                      onChange={(e) => editSmtp({ host: e.target.value })}
                      placeholder="smtp.gmail.com"
                    />
                    <Input
                      label={t('notify.port')}
                      type="number"
                      value={smtp.port || ''}
                      onChange={e => editSmtpPort(parseInt(e.target.value) || 0)}
                      onBlur={() => { if (!smtp.port) editSmtpPort(587) }}
                    />
                  </div>
                  {smtp.use_tls && (
                    <div className="space-y-1">
                      <Select label={t('notify.encryption')} value={smtp.encryption}
                        aria-describedby={`${descriptionId}-encryption`}
                        onChange={e => {
                          setEncryptionChosen(true)
                          editSmtp({ encryption: e.target.value === 'implicit' ? 'implicit' : 'starttls' })
                        }}>
                        <option value="starttls">{t('notify.starttls')}</option>
                        <option value="implicit">{t('notify.implicit_tls')}</option>
                      </Select>
                      <p id={`${descriptionId}-encryption`} className="text-sm text-[var(--brand-text-secondary)]">
                        {t('notify.smtp_encryption_ports')}
                      </p>
                    </div>
                  )}

                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <Input
                      label={t('login.username')}
                      type="text"
                      value={smtp.username}
                      onChange={(e) => editSmtp({ username: e.target.value })}
                      placeholder="your@email.com"
                    />
                    <div>
                      <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('login.password')}</label>
                      <div className="relative">
                        <Input aria-label={t('notify.smtp_password')}
                          type={showSmtpPassword ? 'text' : 'password'}
                          value={smtp.password}
                          onChange={(e) => editSmtp({ password: e.target.value })}
                          placeholder={passwordSet ? t('notify.saved') : t('notify.app_password_or_smtp_password')}
                          className="pr-16"
                        />
                        <button
                          type="button"
                          onClick={() => setShowSmtpPassword(!showSmtpPassword)}
                          className="field-action absolute right-2 top-1/2 -translate-y-1/2 text-xs text-[var(--brand-text-secondary)] hover:text-[var(--brand-text-primary)]"
                        >
                          {showSmtpPassword ? t('notify.hide') : t('lane.show')}
                        </button>
                      </div>
                    </div>
                  </div>
                  {smtp.use_tls && (
                    <div className="min-w-0 space-y-2 text-sm [overflow-wrap:anywhere]">
                      <label className="flex min-h-11 items-center gap-2">
                        <input type="checkbox" className="shrink-0" checked={verifyCertificate}
                          aria-describedby={verifyCertificate ? undefined : `${descriptionId}-certificate`}
                          onChange={e => editSmtp({ verify_certificate: e.target.checked })} />
                        <span>{t('notify.check_the_mail_server_s_certificate_recommended')}</span>
                      </label>
                      {verifyCertificate ? (
                        <>
                          <Textarea label={t('notify.certificate_authority_certificate_pem')} rows={4} spellCheck={false}
                            aria-describedby={`${descriptionId}-pem`} className="font-mono"
                            value={smtp.ca_certificate}
                            onChange={e => editSmtp({ ca_certificate: e.target.value })} />
                          <p id={`${descriptionId}-pem`}>{t('notify.only_needed_if_your_mail_server_uses')}</p>
                        </>
                      ) : (
                        <p id={`${descriptionId}-certificate`}>
                          {t('notify.certificate_warning')}
                          {smtp.verify_certificate === undefined && t('notify.turn_the_check_on_save_and_send')}
                        </p>
                      )}
                    </div>
                  )}
                  {smtp.host.trim().toLowerCase() === 'smtp.office365.com' && (
                    <p className="text-sm">{t('notify.microsoft_is_turning_off_password_sign_in')}</p>
                  )}
                </>
              )}

              <Input
                label={microsoft ? t('notify.from_address') : t('notify.smtp_from')}
                type="text"
                value={smtp.from_address}
                onChange={(e) => editSmtp({ from_address: e.target.value })}
                placeholder={microsoft ? t('notify.leave_blank_to_use_the_mailbox') : 'odin@yourdomain.com'}
                wrapperClassName="max-w-md"
              />

              <Input
                label={t('notify.application_url_used_in_password_reset_links')}
                type="url"
                value={smtp.base_url}
                onChange={(e) => editSmtp({ base_url: e.target.value })}
                placeholder="https://odin.example.com"
                wrapperClassName="max-w-md"
              />
              {microsoft && <MicrosoftMailSetup clientId={smtp.client_id.trim()} mailbox={smtp.username.trim()} />}
            </div>

            <div className="flex items-center gap-3 mt-4 flex-wrap">
              <Button variant="primary" icon={Save} loading={smtpSaving} disabled={smtpTesting} onClick={saveSmtp}>
                {t('notify.save_smtp')}
              </Button>
              <Button
                variant="tertiary"
                icon={Mail}
                loading={smtpTesting}
                disabled={!smtp.enabled || smtpDirty || smtpSaving || (!microsoft && !smtp.host)}
                onClick={testEmail}
              >
                {t('notify.send_test_email')}
              </Button>
              {smtpDirty && smtp.enabled && <span className="text-sm">{t('notify.save_changes_before_sending_a_test_email')}</span>}
              {smtpSaved && (
                <span role="status" className="flex items-center gap-1 text-green-400 text-sm">
                  <CheckCircle size={14} /> {t('notify.smtp_saved')}
                </span>
              )}
              {smtpError && (
                <span role="alert" className="flex items-center gap-1 text-red-400 text-sm">
                  <AlertTriangle size={14} /> {smtpError}
                </span>
              )}
            </div>

            {smtpTestResult && (
              <div role="status" className={`mt-3 p-3 rounded-md flex items-center gap-2 [overflow-wrap:anywhere] ${smtpTestResult.success ? 'bg-green-500/10 border border-green-500/30' : 'bg-red-500/10 border border-red-500/30'}`}>
                {smtpTestResult.success ? <CheckCircle size={16} className="text-green-400 shrink-0" /> : <XCircle size={16} className="text-red-400 shrink-0" />}
                <span className={`text-sm ${smtpTestResult.success ? 'text-green-200' : 'text-red-200'}`}>{smtpTestResult.message}</span>
              </div>
            )}

            {!microsoft && (
              <p className="text-xs text-[var(--brand-text-muted)] mt-3">
                {t('notify.for_gmail_use_an_app_password_not')}
              </p>
            )}
          </>
        )}
      </Card>

      </>}
    </div>
  )
}
