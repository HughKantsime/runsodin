import { useTranslation } from '../../contexts/I18nContext'
import { connectionState, nozzleType } from './printerLabels'
import { useState, useEffect, useRef, useId, type FormEvent, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { Lock, CheckCircle, XCircle } from 'lucide-react'
import clsx from 'clsx'
import { printers, getPlugConfig, testPlug, type PlugTestResult } from '../../api'
import { mqttBroker } from '../../api/system'
import type { CameraSearchReason } from '../../api/printers'
import type { ApiError } from '../../api/client'
import type { PlugConfig } from '../../types'
import { canDo, getCurrentUser } from '../../permissions'
import { PRINTER_TYPE_OPTIONS, printerTypeLabel, supportLevelOfType, experimentalWarning } from '../../utils/supportLevels'
import { Modal } from '../ui'
import { connectionFailureMessage, isRackPrinter, isP3C, detectedBambuModel, bambuSlotCounts } from '../../utils/shared'
import bambuModels from '../../utils/bambuModels.json'
import MoonrakerDiscovery from './MoonrakerDiscovery'

// TODO: type this properly — runtime printer has extra fields
interface PrinterLike {
  id: number
  name: string
  nickname?: string | null
  model?: string | null
  slot_count: number
  api_type?: string | null
  api_host?: string | null
  api_key?: string | null
  camera_url?: string | null
  camera_enabled?: boolean
  org_write_allowed?: boolean
  nozzle_diameter?: number | null
  nozzle_type?: string | null
  tags?: string[]
  timelapse_enabled?: boolean
  shared?: boolean
  last_seen?: string | null
  bed_x_mm?: number | null
  bed_y_mm?: number | null
  plug_type?: string
  plug_host?: string
  plug_topic?: string
  plug_entity?: string
  plug_token?: string
  has_api_key?: boolean
  [key: string]: any
}

interface PrinterModalProps {
  defaultBedClear?: number | null
  isOpen: boolean
  onClose: () => void
  onSubmit: (data: any, printerId?: number) => void
  printer?: PrinterLike | null
  onSyncAms?: (printerId: number) => void
  onCameraFound?: () => void
}

interface FormData {
  name: string
  nickname?: string
  model: string
  modelBeforeP3C?: string
  slot_count?: number
  api_type: string
  api_host: string
  serial: string
  access_code: string
  camera_url?: string
  plug_type?: string
  plug_host?: string
  plug_topic?: string
  plug_energy_source?: string
  plug_entity?: string
  plug_token?: string
  plug_auto_on?: boolean
  plug_auto_off?: boolean
  plug_cooldown?: string
  tags?: string[]
  timelapse_enabled?: boolean
  shared?: boolean
  bed_x_mm?: string
  bed_y_mm?: string
  api_key_field?: string
  [key: string]: any
}

type TestStatus = 'testing' | 'success' | 'error' | null

/** The details a connection test covers; a passing test only vouches for these exact values. */
function connectionKey(form: Pick<FormData, 'api_type' | 'api_host' | 'serial' | 'access_code' | 'api_key_field'>): string {
  return [form.api_type, form.api_host, form.serial, form.access_code, form.api_key_field || ''].join('\n')
}

export const KNOWN_PRINTER_BEDS: Record<string, [number, number]> = {
  'x1 carbon': [256, 256],
  'x1c': [256, 256],
  'x1e': [256, 256],
  'x1': [256, 256],
  'p1s': [256, 256],
  'p1p': [256, 256],
  'a1 mini': [180, 180],
  'a1': [256, 256],
  'h2d pro': [350, 320],
  'h2d': [350, 320],
  'h2s': [340, 320],
  'h2c': [330, 320],
  'h3c': [330, 320],
  'p2s': [256, 256],
  'p3c': [256, 256],
  'mk4': [250, 210],
  'mk3': [250, 210],
  'mini': [180, 180],
  'ender 3': [220, 220],
  'ender-3': [220, 220],
  'voron': [300, 300],
}

// The relay accepts fewer spellings for generated cameras than for model identification.
function bambuCameraHint(model: string) {
  const value = model.trim()
  const product = value.toUpperCase().replace(/[-_\s]+/g, ' ').trim().replace(/^BAMBU LAB /, '')
  return bambuModels.find(row => row.hint === 'manual' || row.cameraInputs === 'normalized'
    ? row.code === value.toUpperCase() || row.model.toUpperCase() === product
    : Array.isArray(row.cameraInputs) && row.cameraInputs.includes(value))?.hint
}

function lookupBedSize(modelStr: string): [number, number] | null {
  if (!modelStr) return null
  const lower = modelStr.toLowerCase()
  for (const [key, dims] of Object.entries(KNOWN_PRINTER_BEDS)) {
    if (lower.includes(key)) return dims
  }
  return null
}

function MqttPlugHint() {
  const { t } = useTranslation()
  const user = getCurrentUser()
  const isSuperadmin = user?.role === 'admin' && user.group_id == null
  const [missingHost, setMissingHost] = useState(false)
  useEffect(() => {
    if (!isSuperadmin) return
    let cancelled = false
    mqttBroker.get().then(({ host }) => {
      if (!cancelled) setMissingHost(host.trim() === '')
    }).catch(() => { /* An unavailable setting doesn't mean the host is missing. */ })
    return () => { cancelled = true }
  }, [isSuperadmin])

  if (isSuperadmin && !missingHost) return null
  return <p className="text-xs text-[var(--brand-text-secondary)] [overflow-wrap:anywhere]">
    {isSuperadmin
      ? <a className="underline" href="/settings?tab=general#settings-mqtt" target="_blank" rel="noopener noreferrer">
          {t('mqtt.plug_link')}
        </a>
      : t('mqtt.plug_hint')}
  </p>
}

type PlugFields = Pick<FormData, 'plug_type' | 'plug_host' | 'plug_topic' | 'plug_energy_source' | 'plug_entity' | 'plug_token'
  | 'plug_auto_on' | 'plug_auto_off' | 'plug_cooldown'>
const EMPTY_PLUG: PlugFields = { plug_type: '', plug_host: '', plug_topic: '', plug_entity: '' }

/** Form fields for a stored plug config (GET /printers/{id}/plug). */
function plugFieldsFromConfig(config: PlugConfig): PlugFields {
  const type = config.type || ''
  return {
    plug_type: type,
    plug_auto_on: config.auto_on ?? true,
    plug_auto_off: config.auto_off ?? true,
    plug_cooldown: String(config.cooldown_minutes ?? 5),
    plug_host: type === 'mqtt' ? '' : config.host || '',
    plug_topic: type === 'mqtt' ? config.entity_id || '' : '',
    plug_energy_source: type === 'mqtt' ? config.energy_source || '' : '',
    plug_entity: type === 'homeassistant' ? config.entity_id || '' : '',
  }
}

function plugConnection(form: PlugFields): PlugConfig {
  const type = form.plug_type
  return {
    type: type as PlugConfig['type'],
    host: type === 'mqtt' ? null : form.plug_host || null,
    entity_id: type === 'mqtt' ? form.plug_topic || null : type === 'homeassistant' ? form.plug_entity || null : null,
    ...(type === 'homeassistant' && form.plug_token ? { auth_token: form.plug_token } : {}),
  }
}

function cooldownMinutes(value = '5') {
  const minutes = Number(value)
  return value.trim() && Number.isInteger(minutes) && minutes >= 0 && minutes <= 1440 ? minutes : null
}

/** Omit unchanged fields from PUT, including the write-only token. */
export function plugConfigToSave(form: FormData, baseline: PlugFields): Partial<PlugConfig> | null | undefined {
  if (!form.plug_type) return baseline.plug_type ? null : undefined
  const current = plugConnection(form)
  const saved = plugConnection(baseline)
  const changes: Partial<PlugConfig> = {}
  if (current.type !== saved.type) changes.type = current.type
  if (current.host !== saved.host) changes.host = current.host
  if (current.entity_id !== saved.entity_id) changes.entity_id = current.entity_id
  const energySource = form.plug_energy_source?.trim() || ''
  if (current.type === 'mqtt' && energySource !== (baseline.plug_energy_source || '')) {
    changes.energy_source = energySource || null
  }
  if (current.auth_token) changes.auth_token = current.auth_token
  if ((form.plug_auto_on ?? true) !== (baseline.plug_auto_on ?? true)) changes.auto_on = form.plug_auto_on ?? true
  if ((form.plug_auto_off ?? true) !== (baseline.plug_auto_off ?? true)) changes.auto_off = form.plug_auto_off ?? true
  const minutes = cooldownMinutes(form.plug_cooldown)
  if (minutes !== null && minutes !== cooldownMinutes(baseline.plug_cooldown)) changes.cooldown_minutes = minutes
  return Object.keys(changes).length ? changes : undefined
}

function PlugTestButton({ printerId, connection }: { printerId?: number, connection: PlugConfig }) {
  const { t } = useTranslation()
  const hint = useId()
  const revision = useRef(0)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<PlugTestResult | 'failed' | null>(null)
  useEffect(() => {
    revision.current++
    setResult(null)
  }, [printerId, connection.type, connection.host, connection.entity_id, connection.auth_token])

  async function check() {
    if (!printerId || busy) return
    const version = revision.current
    setBusy(true)
    setResult(null)
    try {
      const response = await testPlug(printerId, connection)
      if (revision.current === version) setResult(response)
    } catch {
      if (revision.current === version) setResult('failed')
    } finally {
      setBusy(false)
    }
  }

  function message(response: PlugTestResult | 'failed') {
    if (response === 'failed') return t('setupPrinter.failed_to_test_connection')
    const { ok, reason, power_state } = response
    if (ok && power_state) return power_state === 'on' ? t('setupPrinter.plug_answer_on') : t('setupPrinter.plug_answer_off')
    if (reason === 'not_supported') {
      if (power_state === 'on') return t('setupPrinter.plug_mqtt_on')
      if (power_state === 'off') return t('setupPrinter.plug_mqtt_off')
      return t('setupPrinter.plug_mqtt_unknown')
    }
    if (reason === 'invalid') return t('setupPrinter.plug_invalid')
    if (reason === 'refused') return t('setupPrinter.plug_refused')
    if (reason === 'blocked') return t('setupPrinter.plug_blocked')
    if (reason === 'bad_response') return t('setupPrinter.plug_bad_response')
    return t('setupPrinter.plug_unreachable')
  }

  return <div>
    <button type="button" onClick={check} disabled={!printerId || busy} aria-busy={busy}
      aria-describedby={printerId ? undefined : hint}
      className="min-h-11 px-4 py-2 text-sm rounded-md border border-[var(--brand-card-border)] hover:bg-[var(--brand-card-border)] disabled:opacity-60">
      {busy ? t('setupPrinter.testing') : t('setupPrinter.plug_test')}
    </button>
    {!printerId && <p id={hint} className="mt-1 text-xs text-[var(--brand-text-muted)]">{t('setupPrinter.plug_save_first')}</p>}
    <p role="status" className="mt-1 text-sm text-[var(--brand-text-secondary)]">{result && message(result)}</p>
  </div>
}

export default function PrinterModal({ isOpen, onClose, onSubmit, printer, onSyncAms, onCameraFound, defaultBedClear }: PrinterModalProps) {
  const { t } = useTranslation()
  const cameraMessages: Record<CameraSearchReason, string> = {
    printer_unreachable: t('setupPrinter.odin_could_not_read_the_webcam'),
    no_webcam_listed: t('setupPrinter.the_printer_has_no_webcams_listed'),
    no_mjpeg_webcam: t('setupPrinter.the_printer_has_no_enabled_mjpeg'),
    not_same_host: t('setupPrinter.the_camera_is_on_another_device'),
    no_answer: t('setupPrinter.the_camera_did_not_return_a'),
    blocked_by_policy: t('setupPrinter.odin_s_network_policy_blocks_this'),
  }
  const bedClearHintId = useId()
  const plugHintId = useId()
  const energyHintId = useId()
  const [formData, setFormData] = useState<FormData>({
    name: '',
    nickname: '',
    camera_url: '',
    model: '',
    api_type: '',
    api_host: '',
    serial: '',
    access_code: '',
  })
  const cameraRequest = useRef(0)
  const [cameraAction, setCameraAction] = useState<'find' | 'enable' | null>(null)
  const [cameraWritable, setCameraWritable] = useState(printer?.org_write_allowed)
  const [cameraEnabled, setCameraEnabled] = useState(printer?.camera_enabled)
  const [cameraMessage, setCameraMessage] = useState('')
  const [foundCamera, setFoundCamera] = useState<string | null>(null)

  useEffect(() => {
    setCameraMessage('')
    setCameraAction(null)
    setCameraWritable(printer?.org_write_allowed)
    setCameraEnabled(printer?.camera_enabled)
    setFoundCamera(null)
    return () => { cameraRequest.current += 1 }
  }, [printer, isOpen])

  async function findCamera() {
    if (!printer || cameraAction) return
    const request = ++cameraRequest.current
    setCameraAction('find')
    setCameraMessage('')
    try {
      const result = await printers.rediscoverCamera(printer.id)
      if (result.found) onCameraFound?.()
      if (request !== cameraRequest.current) return
      setCameraEnabled(result.camera_enabled)
      if (result.found === true) {
        setFormData(prev => ({ ...prev, camera_url: result.camera_url }))
        setFoundCamera(result.camera_url)
        setCameraMessage(t('setupPrinter.camera_address_updated'))
      } else if (result.pickup_reason === 'different_host' && result.host) {
        setCameraMessage(t('setupPrinter.the_printer_lists_a_camera_on', { host: result.host }))
      } else if (result.pickup_reason === 'invalid') {
        setCameraMessage(t('setupPrinter.the_printer_lists_a_camera_address'))
      } else {
        setCameraMessage(Object.prototype.hasOwnProperty.call(cameraMessages, result.reason) ? cameraMessages[result.reason] : result.reason)
      }
    } catch {
      if (request === cameraRequest.current) setCameraMessage(t('setupPrinter.the_camera_search_could_not_finish'))
    } finally {
      if (request === cameraRequest.current) setCameraAction(null)
    }
  }

  const canTurnCameraOn = cameraEnabled === false && cameraWritable === true && canDo('printers.edit')

  async function turnCameraOn() {
    if (!printer || !canTurnCameraOn || cameraAction) return
    const request = ++cameraRequest.current
    setCameraAction('enable')
    setCameraMessage('')
    try {
      const { camera_enabled: enabled } = await printers.toggleCamera(printer.id, true)
      onCameraFound?.()
      if (request !== cameraRequest.current) return
      setCameraEnabled(enabled)
      setCameraMessage(enabled ? t('setupPrinter.camera_is_on') : t('setupPrinter.the_camera_could_not_be_turned'))
    } catch (error) {
      if (request !== cameraRequest.current) return
      const status = (error as ApiError)?.status
      if (status === 403 || status === 404) {
        setCameraWritable(false)
        setCameraMessage(t('setupPrinter.you_do_not_have_permission_to'))
        onCameraFound?.()
      } else {
        setCameraMessage(t('setupPrinter.the_camera_could_not_be_turned_2'))
      }
    } finally {
      if (request === cameraRequest.current) setCameraAction(null)
    }
  }

  const [plugBaseline, setPlugBaseline] = useState<PlugFields>(EMPTY_PLUG)
  const [plugLoadedFor, setPlugLoadedFor] = useState<PrinterLike | null>(null)
  const plugLoading = !!printer?.id && plugLoadedFor !== printer
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [testStatus, setTestStatus] = useState<TestStatus>(null)
  const [testMessage, setTestMessage] = useState('')
  // Connection details known to work: the saved ones when editing, or the last ones that passed a test.
  const [verifiedConnection, setVerifiedConnection] = useState<{ key: string, model?: string, slots?: number } | null>(null)
  const [confirmSave, setConfirmSave] = useState(false)
  const [modelOverride, setModelOverride] = useState(false)
  const [slotOverride, setSlotOverride] = useState(false)
  const [savedSerial, savedCode] = printer?.api_key?.includes('|') ? printer.api_key.split('|') : ['', '']
  const savedP3C = printer?.api_type === 'bambu' && isP3C({ ...printer, serial: savedSerial })
  const savedModel = savedP3C ? 'P3C' : printer?.model || ''

  useEffect(() => {
    setSubmitError(null)
    if (printer) {
      const savedConnection = {
        api_type: printer.api_type || '', api_host: printer.api_host || '', serial: savedSerial, access_code: savedCode,
      }
      setVerifiedConnection({ key: connectionKey(savedConnection) })
      setFormData({
        ...savedConnection,
        name: printer.name || '',
        nickname: printer.nickname || '',
        model: savedModel,
        camera_url: printer.camera_source === 'auto' ? '' : printer.camera_url || '',
        ...EMPTY_PLUG,
        tags: printer.tags || [],
        timelapse_enabled: printer.timelapse_enabled || false,
        shared: printer.shared || false,
        wait_for_plate_clear: printer.wait_for_plate_clear ?? false,
        bed_clear_minutes: printer.bed_clear_minutes ?? '',
      })
    } else {
      setVerifiedConnection(null)
      setFormData({ name: '', nickname: '', model: '', api_type: '', api_host: '', serial: '', access_code: '', camera_url: '', plug_type: '', plug_host: '', plug_topic: '', plug_entity: '', plug_token: '', tags: [], timelapse_enabled: false, shared: false })
    }
    setPlugBaseline(EMPTY_PLUG)
    setConfirmSave(false)
    setTestStatus(null)
    setTestMessage('')
    setModelOverride(false)
    setSlotOverride(false)
  }, [printer, isOpen, savedModel, savedSerial, savedCode])

  // The printer list does not carry plug settings; load them for editing.
  useEffect(() => {
    setPlugLoadedFor(null)
    if (!isOpen || !printer?.id) return
    let cancelled = false
    getPlugConfig(printer.id).then(config => {
      if (cancelled || !config || typeof config !== 'object' || !('configured' in config)) return
      const fields = plugFieldsFromConfig(config)
      setPlugBaseline(fields)
      setFormData(prev => ({ ...prev, ...fields, plug_token: '' }))
    }).catch(() => { /* plug settings stay empty; saving them still works */ })
      .finally(() => { if (!cancelled) setPlugLoadedFor(printer) })
    return () => { cancelled = true }
  }, [printer, isOpen])

  // Each axis follows the model until the user edits it, including an explicit clear.
  const changedModel = formData.model !== savedModel
  const p3c = formData.api_type === 'bambu' && isP3C(formData)
  const switchingP3C = changedModel && (savedP3C || p3c)
  const defaultBed = printer && !switchingP3C ? [printer.bed_x_mm, printer.bed_y_mm] : lookupBedSize(formData.model)
  const bed = {
    bed_x_mm: formData.bed_x_mm ?? defaultBed?.[0] ?? '',
    bed_y_mm: formData.bed_y_mm ?? defaultBed?.[1] ?? '',
  }

  const cc2 = formData.api_type === 'elegoo_cc2'
  const raise3d = formData.api_type === 'raise3d'
  const savedRaise3d = raise3d && printer?.api_type === 'raise3d' && printer.has_api_key
  const keepRaise3dPassword = savedRaise3d && !formData.api_key_field
  const keepCc2Credential = cc2 && printer?.api_type === 'elegoo_cc2' && !formData.serial && !formData.access_code

  const connection = connectionKey(formData)
  const current = useRef({ connection, p3c, raise3d })
  current.current = { connection, p3c, raise3d }

  function selectModel(selected: string) {
    const inferred = detectedBambuModel(formData.serial)
    setFormData(prev => ({ ...prev, model: inferred || selected, modelBeforeP3C: inferred ? selected : undefined }))
  }

  function changeSerial(serial: string) {
    const inferred = detectedBambuModel(serial)
    if (!inferred && (!p3c || formData.modelBeforeP3C == null)) {
      setFormData(prev => ({ ...prev, serial }))
      return
    }
    setTestStatus(null)
    setTestMessage('')
    setFormData(prev => ({
      ...prev, serial, model: inferred || (prev.modelBeforeP3C ?? savedModel),
      modelBeforeP3C: prev.modelBeforeP3C ?? prev.model,
    }))
  }

  const handleTestConnection = async () => {
    if (!formData.api_host) {
      setTestStatus('error')
      setTestMessage(t('setupPrinter.please_fill_in_the_ip_address'))
      return
    }
    if (raise3d && !formData.api_key_field?.trim()) {
      setTestStatus('error')
      setTestMessage(t('setupPrinter.raise3d_required'))
      return
    }
    if (cc2 && !formData.serial) {
      setTestStatus('error')
      setTestMessage(t('setupPrinter.enter_the_printer_serial_number_to'))
      return
    }
    if (formData.api_type === 'bambu' && (!formData.serial || !formData.access_code)) {
      setTestStatus('error')
      setTestMessage(t('setupPrinter.please_fill_in_serial_and_access'))
      return
    }

    setTestStatus('testing')
    setTestMessage(t('setupPrinter.connecting_to_printer'))
    setConfirmSave(false)
    function discardStaleResult(detected?: string) {
      if (connection === current.current.connection || !(raise3d || current.current.raise3d || savedP3C || p3c || current.current.p3c || detected === 'P3C')) return false
      setTestStatus(null)
      setTestMessage('')
      return true
    }

    try {
      const result = await printers.testConnection({
        api_type: formData.api_type || 'bambu',
        api_host: formData.api_host,
        serial: formData.serial,
        ...(!cc2 && formData.api_type !== 'bambu' && formData.api_type !== 'anycubic_lan' && formData.api_key_field ? { api_key: formData.api_key_field } : {}),
        access_code: formData.access_code
      })

      const detected = formData.api_type === 'bambu' ? detectedBambuModel(formData.serial, result.model) : undefined
      if (discardStaleResult(detected)) return
      const p3cTest = savedP3C || p3c || detected === 'P3C'
      if (result.success) {
        setTestStatus('success')
        const detail = result.detail
        const model = (p3cTest && detected) || formData.model || result.model
        const rack = isRackPrinter({ ...formData, model })
        const state = connectionState(String(result.state), t)
        const slots = result.ams_slots || 0
        setTestMessage(rack ? t('setupPrinter.connected_count_rack_positions', { count: bambuSlotCounts(model)[0] })
          : detail ? t('setupPrinter.connected_detail', { detail })
          : result.ams_ht_slots != null
            ? t('setupPrinter.connected_state_state_bed_bed_temp', { state, bed_temp: result.bed_temp, count: slots, ams_ht_slots: result.ams_ht_slots })
            : t('setupPrinter.connected_state_state_bed_bed_temp_2', { state, bed_temp: result.bed_temp, count: slots }))
        setVerifiedConnection({ key: connection, model: detected, slots: result.ams_slots })
        if (p3cTest && detected) {
          setFormData(prev => ({ ...prev, model: detected, modelBeforeP3C: prev.modelBeforeP3C ?? prev.model }))
        } else if (result.model && result.model !== 'Unknown' && !formData.model) {
          setFormData(prev => ({ ...prev, model: result.model }))
        }
        const restoredSlots = formData.modelBeforeP3C != null && formData.slot_count != null
        if (!printer && !rack && !restoredSlots && result.ams_slots != null && result.ams_slots > 0 &&
            (formData.api_type !== 'bambu' || bambuSlotCounts(model).includes(result.ams_slots))) {
          setFormData(prev => ({ ...prev, slot_count: result.ams_slots }))
        }
      } else {
        setVerifiedConnection(null)
        setTestStatus('error')
        setTestMessage(connectionFailureMessage(result.reason, formData.api_type || 'bambu', result.error || t('setupPrinter.connection_failed'), t))
      }
    } catch (err) {
      if (discardStaleResult()) return
      setVerifiedConnection(null)
      setTestStatus('error')
      setTestMessage(t('setupPrinter.failed_to_test_connection'))
    }
  }

  // A printer with connection details that have not passed a test (failed, never run, or
  // changed since) is saved only after the user confirms.
  const verified = verifiedConnection?.key === connection ? verifiedConnection : null
  const connectionUnverified = !!formData.api_type && !verified

  const cameraHint = formData.api_type === 'bambu' ? bambuCameraHint(formData.model) : undefined
  // Older Bambu type spellings have the same address limits, but no built-in camera lookup.
  const legacyBambuCamera = formData.api_type !== 'bambu' && formData.api_type.trim().toLowerCase() === 'bambu'
  const savedCamera = foundCamera ?? (printer?.camera_source === 'auto' ? '' : printer?.camera_url || '')
  const identity = { ...formData, machine_type: switchingP3C ? null : printer?.machine_type }
  const rack = isRackPrinter(identity)
  const counts = formData.api_type === 'bambu' || rack ? bambuSlotCounts(formData.model, identity.machine_type) : [1, 4, 5, 8, 9, 12, 16]
  const legacy = printer && printer.api_type === 'bambu' && formData.api_type === 'bambu' &&
    !changedModel && !counts.includes(printer.slot_count)
  const reportedCount = verified?.slots && counts.includes(verified.slots) ? verified.slots : undefined
  const defaultCount = savedP3C && changedModel
    ? reportedCount ?? bambuModels.find(row => row.model === formData.model)?.slots ?? 4
    : printer?.slot_count || 4
  const slotCount = rack && !legacy ? counts[0] : formData.slot_count ?? defaultCount
  const needsCount = formData.api_type === 'bambu' && !legacy && !counts.includes(slotCount)
  const slotOptions = <>
    {needsCount && <option value="" disabled>{t('setupPrinter.choose_a_slot_count')}</option>}
    {legacy && <option value={printer.slot_count}>{t('setupPrinter.count_slots_current', { count: printer.slot_count })}</option>}
    {counts.map(n => <option key={n} value={n}>{n === 1 ? t('setupPrinter.1_slot_no_ams') : n === 5 ? t('setupPrinter.5_slots_ams_ht_slot')
      : rack ? t('setupPrinter.count_rack_positions', { count: n }) : n === 9 ? t('setupPrinter.9_slots_2x_ams_ht_slot') : t('setupPrinter.count_slots_number_x_ams', { count: n, number: n / 4 })}</option>)}
  </>

  const cooldown = formData.plug_cooldown ?? '5'
  const invalidCooldown = !!formData.plug_type && formData.plug_auto_off !== false && cooldownMinutes(cooldown) === null

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (invalidCooldown) return
    if (raise3d && (!formData.api_host.trim() || (!keepRaise3dPassword && !formData.api_key_field?.trim()))) {
      setSubmitError(t('setupPrinter.raise3d_required'))
      return
    }
    if (needsCount) {
      setSubmitError(t('setupPrinter.choose_a_slot_count_for_this'))
      return
    }
    setSubmitError(null)
    const cameraUrl = formData.camera_url || ''
    const cameraChanged = cameraUrl !== savedCamera
    const maskedCamera = cameraUrl.includes('***@')
      || /[?&](?:user|username|usr|login|password|pass|passwd|pwd|token|auth|key|secret|api_key|apikey|access_code|sig)=\*\*\*(?:[&#]|$)/i.test(cameraUrl.trim())
      || /^rtsps?:\/\/[^/?#]+:(?:7441|7447)\/\*\*\*(?:[?#]|$)/i.test(cameraUrl.trim())
    if (cameraChanged && maskedCamera) {
      setSubmitError(t('setupPrinter.enter_a_complete_replacement_camera_url'))
      return
    }

    const submitData: any = {
      name: formData.name,
      wait_for_plate_clear: formData.wait_for_plate_clear ?? false,
      bed_clear_minutes: formData.bed_clear_minutes == null || formData.bed_clear_minutes === '' ? null : Number(formData.bed_clear_minutes),
      nickname: formData.nickname || null,
      ...(!printer || modelOverride || changedModel ? { model: formData.model } : {}),
      ...(!printer || slotCount !== printer.slot_count ? { slot_count: slotCount } : {}),
      tags: formData.tags || [],
      timelapse_enabled: formData.timelapse_enabled || false,
      shared: formData.shared || false,
    }

    if (printer && switchingP3C && verified?.model === formData.model) {
      submitData.machine_type = formData.model
    }
    for (const axis of ['bed_x_mm', 'bed_y_mm'] as const) {
      const value = bed[axis] === '' ? null : Number(bed[axis])
      if (value !== (printer?.[axis] ?? null)) submitData[axis] = value
    }
    if (cameraChanged) submitData.camera_url = cameraUrl || null
    // Saved separately through PUT/DELETE /printers/{id}/plug by the caller.
    const plug = plugConfigToSave(formData, plugBaseline)
    if (plug !== undefined) submitData.plug = plug
    if (formData.api_type || printer?.api_type) submitData.api_type = formData.api_type || null
    if (formData.api_host) submitData.api_host = formData.api_host
    if (cc2 && (!formData.api_host || (!keepCc2Credential && !formData.serial))) {
      setSubmitError(t('setupPrinter.enter_the_printer_address_and_serial'))
      return
    }
    if (cc2 && !keepCc2Credential) submitData.api_key = `${formData.serial}|${formData.access_code}`
    if (formData.api_type === 'bambu' && formData.serial && formData.access_code) {
      submitData.api_key = `${formData.serial}|${formData.access_code}`
    }

    if (!cc2 && formData.api_type !== 'bambu' && formData.api_type !== 'anycubic_lan' && formData.api_key_field) {
      submitData.api_key = formData.api_key_field
    }
    if (connectionUnverified && !confirmSave) {
      setConfirmSave(true)
      return
    }
    setConfirmSave(false)
    onSubmit(submitData, printer?.id)
  }

  const isEditing = !!printer
  const showBambuFields = formData.api_type === 'bambu'
  const detectedCount = showBambuFields && printer?.last_seen && (legacy || counts.includes(printer.slot_count))
  const showConnectionFields = !!formData.api_type && formData.api_type !== ''

  return (
    <Modal isOpen={isOpen} onClose={onClose} title={isEditing ? t('setupPrinter.edit_printer') : t('setupPrinter.add_new_printer')} size="lg">
      <form onSubmit={handleSubmit} className="space-y-4">
        {submitError && <p role="alert" className="text-sm text-red-400">{submitError}</p>}
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('setupPrinter.machine_id')} {!isEditing && '*'}</label>
          <input type="text" required={!isEditing} value={formData.name} onChange={(e) => setFormData(prev => ({ ...prev, name: e.target.value.replace(/\s+/g, '-') }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('setupPrinter.e_g_p1s_01_x1c_floor2')} />
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.unique_identifier_used_in_logs_and')}</p>
        </div>
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('setupPrinter.display_name')}</label>
          <input type="text" value={formData.nickname} onChange={(e) => setFormData(prev => ({ ...prev, nickname: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('setupPrinter.e_g_big_bertha_optional')} />
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.friendly_label_shown_on_cards_and')}</p>
        </div>
        {isEditing && showBambuFields && printer?.model && printer?.last_seen ? (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('printers.model')}</label>
            <div className="flex items-center gap-2">
              <span className="min-w-0 flex-1 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-primary)]">{formData.model}</span>
              <span className="text-xs text-green-400 flex items-center gap-1 whitespace-nowrap"><Lock size={11} /> {t('setupPrinter.auto_detected')}</span>
            </div>
            {!modelOverride ? (
              <button type="button" onClick={() => setModelOverride(true)} className="text-xs text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] mt-1">{t('setupPrinter.override')}</button>
            ) : (
              <select value={formData.model} onChange={e => selectModel(e.target.value)} className="w-full bg-[var(--brand-card-bg)] border border-amber-600 rounded-md px-3 py-2 text-sm mt-2">
                <option value="">{t('price.select_model')}</option>
                {bambuModels.map(({ model }) => <option key={model} value={model}>{model}</option>)}
              </select>
            )}
          </div>
        ) : showBambuFields ? (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('printers.model')}</label>
            <select value={formData.model} onChange={e => selectModel(e.target.value)} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
              <option value="">{t('setupPrinter.will_auto_detect_on_first_connect')}</option>
              {bambuModels.map(({ model }) => <option key={model} value={model}>{model}</option>)}
            </select>
          </div>
        ) : (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('printers.model')}</label>
            <input type="text" value={formData.model} onChange={(e) => setFormData(prev => ({ ...prev, model: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('setupPrinter.e_g_prusa_mk4_ender_3')} />
          </div>
        )}
        {isP3C(identity) && <p role="note" className="text-sm text-amber-400">{t('support.experimental')} · {t('support.p3c')}</p>}
        {rack && !legacy ? <p>{t('setupPrinter.count_rack_positions', { count: counts[0] })}</p> : isEditing && !needsCount && !rack && detectedCount ? (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('setupPrinter.filament_slots')}</label>
            <div className="flex items-center gap-2">
              <span className="min-w-0 flex-1 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-primary)]">{legacy && slotCount === printer.slot_count ? t('setupPrinter.count_slots_current', { count: slotCount }) : t('setupPrinter.count_slots', { count: slotCount })}</span>
              <span className="text-xs text-green-400 flex items-center gap-1 whitespace-nowrap"><Lock size={11} /> {t('setupPrinter.auto_detected')}</span>
            </div>
            {!slotOverride ? (
              <button type="button" onClick={() => setSlotOverride(true)} className="text-xs text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] mt-1">{t('setupPrinter.override')}</button>
            ) : (
              <select value={slotCount} onChange={(e) => setFormData(prev => ({ ...prev, slot_count: Number(e.target.value) }))} className="w-full bg-[var(--brand-card-bg)] border border-amber-600 rounded-md px-3 py-2 text-sm mt-2">
                {slotOptions}
              </select>
            )}
            {slotOverride && slotCount !== printer.slot_count && (
              <p className="text-xs text-amber-400 mt-1">{t('setupPrinter.note_changing_slot_count_will_reset')}</p>
            )}
          </div>
        ) : (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('setupPrinter.filament_slots')}</label>
            <select value={needsCount ? '' : slotCount} onChange={(e) => setFormData(prev => ({ ...prev, slot_count: Number(e.target.value) }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
              {slotOptions}
            </select>
            {isEditing && slotCount !== printer?.slot_count && (
              <p className="text-xs text-amber-400 mt-1">{t('setupPrinter.note_changing_slot_count_will_reset')}</p>
            )}
          </div>
        )}

        {isEditing && (printer?.nozzle_diameter || printer?.nozzle_type) && (
          <div className="flex gap-3">
            {printer!.nozzle_diameter && (
              <div className="flex-1">
                <label className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('setupPrinter.nozzle_size')}</label>
                <div className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-secondary)]">{printer!.nozzle_diameter}mm</div>
              </div>
            )}
            {printer!.nozzle_type && (
              <div className="flex-1">
                <label className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('setupPrinter.nozzle_type')}</label>
                <div className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-secondary)]">{nozzleType(printer!.nozzle_type, t)}</div>
              </div>
            )}
          </div>
        )}

        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('setupPrinter.bed_size_optional')}</label>
          <div className="flex gap-2 items-center">
            <input type="number" min="1" step="1" value={bed.bed_x_mm} onChange={(e) => setFormData(prev => ({ ...prev, bed_x_mm: e.target.value }))} className="min-w-0 flex-1 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="X mm" />
            <span className="text-[var(--brand-text-muted)] text-sm">x</span>
            <input type="number" min="1" step="1" value={bed.bed_y_mm} onChange={(e) => setFormData(prev => ({ ...prev, bed_y_mm: e.target.value }))} className="min-w-0 flex-1 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="Y mm" />
            <span className="text-[var(--brand-text-muted)] text-xs whitespace-nowrap">mm</span>
          </div>
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.used_to_verify_file_compatibility_before')}</p>
        </div>

        <div>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={formData.wait_for_plate_clear ?? false}
              aria-describedby={bedClearHintId + '-dispatch'}
              onChange={e => setFormData(prev => ({ ...prev, wait_for_plate_clear: e.target.checked }))} />
            {t('setupPrinter.wait_for_plate_cleared_before_the')}
          </label>
          <p id={bedClearHintId + '-dispatch'} className="text-xs text-[var(--brand-text-muted)] mt-1">
            {t('setupPrinter.after_a_print_finishes_automatic_dispatch')}
          </p>
        </div>
        <div>
          <label className="block text-sm">{t('setupPrinter.bed_clear_time_minutes')}
            <input type="number" min="0" max="120" step="1" value={formData.bed_clear_minutes ?? ''}
              aria-describedby={bedClearHintId}
              placeholder={defaultBedClear == null ? t('setupPrinter.farm_default') : String(defaultBedClear)}
              onChange={e => setFormData(prev => ({ ...prev, bed_clear_minutes: e.target.value }))}
              className="block min-h-[44px] w-full min-w-0 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] px-3 py-2" />
          </label>
          <p id={bedClearHintId} className="text-xs text-[var(--brand-text-muted)] mt-1">
            {defaultBedClear == null ? t('setupPrinter.leave_empty_to_use_the_farm') : t('setupPrinter.leave_empty_to_use_the_farm_2', { count: defaultBedClear })}
          </p>
        </div>
        <div className="border-t border-[var(--brand-card-border)] pt-4 mt-4">
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-2">{t('setupPrinter.printer_connection_optional')}</label>
          <select value={formData.api_type} onChange={(e) => {
            const api_type = e.target.value
            setFormData(prev => ({
              ...prev, api_type,
              ...((cc2 || api_type === 'elegoo_cc2' || raise3d || api_type === 'raise3d') && { serial: '', access_code: '', api_key_field: '' }),
              slot_count: !isEditing && api_type === 'bambu' && prev.slot_count && !bambuSlotCounts(prev.model).includes(prev.slot_count)
                ? 4 : prev.slot_count,
            }))
          }} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
            <option value="">{t('setupPrinter.manual_no_connection')}</option>
            {PRINTER_TYPE_OPTIONS.map(option => (
              <option key={option.value} value={option.value} disabled={option.disabled}>{printerTypeLabel(option, t)}</option>
            ))}
          </select>
          {supportLevelOfType(formData.api_type) === 'experimental' && (
            <p role="note" className="text-xs text-amber-400 mt-2">{experimentalWarning(formData.api_type, t)}</p>
          )}
        </div>

        {showConnectionFields && (
          <>
            <div>
              <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('setupPrinter.printer_ip_address')}</label>
              <input type="text" required={raise3d} value={formData.api_host} onChange={(e) => setFormData(prev => ({ ...prev, api_host: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('setupPrinter.e_g_192_168_1_100')} />
              {formData.api_type === 'bambu' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.find_this_on_the_printer_network')}</p>}
              {formData.api_type === 'moonraker' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.ip_of_your_klipper_printer_running')}</p>}
              {formData.api_type === 'moonraker' && !printer && <MoonrakerDiscovery onPick={address => setFormData(prev => ({ ...prev, api_host: address }))} />}
              {formData.api_type === 'prusalink' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.ip_of_your_prusa_printer_with')}</p>}
              {formData.api_type === 'octoprint' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.address_of_your_octoprint_server_add')}</p>}
              {raise3d && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.raise3d_hint')}</p>}
              {formData.api_type === 'ultimaker' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.ip_of_your_ultimaker_s_series')}</p>}
              {formData.api_type === 'anycubic_lan' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.enable_lan_mode_on_the_printer')}</p>}
              {formData.api_type === 'elegoo' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.ip_of_your_elegoo_printer_sdcp')}</p>}
            </div>
            {cc2 && <>
              <div>
                <label htmlFor="cc2-serial" className="block text-sm mb-1">{t('labels.serial')}</label>
                <input id="cc2-serial" value={formData.serial} onChange={e => setFormData(prev => ({ ...prev, serial: e.target.value.trim() }))}
                  className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2" />
              </div>
              <div>
                <label htmlFor="cc2-access" className="block text-sm mb-1">{t('setupPrinter.access_code_optional')}</label>
                <input id="cc2-access" type="password" autoComplete="off" value={formData.access_code} onChange={e => setFormData(prev => ({ ...prev, access_code: e.target.value }))}
                  className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2" />
                <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.find_the_code_under_settings_lan')}</p>
                {printer?.api_type === 'elegoo_cc2' && <p className="text-xs mt-1">{t('setupPrinter.leave_both_fields_blank_to_keep')}</p>}
              </div>
            </>}
            {formData.api_type === 'bambu' && (
            <div>
              <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('setupPrinter.serial_number')}</label>
              <input type="text" value={formData.serial} onChange={e => changeSerial(e.target.value)} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 font-mono text-sm" placeholder={t('setupPrinter.e_g_00m09a380700000')} />
              <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.find_this_on_the_printer_settings')}</p>
            </div>
            )}
            {formData.api_type === 'bambu' && (
            <div>
              <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('setupPrinter.access_code')}</label>
              <input type="text" value={formData.access_code} onChange={(e) => setFormData(prev => ({ ...prev, access_code: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 font-mono text-sm" placeholder={t('setupPrinter.e_g_12345678')} />
              <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.find_this_on_the_printer_settings_2')}</p>
              <p className="text-xs text-[var(--brand-text-secondary)] mt-2" data-testid="bambu-lan-note">{t('setupPrinter.current_bambu_firmware_only_accepts_odin')}</p>
            </div>
            )}
            {raise3d && (
              <div>
                <label htmlFor="raise3d-access" className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('setupPrinter.raise3d_password')}</label>
                <input id="raise3d-access" type="password" autoComplete="off" required={!savedRaise3d}
                  value={formData.api_key_field || ''} onChange={e => setFormData(prev => ({ ...prev, api_key_field: e.target.value }))}
                  className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
                {savedRaise3d && <p className="text-xs mt-1">{t('setupPrinter.raise3d_keep')}</p>}
              </div>
            )}
            {(formData.api_type === 'moonraker' || formData.api_type === 'prusalink' || formData.api_type === 'octoprint') && (
            <div>
              <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{formData.api_type === 'prusalink' || formData.api_type === 'octoprint' ? t('setupPrinter.api_key') : t('setupPrinter.api_key_optional')}</label>
              <input type="text" value={formData.api_key_field || ''} onChange={(e) => setFormData(prev => ({ ...prev, api_key_field: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 font-mono text-sm" placeholder={formData.api_type === 'prusalink' ? t('setupPrinter.prusalink_api_key_or_username_password') : formData.api_type === 'octoprint' ? t('setupPrinter.octoprint_application_key') : t('setupPrinter.moonraker_api_key_if_required')} />
              {formData.api_type === 'prusalink' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.enter_the_api_key_from_prusalink')}</p>}
              {formData.api_type === 'octoprint' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.create_an_application_key_in_octoprint')}</p>}
            </div>
            )}

            <div>
              <button type="button" onClick={handleTestConnection} disabled={testStatus === 'testing'}
                className={clsx(
                  "w-full px-4 py-2 rounded-md transition-colors flex items-center justify-center gap-2 text-sm",
                  testStatus === 'testing' && "bg-[var(--brand-card-bg)] text-[var(--brand-text-secondary)] cursor-wait",
                  testStatus === 'success' && "bg-green-900/50 text-green-400 border border-green-700",
                  testStatus === 'error' && "bg-red-900/50 text-red-400 border border-red-700",
                  !testStatus && "bg-[var(--brand-card-bg)] hover:bg-[var(--brand-card-border)] text-[var(--brand-text-primary)]"
                )}>
                {testStatus === 'testing' ? (
                  <><span className="animate-spin">{'\u27F3'}</span> {t('setupPrinter.testing')}</>
                ) : testStatus === 'success' ? (
                  <><CheckCircle size={14} /> {t('setupPrinter.connected')}</>
                ) : testStatus === 'error' ? (
                  <><XCircle size={14} /> {t('setupPrinter.failed')}</>
                ) : (
                  t('setupPrinter.test_connection')
                )}
              </button>
              {testMessage && (
                <p data-testid="connection-test-message" className={clsx("text-xs mt-1", testStatus === 'success' ? "text-green-400" : testStatus === 'error' ? "text-red-400" : "text-[var(--brand-text-secondary)]")}>
                  {testMessage}
                </p>
              )}
            </div>
          </>
        )}

        {/* Smart Plug Configuration */}
        {formData.api_type && (
        <fieldset disabled={plugLoading} aria-busy={plugLoading} className="min-w-0 border-t border-[var(--brand-card-border)] pt-4 mt-4">
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-2">{t('setupPrinter.smart_plug_optional')}</label>
          <select value={formData.plug_type || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_type: e.target.value, plug_token: '', plug_energy_source: '' }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm mb-3">
            <option value="">{t('setupPrinter.no_smart_plug')}</option>
            <option value="tasmota">Tasmota (HTTP)</option>
            <option value="mqtt">{t('setupPrinter.mqtt_plug')}</option>
            <option value="homeassistant">Home Assistant</option>
          </select>
          {formData.plug_type === 'tasmota' && (
            <div className="space-y-2">
              <input type="text" value={formData.plug_host || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_host: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('setupPrinter.tasmota_ip_e_g_192_168')} />
            </div>
          )}
          {formData.plug_type === 'mqtt' && (
            <div className="space-y-2">
              <input type="text" value={formData.plug_topic || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_topic: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('setupPrinter.mqtt_topic_e_g_cmnd_plug1')} />
              <p className="text-xs text-[var(--brand-text-muted)]">{t('setupPrinter.publishes_on_off_to_the_configured')}</p>
              <MqttPlugHint />
              <label className="block text-sm text-[var(--brand-text-secondary)]">
                {t('plug.energy_topic')}
                <input type="text" maxLength={255} aria-describedby={energyHintId}
                  value={formData.plug_energy_source || ''}
                  onChange={e => setFormData(prev => ({ ...prev, plug_energy_source: e.target.value }))}
                  className="mt-1 w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
              </label>
              <p id={energyHintId} className="text-xs text-[var(--brand-text-muted)] [overflow-wrap:anywhere]">
                {t('plug.energy_hint')}
              </p>
            </div>
          )}
          {formData.plug_type === 'homeassistant' && (
            <div className="space-y-2">
              <input type="text" value={formData.plug_host || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_host: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('setupPrinter.ha_url_e_g_http_homeassistant')} />
              <input type="text" value={formData.plug_entity || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_entity: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('setupPrinter.entity_id_e_g_switch_printer')} />
              <input type="password" value={formData.plug_token || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_token: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('setupPrinter.long_lived_access_token')} />
              <p className="text-xs text-[var(--brand-text-muted)]">{t('setupPrinter.uses_ha_rest_api_to_control')}</p>
            </div>
          )}
          {formData.plug_type && (
            <div className="mt-3 space-y-2 text-sm">
              <label className="flex items-center gap-2">
                <input type="checkbox" role="switch" checked={formData.plug_auto_on ?? true}
                  onChange={e => setFormData(prev => ({ ...prev, plug_auto_on: e.target.checked }))} />
                {t('setupPrinter.plug_auto_on')}
              </label>
              <label className="flex items-center gap-2">
                <input type="checkbox" role="switch" checked={formData.plug_auto_off ?? true}
                  onChange={e => setFormData(prev => ({ ...prev, plug_auto_off: e.target.checked }))} />
                {t('setupPrinter.plug_auto_off')}
              </label>
              <label className="block text-[var(--brand-text-secondary)]">
                {t('setupPrinter.plug_wait')}
                <input type="number" min={0} max={1440} step={1} required value={cooldown}
                  disabled={formData.plug_auto_off === false} aria-invalid={invalidCooldown} aria-describedby={plugHintId}
                  onChange={e => setFormData(prev => ({ ...prev, plug_cooldown: e.target.value }))}
                  className="mt-1 block w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 disabled:opacity-60" />
              </label>
              <p id={plugHintId} className="text-xs text-[var(--brand-text-muted)]">{t('setupPrinter.plug_wait_hint')}</p>
              {invalidCooldown && <p role="alert" className="text-sm text-red-400">{t('setupPrinter.plug_wait_range')}</p>}
              <PlugTestButton printerId={printer?.id} connection={plugConnection(formData)} />
            </div>
          )}
        </fieldset>
        )}

        {/* Camera URL */}
        <div className="border-t border-[var(--brand-card-border)] pt-4 mt-4">
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('setupPrinter.camera_url_optional')}</label>
          <input type="text" value={formData.camera_url} onChange={(e) => setFormData(prev => ({ ...prev, camera_url: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder={t('setupPrinter.e_g_rtsp_192_168_1')} />
          {cameraEnabled === true && savedCamera && formData.camera_url === '' && (
            <p className="mt-1 text-sm">{t('setupPrinter.saving_with_this_field_empty_turns')}</p>
          )}
          {canTurnCameraOn && (
            <div className="mt-1 text-sm">
              <p>{t('setupPrinter.camera_is_off_for_this_printer')}</p>
              <button type="button" className="min-h-11 underline" disabled={!!cameraAction} onClick={turnCameraOn}>
                {t('setupPrinter.turn_camera_on')}
              </button>
            </div>
          )}
          {printer?.api_type === 'moonraker' && formData.api_type === 'moonraker' && canDo('printers.edit') && (
            <div className="mt-1">
              <button type="button" className="min-h-11 underline" onClick={findCamera} disabled={!!cameraAction}>
                {cameraAction === 'find' ? t('setupPrinter.finding_camera') : t('setupPrinter.find_camera_again')}
              </button>
            </div>
          )}
          {cameraMessage && <p role="status" className="text-xs text-[var(--brand-text-secondary)]">{cameraMessage}</p>}
          {cameraHint === 'chamber' ? (
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.leave_blank_to_auto_detect_the')}</p>
          ) : cameraHint === 'automatic' ? (
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.leave_blank_to_use_the_printer')}</p>
          ) : cameraHint === 'manual' || legacyBambuCamera ? (
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.to_use_a_camera_enter_its')}</p>
          ) : formData.api_type === 'bambu' ? (
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.to_use_a_camera_enter_its_2')}</p>
          ) : (
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.enter_an_rtsp_or_rtsps_address')}</p>
          )}
        </div>

        {/* Tags */}
        <div className="border-t border-[var(--brand-card-border)] pt-4 mt-4">
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('setupPrinter.tags_optional')}</label>
          <div className="flex flex-wrap gap-1.5 mb-2">
            {(formData.tags || []).map(tag => (
              <span key={tag} className="flex items-center gap-1 px-2 py-0.5 bg-[var(--brand-primary)]/20 text-[var(--brand-primary)] text-xs rounded-full border border-[var(--brand-primary)]/30">
                {tag}
                <button type="button" onClick={() => setFormData(prev => ({ ...prev, tags: prev.tags!.filter(t => t !== tag) }))} className="hover:text-red-400">&times;</button>
              </span>
            ))}
          </div>
          <input
            type="text"
            placeholder={t('setupPrinter.type_a_tag_and_press_enter')}
            className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm"
            onKeyDown={(e: ReactKeyboardEvent<HTMLInputElement>) => {
              if (e.key === 'Enter') {
                e.preventDefault()
                const val = (e.target as HTMLInputElement).value.trim()
                if (val && !(formData.tags || []).includes(val)) {
                  setFormData(prev => ({ ...prev, tags: [...(prev.tags || []), val] }))
                }
                ;(e.target as HTMLInputElement).value = ''
              }
            }}
          />
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('setupPrinter.e_g_room_a_pla_only')}</p>
        </div>

        {/* Timelapse */}
        <div className="border-t border-[var(--brand-card-border)] pt-4 mt-4">
          <label className="flex items-center gap-2 cursor-pointer">
            <input type="checkbox" checked={formData.timelapse_enabled || false} onChange={(e) => setFormData(prev => ({ ...prev, timelapse_enabled: e.target.checked }))} className="w-4 h-4 rounded border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] text-[var(--brand-primary)] focus:ring-[var(--brand-primary)]" />
            <span className="text-sm text-[var(--brand-text-primary)]">{t('setupPrinter.enable_timelapse_recording')}</span>
          </label>
          <p className="text-xs text-[var(--brand-text-muted)] mt-1 ml-6">{t('setupPrinter.capture_frames_every_30s_during_prints')}</p>
        </div>

        {/* Shared across orgs (admin only) */}
        {canDo('settings.edit') && (
          <div className="border-t border-[var(--brand-card-border)] pt-4 mt-4">
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={formData.shared || false} onChange={(e) => setFormData(prev => ({ ...prev, shared: e.target.checked }))} className="w-4 h-4 rounded border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] text-[var(--brand-primary)] focus:ring-[var(--brand-primary)]" />
              <span className="text-sm text-[var(--brand-text-primary)]">{t('setupPrinter.shared_across_organizations')}</span>
            </label>
            <p className="text-xs text-[var(--brand-text-muted)] mt-1 ml-6">{t('setupPrinter.visible_to_all_organizations_regardless_of')}</p>
          </div>
        )}

        {confirmSave && connectionUnverified && (
          <p role="alert" data-testid="save-anyway-prompt" className="text-sm text-amber-400">
            {testStatus === 'error'
              ? t('setupPrinter.the_last_connection_test_failed_so')
              : t('setupPrinter.the_connection_has_not_been_tested')}
          </p>
        )}
        <div data-modal-footer className="flex justify-end gap-3 pt-4">
          <button type="button" onClick={onClose} className="px-4 py-2 bg-[var(--brand-card-bg)] hover:bg-[var(--brand-card-border)] rounded-md transition-colors text-sm">{t('common.cancel')}</button>
          {confirmSave && connectionUnverified && (
            <button type="button" onClick={() => setConfirmSave(false)} className="px-4 py-2 bg-[var(--brand-card-bg)] hover:bg-[var(--brand-card-border)] rounded-md transition-colors text-sm">{t('setupPrinter.go_back')}</button>
          )}
          <button type="submit" className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md transition-colors text-sm">{confirmSave && connectionUnverified ? t('setupPrinter.save_anyway') : isEditing ? t('filamentForm.save') : t('printers.add')}</button>
        </div>
      </form>
    </Modal>
  )
}
