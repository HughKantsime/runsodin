import PageState from '../ui/PageState'
import { useState, useEffect, useId } from 'react'
import { WifiOff, Play, Bell, Mail, Save, CheckCircle, AlertTriangle, RefreshCw, XCircle, Wrench, FileText, XOctagon, Thermometer, ListPlus, SkipForward } from 'lucide-react'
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

function MicrosoftMailSetup({ clientId, mailbox }: { clientId: string; mailbox: string }) {
  const commands = microsoftMailCommands(clientId, mailbox)
  return (
    <div className="min-w-0 space-y-2 text-sm [overflow-wrap:anywhere]">
      <h3 className="font-semibold">Set up Microsoft 365</h3>
      <p>Ask your Microsoft 365 administrator to follow these steps. Microsoft’s security defaults block SMTP.</p>
      <ol className="list-decimal pl-5 space-y-2">
        <li>Register an app in Microsoft Entra. Add the Office 365 Exchange Online application permission <code>SMTP.SendAsApp</code> and grant admin consent. Create a client secret and enter its value above.</li>
        <li>In Exchange Online PowerShell, register the app using the object ID from Enterprise applications.
          <code className="block mt-1 whitespace-normal">{commands.register}</code>
        </li>
        <li>Give the service principal access to the mailbox.
          <code className="block mt-1 whitespace-normal">{commands.grant}</code>
        </li>
        <li>Allow SMTP for the mailbox.
          <code className="block mt-1 whitespace-normal">{commands.allow}</code>
        </li>
      </ol>
    </div>
  )
}

const supportLabels = {
  yes: 'Works on',
  slicer: 'Needs layer information from the slicer',
  no: 'Not available (the printer does not report layers)',
} as const

function FirstLayerSupport() {
  const [lines, setLines] = useState<string[]>([])
  useEffect(() => {
    let active = true
    alertPreferences.firstLayerSupport().then(printers => {
      const groups = Object.entries(supportLabels).flatMap(([support, label]) => {
        const names = printers.filter(printer => printer.support === support).map(printer => printer.name)
        return names.length ? [`${label}: ${names.join(', ')}.`] : []
      })
      if (active) setLines(groups)
    }).catch(() => {
      if (active) setLines(['Printer layer information could not be loaded.'])
    })
    return () => { active = false }
  }, [])
  return lines.map(line => <p key={line} className="mt-1 ml-6 text-xs text-[var(--brand-text-secondary)]">{line}</p>)
}

export default function NotificationsTab() {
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
        const types = ['print_started', 'print_complete', 'print_failed', 'print_paused', 'print_cancelled', 'printer_error', 'printer_offline', 'spool_low', 'maintenance_overdue', 'bed_cooled', 'first_layer_done', 'queue_added', 'queue_skipped', 'queue_failed_start']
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
      setAlertPrefsError('Failed to save alert preferences')
      console.error(err)
    }
  }

  const alertTypeLabels = {
    'print_started': { label: 'Print started', desc: 'When a printer begins a print, whether ODIN sent it or it was started at the printer.', icon: Play, color: 'var(--status-printing)' },
    'print_complete':      { label: 'Print Complete',       desc: 'When a print job finishes successfully',          icon: CheckCircle,    color: 'var(--status-completed)' },
    'print_paused':        { label: 'Print Paused',         desc: 'When a print pauses, including before printing', icon: AlertTriangle,  color: 'var(--status-failed)' },
    'print_cancelled':     { label: 'Print Cancelled',      desc: 'When a printer or user cancels a print',         icon: XCircle,        color: 'var(--status-warning)' },
    'print_failed':        { label: 'Print Failed',         desc: 'When a print fails or errors out',                icon: XCircle,        color: 'var(--status-failed)' },
    'printer_error':      { label: 'Printer errors', desc: 'A printer reports an error, a temperature problem, or does not confirm a pause, resume or stop.', icon: AlertTriangle, color: 'var(--status-failed)' },
    'printer_offline': { label: 'Printer offline', desc: 'When a printer stops reporting', icon: WifiOff, color: 'var(--status-warning)' },
    'spool_low':           { label: 'Spool Low',            desc: 'When filament drops below threshold',             icon: AlertTriangle,  color: 'var(--status-warning)' },
    'maintenance_overdue': { label: 'Maintenance Due',      desc: 'When printer maintenance is overdue',             icon: Wrench,         color: 'var(--brand-text-muted)' },
    'job_submitted':       { label: 'Job Submitted',        desc: 'When a user submits a job for approval',          icon: FileText,       color: 'var(--brand-text-muted)' },
    'job_approved':        { label: 'Job Approved',         desc: 'When a submitted job is approved',                icon: CheckCircle,    color: 'var(--status-printing)' },
    'job_rejected':        { label: 'Job Rejected',         desc: 'When a submitted job is rejected',                icon: XOctagon,       color: 'var(--status-failed)' },
    'first_layer_done': { label: 'First layer done', desc: 'When a print starts its second layer. MQTT republishing does not send this alert.', icon: CheckCircle, color: 'var(--status-printing)' },
    'bed_cooled':          { label: 'Bed Cooled',           desc: 'When the bed cools below the set temperature after a print. Printers that report no bed temperature send no alert.',  icon: Thermometer,    color: 'var(--status-printing)' },
    'queue_added':         { label: 'Job Queued',           desc: 'When a job enters the print queue',               icon: ListPlus,       color: 'var(--brand-text-muted)' },
    'queue_skipped':       { label: 'Job Skipped',          desc: 'When a job is skipped (filament/printer mismatch)', icon: SkipForward,   color: 'var(--brand-text-muted)' },
    'queue_failed_start':  { label: 'Job Failed to Start',  desc: 'When a job fails to dispatch to printer',         icon: AlertTriangle,  color: 'var(--status-failed)' },
  }

  const normalizeType = (type) => type.toLowerCase()

  // SMTP config state
  const [smtp, setSmtp] = useState<SmtpConfig>({
    auth: 'password', enabled: false, host: '', port: 587, use_tls: true, username: '', password: '',
    verify_certificate: true, ca_certificate: '',
    tenant_id: '', client_id: '', client_secret: '', from_address: '', base_url: '',
  })
  const [savedCertificate, setSavedCertificate] = useState({ verify: true as boolean | undefined, pem: '' })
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
        setSavedCertificate({ verify: data.verify_certificate ?? undefined, pem: data.ca_certificate || '' })
        setPasswordSet(!!data.password_set)
        if (data.client_secret_set) setSavedApp({ tenant: data.tenant_id, client: data.client_id })
        setSmtp({
          auth: data.auth || 'password',
          tenant_id: data.tenant_id || '',
          client_id: data.client_id || '',
          client_secret: '',
          use_tls: data.use_tls ?? true,
          verify_certificate: data.verify_certificate ?? undefined,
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
          : { host, port, use_tls, password: password || undefined,
            verify_certificate: verify_certificate === savedCertificate.verify ? undefined : verify_certificate,
            ca_certificate: ca_certificate === savedCertificate.pem ? undefined : ca_certificate }),
      })
      setPasswordSet(!microsoft && (!!password || passwordSet))
      const tenant = tenant_id.trim(), client = client_id.trim()
      setSavedApp(microsoft && (client_secret || secretSet) ? { tenant, client } : null)
      setSmtp(s => ({ ...s, password: '', client_secret: '',
        ...(microsoft ? { tenant_id: tenant, client_id: client, username: username.trim(),
          use_tls: true, verify_certificate: true, ca_certificate: '',
          from_address: from_address.trim() === username.trim() ? '' : from_address.trim() }
          : { from_address: from_address.trim() || username.trim() }) }))
      setSavedCertificate(microsoft ? { verify: true, pem: '' } : { verify: verify_certificate, pem: ca_certificate })
      setShowSmtpPassword(false)
      setSmtpDirty(false)
      setSmtpSaved(true)
      setTimeout(() => setSmtpSaved(false), 3000)
    } catch (err) {
      setSmtpError(err instanceof Error ? `Failed to save SMTP configuration: ${err.message}` : 'Failed to save SMTP configuration')
    } finally {
      setSmtpSaving(false)
    }
  }

  const testEmail = async () => {
    try {
      setSmtpTesting(true)
      setSmtpTestResult(null)
      const result = await smtpConfig.testEmail()
      setSmtpTestResult({ success: true, message: result.message || 'Test email sent!' })
    } catch (err) {
      setSmtpTestResult({ success: false, message: err instanceof Error ? err.message : 'Failed to send test email' })
    } finally {
      setSmtpTesting(false)
    }
  }

  const currentUser = getCurrentUser()
  const isSuperadmin = currentUser?.role === 'admin' && !currentUser?.group_id
  const [rotating, setRotating] = useState(false)
  const rotatePushKeys = async () => {
    if (!window.confirm('Rotate the Web Push keys? Every browser must re-enable push.')) return
    setRotating(true)
    try {
      const result = await pushKeys.rotate()
      toast.success(`Push keys rotated; ${result.subscriptions_invalidated} subscription(s) reset`)
      if (pushSubscribed) await subscribePush()
    } catch (err: any) {
      toast.error('Push key rotation failed: ' + (err?.message || 'Unknown error'))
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
        ? result.devices.map(describePushTestDevice)
        : ['No phones are registered to your account. Install the ODIN app, sign in and allow notifications.'])
    } catch (err: any) {
      setPhoneTestLines(['Test failed: ' + (err?.message || 'Unknown error')])
    } finally {
      setPhoneTesting(false)
    }
  }

  return (
    <div className="max-w-4xl">
      {/* Phone (ODIN app) test notification: not gated on browser push support, so it works from iOS Safari */}
      {isAdmin && (
        <div className="mb-6 p-4 bg-[var(--brand-card-bg)] rounded-md">
          <div className="flex items-center justify-between gap-3">
            <div>
              <h4 className="font-medium">Phone Notifications</h4>
              <p className="text-sm text-[var(--brand-text-secondary)] mt-1">Send a test notification to each phone signed in to the ODIN app as you. Quiet hours are ignored.</p>
            </div>
            <Button variant="secondary" loading={phoneTesting} onClick={sendPhoneTest}>Send test notification</Button>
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
          <div className="flex items-center justify-between">
            <div>
              <h4 className="font-medium">Browser Push Notifications</h4>
              <p className="text-sm text-[var(--brand-text-secondary)] mt-1">
                {pushSubscribed
                  ? 'Push notifications are enabled for this browser'
                  : pushPermission === 'denied'
                    ? 'Push notifications are blocked. Enable in browser settings.'
                    : 'Enable to receive alerts even when the tab is closed'}
              </p>
            </div>
            <Button
              variant={pushSubscribed ? 'tertiary' : 'primary'}
              loading={pushLoading}
              disabled={pushPermission === 'denied'}
              onClick={() => pushSubscribed ? unsubscribePush() : subscribePush()}
            >
              {pushSubscribed ? 'Disable Push' : 'Enable Push'}
            </Button>
          </div>
          {isSuperadmin && (
            <div className="mt-3 flex items-center justify-between border-t border-[var(--brand-card-border)] pt-3">
              <p className="text-xs text-[var(--brand-text-muted)]">Rotating the push keys signs out every browser from push; browsers re-register on their next visit.</p>
              <Button variant="tertiary" size="sm" loading={rotating} onClick={rotatePushKeys}>Rotate push keys</Button>
            </div>
          )}
        </div>
      )}


      {isSuperadmin && <FarmAlertQuietHours />}

      {/* Alert Preferences */}
      <Card padding="lg" className="mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <Bell size={18} className="text-[var(--brand-primary)]" />
          <h2 className="text-lg md:text-xl font-display font-semibold">Alert Preferences</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          Choose how you want to be notified for each type of alert.
        </p>

        {alertPrefsLoading ? (
          <PageState kind="loading" className="text-center text-[var(--brand-text-secondary)] py-6 text-sm">Loading preferences...</PageState>
        ) : (
          <>
            <span id={`${descriptionId}-push`} className="sr-only">Requires browser push setup</span>

            {/* Header row */}
            <div className="hidden md:grid md:grid-cols-[1fr_80px_80px_80px] gap-3 mb-2 px-3">
              <div className="text-xs text-[var(--brand-text-muted)] uppercase tracking-wider">Alert Type</div>
              <div className="text-xs text-[var(--brand-text-muted)] uppercase tracking-wider text-center">In-App</div>
              <div className="text-xs text-[var(--brand-text-muted)] uppercase tracking-wider text-center">Push</div>
              <div className="text-xs text-[var(--brand-text-muted)] uppercase tracking-wider text-center">Email</div>
            </div>

            <div className="space-y-2">
              {alertPrefs.map((pref) => {
                const typeKey = normalizeType(pref.alert_type)
                const meta = alertTypeLabels[typeKey] || { label: typeKey, desc: '', icon: Bell, color: 'var(--brand-text-muted)' }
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
                        <span className="text-xs text-[var(--brand-text-muted)] md:hidden mr-1">In-App</span>
                        <button
                          type="button"
                          role="switch"
                          aria-checked={pref.in_app}
                          aria-label={`In-app alerts for ${meta.label}`}
                          onClick={() => toggleAlertPref(pref.alert_type, 'in_app')}
                          className={`w-10 h-5 rounded-full transition-colors relative ${pref.in_app ? 'bg-[var(--brand-primary)]' : 'bg-[var(--brand-surface)]'}`}
                        >
                          <span className={`absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform ${pref.in_app ? 'left-5' : 'left-0.5'}`} />
                        </button>
                      </div>

                      <div className="flex md:justify-center items-center gap-4 md:gap-0 mt-1 md:mt-0 ml-6 md:ml-0">
                        <span className="text-xs text-[var(--brand-text-muted)] md:hidden mr-1">Push</span>
                        <button
                          type="button"
                          role="switch"
                          aria-checked={pref.browser_push}
                          aria-label={`Push alerts for ${meta.label}`}
                          aria-describedby={`${descriptionId}-push`}
                          onClick={() => toggleAlertPref(pref.alert_type, 'browser_push')}
                          className={`w-10 h-5 rounded-full transition-colors relative ${pref.browser_push ? 'bg-[var(--brand-primary)]' : 'bg-[var(--brand-surface)]'}`}
                          title="Requires browser push setup"
                        >
                          <span className={`absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform ${pref.browser_push ? 'left-5' : 'left-0.5'}`} />
                        </button>
                      </div>

                      <div className="flex md:justify-center items-center gap-4 md:gap-0 mt-1 md:mt-0 ml-6 md:ml-0">
                        <span className="text-xs text-[var(--brand-text-muted)] md:hidden mr-1">Email</span>
                        <button
                          type="button"
                          role="switch"
                          disabled={!emailAvailable}
                          aria-checked={emailAvailable && pref.email}
                          aria-label={`Email alerts for ${meta.label}`}
                          aria-describedby={`${descriptionId}-email`}
                          onClick={() => toggleAlertPref(pref.alert_type, 'email')}
                          className={`w-10 h-5 rounded-full transition-colors relative ${emailAvailable && pref.email ? 'bg-[var(--brand-primary)]' : 'bg-[var(--brand-surface)]'}`}
                          title={emailAvailable ? "Requires SMTP configuration" : "Email alerts are not part of this plan."}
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
                        <div className="flex items-center gap-3">
                          <label className="text-xs text-[var(--brand-text-secondary)] whitespace-nowrap">{meta.label} threshold:</label>
                          <input aria-label={`${meta.label} threshold`}
                            type="range"
                            min="50"
                            max="500"
                            step="25"
                            value={pref.threshold_value || 100}
                            onChange={(e) => setThreshold(pref.alert_type, parseInt(e.target.value))}
                            className="flex-1 accent-[var(--brand-primary)] max-w-[200px]"
                          />
                          <span className="text-sm font-mono text-[var(--brand-primary)] w-14 text-right">{pref.threshold_value || 100}g</span>
                        </div>
                      </div>
                    )}
                  </div>
                )
              })}
            </div>

            <div className="flex items-center gap-4 mt-4">
              <Button variant="primary" icon={Save} onClick={saveAlertPrefs}>
                Save Preferences
              </Button>
              {alertPrefsSaved && (
                <span className="flex items-center gap-1 text-green-400 text-sm">
                  <CheckCircle size={14} /> Preferences saved!
                </span>
              )}
              {alertPrefsError && (
                <span className="flex items-center gap-1 text-red-400 text-sm">
                  <AlertTriangle size={14} /> {alertPrefsError}
                </span>
              )}
            </div>

            <p className="text-xs text-[var(--brand-text-muted)] mt-3">
              Push notifications require browser permission. <span id={`${descriptionId}-email`}>{emailAvailable ? 'Email notifications require SMTP configuration below.' : 'Email alerts are not part of this plan.'}</span>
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
          <h2 className="text-lg md:text-xl font-display font-semibold">Email Notifications (SMTP)</h2>
          <button
            type="button"
            role="switch"
            aria-checked={smtp.enabled}
            aria-label="Email notifications (SMTP)"
            disabled={smtpSaving || smtpTesting}
            onClick={() => editSmtp({ enabled: !smtp.enabled })}
            className={`ml-auto shrink-0 w-10 h-5 rounded-full transition-colors relative ${smtp.enabled ? 'bg-[var(--brand-primary)]' : 'bg-[var(--brand-surface)]'}`}
          >
            <span className={`absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform ${smtp.enabled ? 'left-5' : 'left-0.5'}`} />
          </button>
        </div>

        {smtpLoading ? (
          <PageState kind="loading" className="text-center text-[var(--brand-text-secondary)] py-6 text-sm">Loading...</PageState>
        ) : (
          <>
            <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
              Configure an SMTP server to receive alert notifications via email.
              {!smtp.enabled && ' Enable the toggle above to activate email delivery.'}
            </p>

            <div ref={node => { node?.toggleAttribute('inert', !smtp.enabled || smtpSaving || smtpTesting) }}
              className={`space-y-3 ${!smtp.enabled ? 'opacity-50 pointer-events-none' : ''}`}>
              <Select label="Sign in with" value={smtp.auth} onChange={e => {
                editSmtp({ auth: e.target.value === 'microsoft365' ? 'microsoft365' : 'password', password: '', client_secret: '' })
                setShowSmtpPassword(false)
              }}>
                <option value="password">Username and password</option>
                <option value="microsoft365">Microsoft 365</option>
              </Select>
              {microsoft ? (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <Input label="Directory (tenant) ID" value={smtp.tenant_id}
                    onChange={e => editSmtp({ tenant_id: e.target.value })} />
                  <Input label="Application (client) ID" value={smtp.client_id}
                    onChange={e => editSmtp({ client_id: e.target.value })} />
                  <Input label="Client secret" type="password" autoComplete="new-password" value={smtp.client_secret}
                    placeholder={secretSet ? 'Leave blank to keep the saved secret' : 'Enter the secret value'}
                    onChange={e => editSmtp({ client_secret: e.target.value })} />
                  <Input label="Mailbox" type="email" value={smtp.username}
                    onChange={e => editSmtp({ username: e.target.value })} />
                </div>
              ) : (
                <>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <Input
                      label="SMTP Host"
                      type="text"
                      value={smtp.host}
                      onChange={(e) => editSmtp({ host: e.target.value })}
                      placeholder="smtp.gmail.com"
                    />
                    <Input
                      label="Port"
                      type="number"
                      value={smtp.port}
                      onChange={(e) => editSmtp({ port: parseInt(e.target.value) || 587 })}
                    />
                  </div>

                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <Input
                      label="Username"
                      type="text"
                      value={smtp.username}
                      onChange={(e) => editSmtp({ username: e.target.value })}
                      placeholder="your@email.com"
                    />
                    <div>
                      <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Password</label>
                      <div className="relative">
                        <Input aria-label="SMTP password"
                          type={showSmtpPassword ? 'text' : 'password'}
                          value={smtp.password}
                          onChange={(e) => editSmtp({ password: e.target.value })}
                          placeholder={passwordSet ? '--------  (saved)' : 'App password or SMTP password'}
                          className="pr-16"
                        />
                        <button
                          type="button"
                          onClick={() => setShowSmtpPassword(!showSmtpPassword)}
                          className="field-action absolute right-2 top-1/2 -translate-y-1/2 text-xs text-[var(--brand-text-secondary)] hover:text-[var(--brand-text-primary)]"
                        >
                          {showSmtpPassword ? 'Hide' : 'Show'}
                        </button>
                      </div>
                    </div>
                  </div>
                  {smtp.use_tls && (
                    <div className="min-w-0 space-y-2 text-sm [overflow-wrap:anywhere]">
                      <label className="flex min-h-11 items-center gap-2">
                        <input type="checkbox" className="shrink-0" checked={!!smtp.verify_certificate}
                          aria-describedby={smtp.verify_certificate ? undefined : `${descriptionId}-certificate`}
                          onChange={e => editSmtp({ verify_certificate: e.target.checked })} />
                        <span>Check the mail server's certificate (recommended)</span>
                      </label>
                      {smtp.verify_certificate ? (
                        <>
                          <Textarea label="Certificate authority certificate (PEM)" rows={4} spellCheck={false}
                            aria-describedby={`${descriptionId}-pem`} className="font-mono"
                            value={smtp.ca_certificate}
                            onChange={e => editSmtp({ ca_certificate: e.target.value })} />
                          <p id={`${descriptionId}-pem`}>Only needed if your mail server uses its own certificate.</p>
                        </>
                      ) : (
                        <p id={`${descriptionId}-certificate`}>
                          ODIN is not checking your mail server's certificate, so someone on your network could pose as it and read the mail password.
                          {smtp.verify_certificate === undefined && ' Turn the check on, save, and send a test email.'}
                        </p>
                      )}
                    </div>
                  )}
                  {smtp.host.trim().toLowerCase() === 'smtp.office365.com' && (
                    <p className="text-sm">Microsoft is turning off password sign-in for mail from the end of December 2026. Use Microsoft 365 sign-in instead.</p>
                  )}
                </>
              )}

              <Input
                label={microsoft ? 'From address' : 'From Address'}
                type="text"
                value={smtp.from_address}
                onChange={(e) => editSmtp({ from_address: e.target.value })}
                placeholder={microsoft ? 'Leave blank to use the mailbox' : 'odin@yourdomain.com'}
                wrapperClassName="max-w-md"
              />

              <Input
                label="Application URL (used in password-reset links)"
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
                Save SMTP
              </Button>
              <Button
                variant="tertiary"
                icon={Mail}
                loading={smtpTesting}
                disabled={!smtp.enabled || smtpDirty || smtpSaving || (!microsoft && !smtp.host)}
                onClick={testEmail}
              >
                Send Test Email
              </Button>
              {smtpDirty && smtp.enabled && <span className="text-sm">Save changes before sending a test email.</span>}
              {smtpSaved && (
                <span role="status" className="flex items-center gap-1 text-green-400 text-sm">
                  <CheckCircle size={14} /> SMTP saved!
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
                For Gmail, use an App Password (not your regular password). Go to Google Account → Security → App passwords.
              </p>
            )}
          </>
        )}
      </Card>

      </>}
    </div>
  )
}
