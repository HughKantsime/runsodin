import type { Translate } from '../../i18n/translate'
import { connectionState } from '../../components/printers/printerLabels'
import { useTranslation } from '../../contexts/I18nContext'
import { useState, useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { User, Lock, Mail, Server, Wifi, CheckCircle2, ChevronRight, ChevronLeft, Loader2, AlertCircle, Printer, Tag, Hash, KeyRound, MonitorSmartphone, ArrowRight, Sparkles, Gift, FileKey, UploadCloud } from 'lucide-react'
import { clearSensitiveBrowserState, refreshPermissions } from '../../permissions'
import MoonrakerDiscovery from '../../components/printers/MoonrakerDiscovery'
import { useLicense } from '../../LicenseContext'
import { bambuSlotCounts, connectionFailureMessage, detectedBambuModel, isRackPrinter } from '../../utils/shared'

const STEPS = [
  { id: 'welcome', title: 'Welcome' },
  { id: 'admin', title: 'Create Admin' },
  { id: 'tier', title: 'Pick a Tier' },
  { id: 'printer', title: 'Add Printer' },
  { id: 'network', title: 'Network' },
  { id: 'done', title: 'Ready' },
]

// The trial request page on the ODIN website (the key is emailed; nothing is sent from this install).
export const TRIAL_URL = 'https://runsodin.com/portal/trial'

const PRINTER_MODELS = {
  bambu: [
    // Same models as the Add Printer dialog on the Printers page.
    { value: 'X1C', label: 'X1 Carbon', slots: 4 },
    { value: 'X1E', label: 'X1E', slots: 4 },
    { value: 'X1', label: 'X1', slots: 4 },
    { value: 'P1S', label: 'P1S', slots: 4 },
    { value: 'P1P', label: 'P1P', slots: 1 },
    { value: 'P2S', label: 'P2S', slots: 4 },
    { value: 'A1', label: 'A1', slots: 4 },
    { value: 'A1 Mini', label: 'A1 Mini', slots: 4 },
    { value: 'H2D', label: 'H2D', slots: 4 },
    { value: 'H2D Pro', label: 'H2D Pro', slots: 4 },
    { value: 'H2S', label: 'H2S', slots: 4 },
    { value: 'H2C', label: 'H2C', slots: 4 },
    { value: 'H3C', label: 'H3C', slots: 9 },
    { value: 'P3C', label: 'P3C', slots: 7 },
  ],
  moonraker: [
    { value: 'Voron', label: 'Voron', slots: 1 },
    { value: 'Ender 3', label: 'Creality Ender 3', slots: 1 },
    { value: 'Other', label: 'Other Klipper Printer', slots: 1 },
    { value: 'Kobra S1', label: 'Anycubic Kobra S1 (monitoring only)', slots: 1 },
  ],
  prusalink: [
    { value: 'MK4S', label: 'Prusa MK4S', slots: 1 },
    { value: 'MK4', label: 'Prusa MK4', slots: 1 },
    { value: 'MK3.9', label: 'Prusa MK3.9', slots: 1 },
    { value: 'MK3.5', label: 'Prusa MK3.5', slots: 1 },
    { value: 'MINI+', label: 'Prusa MINI+', slots: 1 },
    { value: 'XL', label: 'Prusa XL', slots: 5 },
    { value: 'CORE One', label: 'Prusa CORE One', slots: 1 },
  ],
  elegoo: [
    { value: 'Centauri Carbon', label: 'Centauri Carbon', slots: 1 },
    { value: 'Neptune 4 Pro', label: 'Neptune 4 Pro', slots: 1 },
    { value: 'Neptune 4 Plus', label: 'Neptune 4 Plus', slots: 1 },
    { value: 'Neptune 4 Max', label: 'Neptune 4 Max', slots: 1 },
    { value: 'Saturn 4 Ultra', label: 'Saturn 4 Ultra (Resin)', slots: 1 },
    { value: 'Other', label: 'Other Elegoo Printer', slots: 1 },
  ],
}


// The original labels also seed printer names. Only localize the options.
function modelLabel(type: string, model: { value: string; label: string }, t: Translate) {
  if (type === 'moonraker' && model.value === 'Other') return t('wizard.klipper')
  if (type === 'moonraker' && model.value === 'Kobra S1') return t('wizard.kobra')
  if (type === 'elegoo' && model.value === 'Other') return t('wizard.elegoo')
  if (type === 'elegoo' && model.value === 'Saturn 4 Ultra') return t('wizard.resin')
  return model.label
}

function connectionSummary(result: { state?: string; ams_slots?: number; ams_ht_slots?: number }, rackSize: number | undefined, t: Translate) {
  const state = result.state ? t('wizard.state', { state: connectionState(result.state, t) }) : ''
  let hardware = ''
  if (rackSize !== undefined) {
    hardware = ' · ' + t('setupPrinter.count_rack_positions', { count: rackSize })
  } else {
    if (result.ams_slots !== undefined) hardware = t('wizard.ams', { count: result.ams_slots })
    if (result.ams_ht_slots != null) hardware = t('wizard.ht', { slots: hardware, count: result.ams_ht_slots })
  }
  return t('wizard.connected', { state, hardware })
}

export function defaultSlotCount(printerType: string, printerModel: string): number {
  const model = PRINTER_MODELS[printerType]?.find(m => m.value === printerModel)
  return model?.slots ?? (['moonraker', 'prusalink', 'elegoo'].includes(printerType) ? 1 : 4)
}

/** Text for an error that may arrive as a string or as the API's {code, detail} object.
 *  Rendering the object itself throws and blanks the page. */
export function errorText(value: unknown): string {
  if (typeof value === 'string') return value
  if (value && typeof value === 'object') {
    const detail = (value as { detail?: unknown; message?: unknown }).detail ?? (value as { message?: unknown }).message
    return typeof detail === 'string' ? detail : ''
  }
  return ''
}

export default function Setup() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [step, setStep] = useState(0)
  const [error, setError] = useState('')
  const [isLoading, setIsLoading] = useState(false)
  const finishInFlight = useRef(false)
  const completionConfirmed = useRef(false)
  const [token, setToken] = useState(null)
  const [sessionReady, setSessionReady] = useState(false)

  // Admin form
  const [username, setUsername] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [siteName, setSiteName] = useState('O.D.I.N.')
  // The instance name is custom branding: a Pro feature. Below Pro the field is shown
  // disabled and nothing is sent (the backend would store it for a later upgrade).
  const brandingLicensed = useLicense().hasFeature('branding')

  // Printer form
  const [printerType, setPrinterType] = useState('bambu')
  const [printerModel, setPrinterModel] = useState('')
  const selectedModel = useRef('')
  const suggestedName = useRef('')
  const [printerName, setPrinterName] = useState('')
  const [printerIp, setPrinterIp] = useState('')
  const [serial, setSerial] = useState('')
  const [accessCode, setAccessCode] = useState('')
  const [printerApiKey, setPrinterApiKey] = useState('')
  const [reportedSlots, setReportedSlots] = useState<{ host: string, serial: string, count: number } | null>(null)
  const [modelSlotCount, setModelSlotCount] = useState(4)
  const connection = useRef({ key: '', p3c: false })
  connection.current = { key: [printerType, printerIp, serial, accessCode].join('\n'), p3c: printerModel === 'P3C' }
  const rack = isRackPrinter({ api_type: printerType, model: printerModel, serial })
  const counts = bambuSlotCounts(printerModel)
  const slotCount = printerType !== 'bambu' ? modelSlotCount
    : reportedSlots?.host === printerIp.trim() && reportedSlots.serial === serial.trim() && counts.includes(reportedSlots.count)
      ? reportedSlots.count : counts.includes(modelSlotCount) ? modelSlotCount : defaultSlotCount('bambu', printerModel)
  const [testResult, setTestResult] = useState(null)
  const [testLoading, setTestLoading] = useState(false)
  const [printerAdded, setPrinterAdded] = useState(false)
  const [addedPrinters, setAddedPrinters] = useState([])
  // Network form
  const [hostIp, setHostIp] = useState('')
  const [detectedIp, setDetectedIp] = useState('')
  const [networkSaved, setNetworkSaved] = useState(false)

  // v1.8.8: setup-token state removed. The wizard is gated first-user-wins
  // on the backend; no token field needed.

  // v1.8.8: tier step. Community (free) / key / offline.
  const [tierChoice, setTierChoice] = useState<'' | 'community' | 'trial' | 'key' | 'offline'>('')
  const [licenseKey, setLicenseKey] = useState('')
  const [offlineFile, setOfflineFile] = useState<File | null>(null)
  const [tierLoading, setTierLoading] = useState(false)
  const [tierError, setTierError] = useState('')
  const [tierResult, setTierResult] = useState<{ tier?: string; licensee?: string } | null>(null)

  // Reopening /setup on an install that already has its admin (a reload, a crash, a second
  // device) must not ask for another admin: continue where setup left off, or go and sign in.
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const status = await (await fetch('/api/setup/status')).json()
        if (cancelled || !status?.has_users) return
        if (status.is_complete) { window.location.href = '/'; return }
        const me = await fetch('/api/auth/me', { credentials: 'include' })
        if (cancelled) return
        if (!me.ok) {
          try {
            if (me.status === 401) await clearSensitiveBrowserState()
          } finally {
            if (!cancelled) window.location.href = '/login'
          }
          return
        }
        const permissions = await refreshPermissions(me)
        if (cancelled) return
        setSessionReady(Boolean(permissions))
        setStep(current => (current < 2 ? 2 : current))
      } catch { /* the wizard still works from step one */ }
    })()
    return () => { cancelled = true }
  }, [])

  // Use the selected model as the initial display name.
  useEffect(() => {
    const models = PRINTER_MODELS[printerType] || []
    const found = models.find(m => m.value === printerModel)
    if (printerModel === 'P3C' || suggestedName.current === 'P3C') {
      setModelSlotCount(defaultSlotCount(printerType, printerModel))
      if (!printerName || printerName === suggestedName.current) setPrinterName(found?.label || '')
    } else if (found) {
      setModelSlotCount(found.slots)
      if (!printerName) setPrinterName(found.label)
    }
    suggestedName.current = found?.label || ''
  }, [printerModel, printerType])

  // Reset printer fields when type changes
  useEffect(() => {
    selectedModel.current = ''
    setPrinterModel('')
    setPrinterName('')
    setSerial('')
    setAccessCode('')
    setPrinterApiKey('')
    setTestResult(null)
    setPrinterAdded(false)
    setReportedSlots(null)
    setModelSlotCount(defaultSlotCount(printerType, ''))
  }, [printerType])

  // Session cookie is sent automatically (credentials: 'include').
  // Bearer token fallback kept for first-boot setup steps before cookie is set.
  const apiHeaders = (extraToken) => ({
    'Content-Type': 'application/json',
    ...(extraToken ? { Authorization: `Bearer ${extraToken}` } : {}),
  })
  const apiOptions = (extraToken): RequestInit => ({ headers: apiHeaders(extraToken), credentials: 'include' })

  // === Step handlers ===

  const handleCreateAdmin = async () => {
    setError('')
    if (!username.trim()) return setError(t('wizard.username'))
    if (!email.trim()) return setError(t('wizard.email'))
    if (!password) return setError(t('wizard.password'))
    if (email.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) return setError(t('wizard.valid'))
    if (password.length < 8) return setError(t('wizard.min'))
    if (!/[A-Z]/.test(password)) return setError(t('wizard.upper_required'))
    if (!/[a-z]/.test(password)) return setError(t('wizard.lower_required'))
    if (!/[0-9]/.test(password)) return setError(t('wizard.digit_required'))
    if (password !== confirmPassword) return setError(t('wizard.mismatch'))

    setIsLoading(true)
    try {
      const resp = await fetch('/api/setup/admin', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: username.trim(), email: email.trim(), password,
          ...(brandingLicensed ? { site_name: siteName.trim() || 'O.D.I.N.' } : {}) }),
      })
      if (!resp.ok) {
        const data = await resp.json()
        throw new Error(data.detail || t('wizard.admin_failed'))
      }
      const data = await resp.json()
      setToken(data.access_token)
      if (t.locale !== 'en') {
        void fetch('/api/settings/language', {
          ...apiOptions(data.access_token), method: 'PUT', body: JSON.stringify({ language: t.locale }),
        }).catch(() => {})
      }
      // Login to establish session cookie for subsequent setup steps
      const loginResp = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        credentials: 'include',
        body: new URLSearchParams({ username: username.trim(), password }),
      })
      if (loginResp.ok) {
        const loginData = await loginResp.json()
        setSessionReady(Boolean(await refreshPermissions()))
        // Also keep token for setup steps that pass it explicitly
        setToken(loginData.access_token || data.access_token)
      }
      setStep(2) // Go to tier step (v1.8.8)
    } catch (err: any) {
      setError(err.message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleTestPrinter = async () => {
    setTestResult(null)
    setError('')
    if (!printerIp.trim()) return setError(t('wizard.ip'))
    if (printerType === 'bambu' && (!serial.trim() || !accessCode.trim())) {
      return setError(t('wizard.bambu'))
    }

    const tested = connection.current
    const staleP3C = (model?: string) => tested.key !== connection.current.key &&
      (tested.p3c || connection.current.p3c || model === 'P3C')
    setTestLoading(true)
    try {
      // The admin account already exists at this step, so /api/setup/test-printer (open only
      // while the install is unclaimed) always answers 403. Use the signed-in test instead.
      const resp = await fetch('/api/printers/test-connection', {
        method: 'POST',
        ...apiOptions(token),
        body: JSON.stringify({
          api_type: printerType,
          api_host: printerIp.trim(),
          ...(printerType === 'prusalink' && printerApiKey ? { api_key: printerApiKey } : {}),
          serial: serial.trim() || null,
          access_code: accessCode.trim() || null,
        }),
      })
      const data = await resp.json().catch(() => null)
      const detected = printerType === 'bambu' ? detectedBambuModel(serial, data?.model) : undefined
      if (staleP3C(detected)) return
      if (!resp.ok) {
        setTestResult({ success: false, error: errorText(data?.detail) || t('wizard.test_failed', { status: resp.status }) })
      } else {
        if (data?.success && detected && (detected === 'P3C' || tested.p3c)) {
          setPrinterModel(detected)
        }
        if (printerType === 'bambu' && data?.success && data.ams_slots > 0) {
          setReportedSlots({ host: printerIp.trim(), serial: serial.trim(), count: data.ams_slots })
        }
        setTestResult(data && typeof data === 'object' ? data : { success: false, error: t('setupPrinter.connection_failed') })
      }
    } catch (err: any) {
      if (staleP3C()) return
      setTestResult({ success: false, error: errorText(err?.message) || t('setupPrinter.connection_failed') })
    } finally {
      setTestLoading(false)
    }
  }

  const handleAddPrinter = async () => {
    setError('')
    if (!printerName.trim()) return setError(t('wizard.name'))
    if (!printerIp.trim()) return setError(t('wizard.ip'))

    setIsLoading(true)
    try {
      const resp = await fetch('/api/setup/printer', {
        method: 'POST',
        ...apiOptions(token),
        body: JSON.stringify({
          name: printerName.trim(),
          api_type: printerType,
          api_host: printerIp.trim(),
          api_key: printerType === 'bambu' ? `${serial.trim()}|${accessCode.trim()}` : (printerType === 'prusalink' ? printerApiKey || null : null),
          model: printerModel || null,
          serial: serial.trim() || null,
          access_code: accessCode.trim() || null,
          slot_count: slotCount,
        }),
      })
      if (!resp.ok) {
        const data = await resp.json()
        throw new Error(data.detail || t('wizard.add_failed'))
      }
      const data = await resp.json()
      setPrinterAdded(true)
      setAddedPrinters(prev => [...prev, { name: data.name, id: data.printer_id }])
    } catch (err: any) {
      setError(err.message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleAddAnother = () => {
    setReportedSlots(null)
    setPrinterName('')
    setPrinterIp('')
    setPrinterApiKey('')
    setSerial('')
    setAccessCode('')
    selectedModel.current = ''
    setPrinterModel('')
    setTestResult(null)
    setPrinterAdded(false)
  }

  const handleFinish = async () => {
    if (finishInFlight.current) return
    finishInFlight.current = true
    setIsLoading(true)
    setError('')
    try {
      if (!completionConfirmed.current) {
        try {
          const response = await fetch('/api/setup/complete', {
            method: 'POST',
            ...apiOptions(token),
          })
          if (!response.ok) throw new Error('Completion not confirmed')
          completionConfirmed.current = true
        } catch {
          // A response may be lost after the server commits. Confirm the
          // persisted state explicitly; an arbitrary 403 is not success.
          const statusResponse = await fetch('/api/setup/status', { ...apiOptions(token) })
          const status = statusResponse.ok ? await statusResponse.json() : null
          if (status?.is_complete !== true) throw new Error('Completion not confirmed')
          completionConfirmed.current = true
        }
      }
      const permissions = await refreshPermissions()
      if (!permissions) {
        setError(t('wizard.permissions'))
        return
      }
      navigate('/')
    } catch {
      setError(t('wizard.completion'))
    } finally {
      finishInFlight.current = false
      setIsLoading(false)
    }
  }

  // === Render helpers ===

  const stepIndicator = () => (
    <div className="flex items-center justify-center gap-2 max-sm:gap-1 mb-8">
      {STEPS.map((s, i) => (
        <div key={s.id} className="flex items-center gap-2 max-sm:gap-1">
          <div
            className={`w-8 h-8 rounded-full flex items-center justify-center text-sm font-medium transition-all duration-300 ${
              i < step ? 'bg-emerald-500/20 text-emerald-400 ring-1 ring-emerald-500/40' :
              i === step ? 'bg-amber-500/20 text-amber-400 ring-2 ring-amber-500/60' :
              'bg-white/5 text-white/30 ring-1 ring-white/10'
            }`}
          >
            {i < step ? <CheckCircle2 size={16} /> : i + 1}
          </div>
          {i < STEPS.length - 1 && (
            <div className={`w-8 max-sm:w-3 h-px transition-colors duration-300 ${i < step ? 'bg-emerald-500/40' : 'bg-white/10'}`} />
          )}
        </div>
      ))}
    </div>
  )

  const errorBar = () => error && (
    <div className="mb-4 p-3 bg-red-900/30 border border-red-700/50 rounded-md flex items-center gap-2 text-sm text-red-300">
      <AlertCircle size={16} className="shrink-0" />
      {error}
    </div>
  )

  const inputClass = "w-full px-3 py-2.5 rounded-md bg-white/5 border border-white/10 text-white placeholder-white/30 focus:outline-hidden focus:ring-2 focus:ring-amber-500/50 focus:border-amber-500/50 transition-all"
  const labelClass = "block text-sm font-medium text-white/70 mb-1.5"
  const btnPrimary = "flex items-center justify-center gap-2 px-6 py-2.5 rounded-md bg-amber-500 hover:bg-amber-400 text-black font-semibold transition-all disabled:opacity-50 disabled:cursor-not-allowed"
  const btnSecondary = "flex items-center justify-center gap-2 px-5 py-2.5 rounded-md bg-white/5 hover:bg-white/10 text-white/80 border border-white/10 transition-all"

  // === STEP VIEWS ===

  const renderWelcome = () => (
    <div className="text-center">
      <div className="mb-6">
        <div className="inline-flex items-center justify-center w-20 h-20 rounded-md bg-amber-500/10 ring-1 ring-amber-500/30 mb-4">
          <Sparkles size={36} className="text-amber-400" />
        </div>
        <h1 className="text-3xl font-bold text-white mb-2">{t('setup.welcome')}</h1>
        <p className="text-white/50 text-lg">Orchestrated Dispatch & Inventory Network</p>
      </div>
      <p className="text-white/60 mb-8 max-w-md mx-auto leading-relaxed">
        {t('wizard.welcome')}
      </p>
      <button onClick={() => setStep(1)} className={btnPrimary + " mx-auto"}>
        {t('wizard.start')} <ArrowRight size={18} />
      </button>
    </div>
  )

  const renderAdmin = () => (
    <div>
      <h2 className="text-xl font-bold text-white mb-1">{t('setup.create_admin')}</h2>
      <p className="text-white/50 text-sm mb-6">{t('wizard.primary')}</p>
      {errorBar()}

      <div className="space-y-4">
        <div>
          <label className={labelClass}>{t('login.username')}</label>
          <div className="relative">
            <User size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-white/30" />
            <input type="text" value={username} onChange={e => setUsername(e.target.value)} placeholder="admin" className={inputClass + " pl-10"} autoFocus />
          </div>
        </div>

        <div>
          <label className={labelClass}>{t('notify.email')}</label>
          <div className="relative">
            <Mail size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-white/30" />
            <input type="email" value={email} onChange={e => setEmail(e.target.value)} placeholder="you@example.com" className={inputClass + " pl-10"} />
          </div>
        </div>

        <div>
          <label className={labelClass}>{t('login.password')}</label>
          <div className="relative">
            <Lock size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-white/30" />
            <input type="password" value={password} onChange={e => setPassword(e.target.value)} placeholder={t('wizard.hint')} className={inputClass + " pl-10"} />
          </div>
          {password && (
            <div className="mt-2 space-y-0.5 text-xs">
              <p className={password.length >= 8 ? 'text-emerald-400' : 'text-white/30'}>{password.length >= 8 ? '\u2713' : '\u2717'} {t('wizard.length')}</p>
              <p className={/[A-Z]/.test(password) ? 'text-emerald-400' : 'text-white/30'}>{/[A-Z]/.test(password) ? '\u2713' : '\u2717'} {t('wizard.upper')}</p>
              <p className={/[a-z]/.test(password) ? 'text-emerald-400' : 'text-white/30'}>{/[a-z]/.test(password) ? '\u2713' : '\u2717'} {t('wizard.lower')}</p>
              <p className={/[0-9]/.test(password) ? 'text-emerald-400' : 'text-white/30'}>{/[0-9]/.test(password) ? '\u2713' : '\u2717'} {t('wizard.digit')}</p>
            </div>
          )}
        </div>

        <div>
          <label className={labelClass}>{t('reset.confirm')}</label>
          <div className="relative">
            <Lock size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-white/30" />
            <input type="password" value={confirmPassword} onChange={e => setConfirmPassword(e.target.value)} placeholder={t('wizard.repeat')} className={inputClass + " pl-10"}
              onKeyDown={e => e.key === 'Enter' && handleCreateAdmin()} />
          </div>
        </div>

        {/* Last: on the free tier this is a locked Pro option, and it should not be the first thing asked. */}
        <div className="border-t border-white/5 pt-4">
          <label className={labelClass}>{t('wizard.instance')}</label>
          <div className="relative">
            <Tag size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-white/30" />
            <input type="text" aria-label={t('wizard.instance')} value={brandingLicensed ? siteName : 'O.D.I.N.'} onChange={e => setSiteName(e.target.value)}
              placeholder="O.D.I.N." disabled={!brandingLicensed} aria-describedby="instance-name-note"
              className={inputClass + " pl-10" + (brandingLicensed ? "" : " opacity-50 cursor-not-allowed")} />
          </div>
          <p id="instance-name-note" className="text-white/30 text-xs mt-1">
            {brandingLicensed ? t('wizard.shown') : t('wizard.branding')}
          </p>
        </div>
      </div>

      <div className="flex flex-wrap justify-between mt-8">
        <button onClick={() => setStep(0)} className={btnSecondary}>
          <ChevronLeft size={16} /> {t('common.back')}
        </button>
        <button onClick={handleCreateAdmin} disabled={isLoading} className={btnPrimary}>
          {isLoading ? <><Loader2 size={16} className="animate-spin" /> {t('archive.creating')}</> : <>{t('wizard.create')} <ChevronRight size={16} /></>}
        </button>
      </div>
    </div>
  )

  // v1.8.8: license / tier step. Community is free and permanent; Pro
  // requires either an online license key activation or an offline
  // signed-JSON upload. No trial tier — free or paid, nothing in between.
  const handleChooseCommunity = () => {
    // Community is the default state; no activation call needed.
    setTierResult({ tier: 'community' })
    setStep(3)
  }

  const handleActivateKey = async () => {
    if (!licenseKey.trim()) { setTierError(t('wizard.required')); return }
    setTierError(''); setTierLoading(true)
    try {
      const resp = await fetch('/api/license/activate', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({ key: licenseKey.trim() }),
      })
      const data = await resp.json()
      if (!resp.ok) {
        setTierError(data.detail || t('wizard.activation_failed'))
        return
      }
      setTierResult({ tier: data.tier, licensee: data.licensee })
      setStep(3)
    } catch (err: any) {
      setTierError(err.message || t('wizard.network_error'))
    } finally {
      setTierLoading(false)
    }
  }

  const handleActivateOffline = async () => {
    if (!offlineFile) { setTierError(t('wizard.pick')); return }
    setTierError(''); setTierLoading(true)
    try {
      const body = new FormData()
      body.append('file', offlineFile)
      const resp = await fetch('/api/license/upload', {
        method: 'POST',
        headers: {
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        credentials: 'include',
        body,
      })
      const data = await resp.json()
      if (!resp.ok) {
        setTierError(data.detail || t('wizard.offline_failed'))
        return
      }
      setTierResult({ tier: data.tier, licensee: data.licensee })
      setStep(3)
    } catch (err: any) {
      setTierError(err.message || t('wizard.file_failed'))
    } finally {
      setTierLoading(false)
    }
  }

  const renderTier = () => (
    <div>
      <h2 className="text-xl font-bold text-white mb-1">{t('wizard.tier')}</h2>
      <p className="text-white/50 text-sm mb-6">
        {t('wizard.tiers')}
      </p>

      {tierError && (
        <div className="mb-4 p-3 rounded-md bg-red-500/10 border border-red-500/30 text-red-200 text-sm flex items-start gap-2">
          <AlertCircle size={16} className="mt-0.5 shrink-0" />
          <span>{tierError}</span>
        </div>
      )}

      {tierChoice === '' && (
        <div className="grid grid-cols-1 gap-3">
          <button
            onClick={() => setTierChoice('community')}
            className="p-4 rounded-lg border border-white/10 bg-white/[0.02] hover:border-amber-500/40 transition-colors text-left"
          >
            <div className="flex items-center gap-2 mb-1">
              <Gift size={18} className="text-amber-500" />
              <span className="text-white font-semibold">{t('wizard.free')}</span>
            </div>
            <p className="text-white/50 text-sm">{t('wizard.limits')}</p>
          </button>

          <button
            onClick={() => setTierChoice('trial')}
            className="p-4 rounded-lg border border-white/10 bg-white/[0.02] hover:border-amber-500/40 transition-colors text-left"
          >
            <div className="flex items-center gap-2 mb-1">
              <Sparkles size={18} className="text-amber-500" />
              <span className="text-white font-semibold">{t('wizard.trial')}</span>
            </div>
            <p className="text-white/50 text-sm">{t('wizard.by_email')}</p>
          </button>

          <button
            onClick={() => setTierChoice('key')}
            className="p-4 rounded-lg border border-white/10 bg-white/[0.02] hover:border-amber-500/40 transition-colors text-left"
          >
            <div className="flex items-center gap-2 mb-1">
              <FileKey size={18} className="text-amber-500" />
              <span className="text-white font-semibold">{t('wizard.have_license')}</span>
            </div>
            <p className="text-white/50 text-sm">{t('wizard.activate_at')}</p>
          </button>

          <button
            onClick={() => setTierChoice('offline')}
            className="p-4 rounded-lg border border-white/10 bg-white/[0.02] hover:border-amber-500/40 transition-colors text-left"
          >
            <div className="flex items-center gap-2 mb-1">
              <UploadCloud size={18} className="text-amber-500" />
              <span className="text-white font-semibold">{t('wizard.offline')}</span>
            </div>
            <p className="text-white/50 text-sm">{t('wizard.signed')}</p>
          </button>
        </div>
      )}

      {tierChoice === 'trial' && (
        <div className="p-4 rounded-lg border border-amber-500/30 bg-amber-500/5" data-testid="setup-trial">
          <p className="text-white/80 text-sm mb-3">
            {t('wizard.request')}
          </p>
          <a href={TRIAL_URL} target="_blank" rel="noopener noreferrer"
            className="inline-block mb-4 text-amber-400 underline text-sm">{t('wizard.request_link')}</a>
          <div className="flex flex-wrap items-center gap-3">
            <button onClick={() => setTierChoice('')} className={btnSecondary}><ChevronLeft size={16} /> {t('common.back')}</button>
            <button onClick={() => setTierChoice('key')} className={btnPrimary}>{t('wizard.have_key')} <ChevronRight size={16} /></button>
            <button onClick={() => setTierChoice('community')} className={btnSecondary}>{t('wizard.for_now')}</button>
          </div>
        </div>
      )}

      {tierChoice === 'community' && (
        <div className="p-4 rounded-lg border border-amber-500/30 bg-amber-500/5">
          <p className="text-white/80 text-sm mb-4">
            {t('wizard.community')}
          </p>
          <div className="flex flex-wrap gap-2">
            <button onClick={() => setTierChoice('')} className={btnSecondary}>
              <ChevronLeft size={16} /> {t('common.back')}
            </button>
            <button onClick={handleChooseCommunity} className={btnPrimary}>
              {t('wizard.start_free')} <ChevronRight size={16} />
            </button>
          </div>
        </div>
      )}

      {tierChoice === 'key' && (
        <div className="p-4 rounded-lg border border-amber-500/30 bg-amber-500/5">
          <label className={labelClass}>{t('license.license_key')}</label>
          <input
            type="text"
            value={licenseKey}
            onChange={(e) => setLicenseKey(e.target.value)}
            placeholder="ODIN-XXXX-XXXX-XXXX-XXXX"
            className={inputClass + ' mb-4'}
            autoComplete="off"
            spellCheck={false}
          />
          <div className="flex flex-wrap gap-2">
            <button onClick={() => setTierChoice('')} className={btnSecondary} disabled={tierLoading}>
              <ChevronLeft size={16} /> {t('common.back')}
            </button>
            <button onClick={handleActivateKey} className={btnPrimary} disabled={tierLoading || !licenseKey.trim()}>
              {tierLoading ? <><Loader2 size={16} className="animate-spin" /> {t('wizard.activating')}</> : <>{t('wizard.activate')} <ChevronRight size={16} /></>}
            </button>
          </div>
        </div>
      )}

      {tierChoice === 'offline' && (
        <div className="p-4 rounded-lg border border-amber-500/30 bg-amber-500/5">
          <label className={labelClass}>{t('wizard.json')}</label>
          <input
            type="file"
            accept=".json,application/json"
            onChange={(e) => setOfflineFile(e.target.files?.[0] || null)}
            className="block text-sm text-white/70 mb-4 file:mr-3 file:py-1 file:px-3 file:rounded-md file:border-0 file:bg-amber-500/20 file:text-amber-200 hover:file:bg-amber-500/30"
          />
          <div className="flex flex-wrap gap-2">
            <button onClick={() => setTierChoice('')} className={btnSecondary} disabled={tierLoading}>
              <ChevronLeft size={16} /> {t('common.back')}
            </button>
            <button onClick={handleActivateOffline} className={btnPrimary} disabled={tierLoading || !offlineFile}>
              {tierLoading ? <><Loader2 size={16} className="animate-spin" /> {t('wizard.activating')}</> : <>{t('wizard.activate')} <ChevronRight size={16} /></>}
            </button>
          </div>
        </div>
      )}
    </div>
  )

  const renderPrinter = () => (
    <div>
      <h2 className="text-xl font-bold text-white mb-1">{t('wizard.add')}</h2>
      <p className="text-white/50 text-sm mb-6">{t('wizard.first')}</p>
      {errorBar()}

      {printerAdded ? (
        <div className="text-center py-4">
          <div className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-emerald-500/10 ring-1 ring-emerald-500/40 mb-4">
            <CheckCircle2 size={28} className="text-emerald-400" />
          </div>
          <p className="text-white font-medium mb-1">{t('wizard.added')}</p>
          {addedPrinters.length > 0 && (
            <div className="text-white/40 text-sm mb-6">
              {t.locale === 'en' ? addedPrinters.map(p => p.name).join(', ') : new Intl.ListFormat(t.locale).format(addedPrinters.map(p => p.name))}
            </div>
          )}
          <div className="flex flex-wrap gap-3 justify-center">
            <button onClick={handleAddAnother} className={btnSecondary}>
              <Printer size={16} /> {t('wizard.another')}
            </button>
            <button onClick={() => setStep(4)} className={btnPrimary}>
              {t('wizard.finish')} <ChevronRight size={16} />
            </button>
          </div>
        </div>
      ) : (
        <>
          <div className="space-y-4">
            {/* Printer type toggle */}
            <div>
              <label className={labelClass}>{t('wizard.type')}</label>
              <div className="grid grid-cols-2 gap-2">
                <button
                  onClick={() => setPrinterType('bambu')}
                  className={`px-4 py-3 rounded-md border text-sm font-medium transition-all ${
                    printerType === 'bambu'
                      ? 'bg-amber-500/15 border-amber-500/50 text-amber-300'
                      : 'bg-white/5 border-white/10 text-white/50 hover:bg-white/10'
                  }`}
                >
                  Bambu Lab
                </button>
                <button
                  onClick={() => setPrinterType('moonraker')}
                  className={`px-4 py-3 rounded-md border text-sm font-medium transition-all ${
                    printerType === 'moonraker'
                      ? 'bg-amber-500/15 border-amber-500/50 text-amber-300'
                      : 'bg-white/5 border-white/10 text-white/50 hover:bg-white/10'
                  }`}
                >
                  Klipper
                </button>
                <button
                  onClick={() => setPrinterType('prusalink')}
                  className={`px-4 py-3 rounded-md border text-sm font-medium transition-all ${
                    printerType === 'prusalink'
                      ? 'bg-amber-500/15 border-amber-500/50 text-amber-300'
                      : 'bg-white/5 border-white/10 text-white/50 hover:bg-white/10'
                  }`}
                >
                  Prusa
                </button>
                <button
                  onClick={() => setPrinterType('elegoo')}
                  className={`px-4 py-3 rounded-md border text-sm font-medium transition-all ${
                    printerType === 'elegoo'
                      ? 'bg-amber-500/15 border-amber-500/50 text-amber-300'
                      : 'bg-white/5 border-white/10 text-white/50 hover:bg-white/10'
                  }`}
                >
                  Elegoo
                </button>
              </div>
            </div>

            {/* Model selector */}
            <div>
              <label className={labelClass}>{t('printers.model')}</label>
              <select value={printerModel} onChange={e => {
                const detected = printerType === 'bambu' && detectedBambuModel(serial)
                selectedModel.current = e.target.value
                setPrinterModel(detected || e.target.value)
              }} className={inputClass}>
                <option value="">{t('wizard.select')}</option>
                {(PRINTER_MODELS[printerType] || []).map(m => (
                  <option key={m.value} value={m.value}>{modelLabel(printerType, m, t)}</option>
                ))}
              </select>
              {rack && printerModel === 'P3C' && <p role="note" className="text-sm text-amber-400">{t('wizard.experimental', { note: t('support.p3c') })}</p>}
            </div>

            {/* Name */}
            <div>
              <label className={labelClass}>{t('setupPrinter.display_name')}</label>
              <div className="relative">
                <Tag size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-white/30" />
                <input type="text" value={printerName} onChange={e => setPrinterName(e.target.value)} placeholder={t('wizard.example')} className={inputClass + " pl-10"} />
              </div>
            </div>

            {/* IP */}
            <div>
              <label className={labelClass}>{t('detail.ip')}</label>
              <div className="relative">
                <Wifi size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-white/30" />
                <input type="text" value={printerIp} onChange={e => setPrinterIp(e.target.value)} placeholder="192.168.1.100" className={inputClass + " pl-10"} />
              </div>
              {printerType === 'moonraker' && <p className="text-xs text-white/50 mt-1">{t('wizard.port')}</p>}
              {printerType === 'moonraker' && sessionReady && <MoonrakerDiscovery onPick={address => {
                setPrinterIp(address)
                setTestResult(null)
              }} />}
            </div>

            {/* Bambu-specific: serial + access code */}
            {printerType === 'bambu' && (
              <>
                <div>
                  <label className={labelClass}>{t('setupPrinter.serial_number')}</label>
                  <div className="relative">
                    <Hash size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-white/30" />
                    <input type="text" value={serial} onChange={e => {
                      const detected = detectedBambuModel(e.target.value)
                      setSerial(e.target.value)
                      if (detected || printerModel === 'P3C') {
                        setTestResult(null)
                        setReportedSlots(null)
                        setPrinterModel(detected || selectedModel.current)
                      }
                    }} placeholder={t('wizard.source')} className={inputClass + " pl-10"} />
                  </div>
                </div>
                <div>
                  <label className={labelClass}>{t('setupPrinter.access_code')}</label>
                  <div className="relative">
                    <KeyRound size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-white/30" />
                    <input type="text" value={accessCode} onChange={e => setAccessCode(e.target.value)} placeholder={t('wizard.code')} className={inputClass + " pl-10"} />
                  </div>
                  <p className="text-xs text-white/50 mt-1">{t('wizard.path')}</p>
                  <p className="text-xs text-white/60 mt-2" data-testid="bambu-lan-note">{t('setupPrinter.current_bambu_firmware_only_accepts_odin')}</p>
                </div>
              </>
            )}

            {printerType === 'prusalink' && (
              <div>
                <label htmlFor="setup-prusalink-key" className={labelClass}>{t('wizard.prusa')}</label>
                <input id="setup-prusalink-key" type="password" value={printerApiKey}
                  onChange={e => setPrinterApiKey(e.target.value)} autoComplete="off"
                  placeholder={t('setupPrinter.prusalink_api_key_or_username_password')} className={inputClass} />
                <p className="text-xs text-white/50 mt-1">{t('wizard.digest')}</p>
              </div>
            )}

            {/* Test result */}
            {testResult && (
              <div className={`p-3 rounded-md border text-sm ${
                testResult.success
                  ? 'bg-emerald-900/20 border-emerald-700/50 text-emerald-300'
                  : 'bg-red-900/20 border-red-700/50 text-red-300'
              }`}>
                {testResult.success ? (
                  <div className="flex items-center gap-2">
                    <CheckCircle2 size={16} />
                    <span>{connectionSummary(testResult, rack ? counts[0] : undefined, t)}</span>
                  </div>
                ) : (
                  <div className="flex items-center gap-2">
                    <AlertCircle size={16} />
                    <span data-testid="connection-failure">{connectionFailureMessage(testResult.reason, printerType, errorText(testResult.error) || errorText(testResult.message) || t('setupPrinter.connection_failed'), t)}</span>
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="flex items-center justify-between mt-8">
            <button onClick={() => setStep(2)} className={btnSecondary}>
              <ChevronLeft size={16} /> {t('common.back')}
            </button>
            <div className="flex flex-wrap gap-2">
              <button onClick={handleTestPrinter} disabled={testLoading || !printerIp.trim()} className={btnPrimary}>
                {testLoading ? <><Loader2 size={16} className="animate-spin" /> {t('setupPrinter.testing')}</> : <>{t('setupPrinter.test_connection')}</>}
              </button>
              <button onClick={handleAddPrinter} disabled={isLoading} className={btnSecondary}>
                {isLoading ? <><Loader2 size={16} className="animate-spin" /> {t('wizard.adding')}</> : <>{t('printers.add')}</>}
              </button>
            </div>
          </div>

          <button onClick={() => setStep(4)} className="w-full mt-3 text-center text-white/30 hover:text-white/50 text-sm transition-colors">
            {t('wizard.skip_printer')}
          </button>
        </>
      )}
    </div>
  )

  const handleSaveNetwork = async () => {
    setError('')
    setIsLoading(true)
    try {
      const resp = await fetch('/api/setup/network', {
        method: 'POST',
        ...apiOptions(token),
        body: JSON.stringify({ host_ip: hostIp })
      })
      if (!resp.ok) {
        const data = await resp.json()
        throw new Error(data.detail || t('archive.failed_to_save'))
      }
      setNetworkSaved(true)
    } catch (err: any) {
      setError(err.message)
    } finally {
      setIsLoading(false)
    }
  }

  // Auto-detect network IP when reaching the network step
  // (step index 4 in v1.8.8 — tier step at 2 shifted network from 3 to 4)
  useEffect(() => {
    if (step === 4 && !detectedIp) {
      fetch('/api/setup/network')
        .then(r => { if (!r.ok) throw new Error('Failed'); return r.json() })
        .then(data => {
          setDetectedIp(data.detected_ip || '')
          if (!hostIp && data.detected_ip) setHostIp(data.detected_ip)
        })
        .catch(() => {})
    }
  }, [step])

  const renderNetwork = () => {
    return (
      <div>
        <div className="text-center mb-6">
          <h2 className="text-2xl font-bold text-white mb-2">{t('wizard.network')}</h2>
          <p className="text-white/50 text-sm max-w-sm mx-auto">
            {t('wizard.host')}
          </p>
        </div>
        {errorBar()}
        <div className="space-y-4">
          <div>
            <label className={labelClass}>{t('general.host_ip_address')}</label>
            <input type="text" value={hostIp} onChange={e => { setHostIp(e.target.value); setNetworkSaved(false) }} placeholder={t('general.e_g_192_168_1_100')} className={inputClass} />
            {detectedIp && <p className="text-xs text-white/40 mt-1">{t('wizard.detected', { ip: detectedIp })}</p>}
          </div>
          <p className="text-xs text-white/30">{t('wizard.webrtc')}</p>
          {networkSaved && <div className="p-3 bg-emerald-900/30 border border-emerald-700/50 rounded-md text-sm text-emerald-300 flex items-center gap-2"><CheckCircle2 size={16} /> {t('wizard.success')}</div>}
          <div className="flex flex-wrap gap-3 pt-2">
            <button onClick={handleSaveNetwork} disabled={!hostIp || isLoading} className={btnPrimary + " flex-1"}>
              {isLoading ? t('jobForm.saving') : networkSaved ? t('heatAlert.saved') : t('wizard.save')}
            </button>
            <button onClick={() => setStep(step + 1)} className={btnSecondary}>
              {networkSaved ? t('wizard.continue') : t('wizard.skip')}
            </button>
          </div>
        </div>
      </div>
    )
  }

  const renderDone = () => (
    <div className="text-center">
      <div className="mb-6">
        <div className="inline-flex items-center justify-center w-20 h-20 rounded-md bg-emerald-500/10 ring-1 ring-emerald-500/40 mb-4">
          <CheckCircle2 size={36} className="text-emerald-400" />
        </div>
        <h2 className="text-2xl font-bold text-white mb-2">{t('wizard.ready')}</h2>
        <p className="text-white/50 max-w-sm mx-auto">
          {addedPrinters.length > 0
            ? t('wizard.dashboard', { count: addedPrinters.length })
            : t('wizard.created')}
        </p>
      </div>

      {addedPrinters.length > 0 && (
        <div className="mb-6 p-4 rounded-md bg-white/5 border border-white/10 max-w-sm mx-auto">
          <p className="text-white/50 text-xs uppercase tracking-wider mb-2">{t('wizard.printers')}</p>
          {addedPrinters.map((p, i) => (
            <div key={i} className="flex items-center gap-2 text-white/80 text-sm py-1">
              <Printer size={14} className="text-emerald-400" /> {p.name}
            </div>
          ))}
        </div>
      )}

      {errorBar()}
      <button onClick={handleFinish} disabled={isLoading} className={btnPrimary + " mx-auto text-lg px-8 py-3"}>
        {isLoading ? t('wizard.opening') : t('wizard.open')} <ArrowRight size={18} />
      </button>
    </div>
  )

  const stepViews = [renderWelcome, renderAdmin, renderTier, renderPrinter, renderNetwork, renderDone]

  return (
    <div className="min-h-screen flex items-center justify-center p-4 bg-[var(--brand-content-bg)] setup-wizard">
      <div className="w-full max-w-lg">
        {stepIndicator()}
        <div className="rounded-md p-8 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] shadow-2xl">
          {stepViews[step]()}
        </div>
        <p className="text-center text-white/20 text-xs mt-4">
          O.D.I.N. {'\u00B7'} Orchestrated Dispatch & Inventory Network
        </p>
      </div>
    </div>
  )
}
