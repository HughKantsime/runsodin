import { useState, useEffect, useRef, useId, type FormEvent, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { Lock, CheckCircle, XCircle } from 'lucide-react'
import clsx from 'clsx'
import { printers, getPlugConfig } from '../../api'
import type { CameraSearchReason } from '../../api/printers'
import type { ApiError } from '../../api/client'
import type { PlugConfig } from '../../types'
import { canDo } from '../../permissions'
import { PRINTER_TYPE_OPTIONS, printerTypeLabel, supportLevelOfType, experimentalWarning } from '../../utils/supportLevels'
import { Modal } from '../ui'
import { BAMBU_LAN_NOTE, connectionFailureMessage, isRackPrinter, isP3C, detectedBambuModel, P3C_MONITORING, bambuSlotCounts } from '../../utils/shared'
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
  plug_entity?: string
  plug_token?: string
  tags?: string[]
  timelapse_enabled?: boolean
  shared?: boolean
  bed_x_mm?: string
  bed_y_mm?: string
  api_key_field?: string
  [key: string]: any
}

const cameraMessages: Record<CameraSearchReason, string> = {
  printer_unreachable: 'ODIN could not read the webcam list from this printer.',
  no_webcam_listed: 'The printer has no webcams listed.',
  no_mjpeg_webcam: 'The printer has no enabled MJPEG webcam.',
  not_same_host: 'The camera is on another device, so enter its address in the camera field.',
  no_answer: 'The camera did not return a usable stream.',
  blocked_by_policy: 'ODIN’s network policy blocks this camera address.',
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

type PlugFields = Pick<FormData, 'plug_type' | 'plug_host' | 'plug_topic' | 'plug_entity'>
const EMPTY_PLUG: PlugFields = { plug_type: '', plug_host: '', plug_topic: '', plug_entity: '' }

/** Form fields for a stored plug config (GET /printers/{id}/plug). */
function plugFieldsFromConfig(config: PlugConfig): PlugFields {
  const type = config.type || ''
  return {
    plug_type: type,
    plug_host: type === 'mqtt' ? '' : config.host || '',
    plug_topic: type === 'mqtt' ? config.entity_id || '' : '',
    plug_entity: type === 'homeassistant' ? config.entity_id || '' : '',
  }
}

/**
 * Plug config to save through PUT /printers/{id}/plug, null to remove it,
 * or undefined when the plug fields are unchanged.
 */
export function plugConfigToSave(form: FormData, baseline: PlugFields): PlugConfig | null | undefined {
  const type = form.plug_type || ''
  const changed = (Object.keys(EMPTY_PLUG) as (keyof PlugFields)[]).some(key => (form[key] || '') !== (baseline[key] || ''))
  if (!changed && !form.plug_token) return undefined
  if (!type) return baseline.plug_type ? null : undefined
  const config: PlugConfig = {
    type: type as PlugConfig['type'],
    host: type === 'mqtt' ? null : form.plug_host || null,
    entity_id: type === 'mqtt' ? form.plug_topic || null : type === 'homeassistant' ? form.plug_entity || null : null,
  }
  if (form.plug_token) config.auth_token = form.plug_token
  return config
}

export default function PrinterModal({ isOpen, onClose, onSubmit, printer, onSyncAms, onCameraFound, defaultBedClear }: PrinterModalProps) {
  const bedClearHintId = useId()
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
        setCameraMessage('Camera address updated.')
      } else if (result.pickup_reason === 'different_host' && result.host) {
        setCameraMessage(`The printer lists a camera on another address (${result.host}). Enter the camera address by hand.`)
      } else if (result.pickup_reason === 'invalid') {
        setCameraMessage('The printer lists a camera address O.D.I.N. cannot use. Enter the camera address by hand.')
      } else {
        setCameraMessage(cameraMessages[result.reason])
      }
    } catch {
      if (request === cameraRequest.current) setCameraMessage('The camera search could not finish. Try again.')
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
      setCameraMessage(enabled ? 'Camera is on.' : 'The camera could not be turned on.')
    } catch (error) {
      if (request !== cameraRequest.current) return
      const status = (error as ApiError)?.status
      if (status === 403 || status === 404) {
        setCameraWritable(false)
        setCameraMessage('You do not have permission to change this camera.')
        onCameraFound?.()
      } else {
        setCameraMessage('The camera could not be turned on. Try again.')
      }
    } finally {
      if (request === cameraRequest.current) setCameraAction(null)
    }
  }

  const [plugBaseline, setPlugBaseline] = useState<PlugFields>(EMPTY_PLUG)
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
        plug_type: printer.plug_type || '',
        plug_host: printer.plug_host || '',
        plug_topic: printer.plug_topic || '',
        plug_entity: printer.plug_entity || '',
        plug_token: printer.plug_token || '',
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
    if (!isOpen || !printer?.id) return
    let cancelled = false
    getPlugConfig(printer.id).then(config => {
      if (cancelled || !config || typeof config !== 'object' || !('configured' in config)) return
      const fields = config.configured ? plugFieldsFromConfig(config) : EMPTY_PLUG
      setPlugBaseline(fields)
      setFormData(prev => ({ ...prev, ...fields, plug_token: '' }))
    }).catch(() => { /* plug settings stay empty; saving them still works */ })
    return () => { cancelled = true }
  }, [printer?.id, isOpen])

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
  const keepCc2Credential = cc2 && printer?.api_type === 'elegoo_cc2' && !formData.serial && !formData.access_code

  const connection = connectionKey(formData)
  const current = useRef({ connection, p3c })
  current.current = { connection, p3c }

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
      setTestMessage('Please fill in the IP address')
      return
    }
    if (cc2 && !formData.serial) {
      setTestStatus('error')
      setTestMessage('Enter the printer serial number to test the connection.')
      return
    }
    if (formData.api_type === 'bambu' && (!formData.serial || !formData.access_code)) {
      setTestStatus('error')
      setTestMessage('Please fill in Serial and Access Code')
      return
    }

    setTestStatus('testing')
    setTestMessage('Connecting to printer...')
    setConfirmSave(false)
    function discardStaleP3C(detected?: string) {
      if (connection === current.current.connection || !(savedP3C || p3c || current.current.p3c || detected === 'P3C')) return false
      setTestStatus(null)
      setTestMessage('')
      return true
    }

    try {
      const result = await printers.testConnection({
        api_type: formData.api_type || 'bambu',
        plug_type: formData.plug_type || null,
        plug_host: formData.plug_host || null,
        plug_topic: formData.plug_topic || null,
        plug_entity: formData.plug_entity || null,
        plug_token: formData.plug_token || null,
        api_host: formData.api_host,
        serial: formData.serial,
        ...(!cc2 && formData.api_type !== 'bambu' && formData.api_type !== 'anycubic_lan' && formData.api_key_field ? { api_key: formData.api_key_field } : {}),
        access_code: formData.access_code
      })

      const detected = formData.api_type === 'bambu' ? detectedBambuModel(formData.serial, result.model) : undefined
      if (discardStaleP3C(detected)) return
      const p3cTest = savedP3C || p3c || detected === 'P3C'
      if (result.success) {
        setTestStatus('success')
        const detail = (result as unknown as { detail?: string }).detail
        const model = (p3cTest && detected) || formData.model || result.model
        const rack = isRackPrinter({ ...formData, model })
        setTestMessage(rack ? `Connected! ${bambuSlotCounts(model)[0]} rack positions` : detail ? `Connected! ${detail}` : `Connected! State: ${result.state}, Bed: ${result.bed_temp}\u00B0C, ${result.ams_slots || 0} AMS slots${result.ams_ht_slots != null ? `, ${result.ams_ht_slots} AMS HT` : ''}`)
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
        setTestMessage(connectionFailureMessage(result.reason, formData.api_type || 'bambu', result.error || 'Connection failed'))
      }
    } catch (err) {
      if (discardStaleP3C()) return
      setVerifiedConnection(null)
      setTestStatus('error')
      setTestMessage('Failed to test connection')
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
    {needsCount && <option value="" disabled>Choose a slot count</option>}
    {legacy && <option value={printer.slot_count}>{printer.slot_count} {printer.slot_count === 1 ? 'slot' : 'slots'} (current)</option>}
    {counts.map(n => <option key={n} value={n}>{n === 1 ? '1 slot (no AMS)' : n === 5 ? '5 slots (AMS + HT slot)'
      : rack ? `${n} rack positions` : n === 9 ? '9 slots (2x AMS + HT slot)' : `${n} slots (${n / 4}x AMS)`}</option>)}
  </>

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (needsCount) {
      setSubmitError('Choose a slot count for this printer model.')
      return
    }
    setSubmitError(null)
    const cameraUrl = formData.camera_url || ''
    const cameraChanged = cameraUrl !== savedCamera
    const maskedCamera = cameraUrl.includes('***@')
      || /[?&](?:user|username|usr|login|password|pass|passwd|pwd|token|auth|key|secret|api_key|apikey|access_code|sig)=\*\*\*(?:[&#]|$)/i.test(cameraUrl.trim())
      || /^rtsps?:\/\/[^/?#]+:(?:7441|7447)\/\*\*\*(?:[?#]|$)/i.test(cameraUrl.trim())
    if (cameraChanged && maskedCamera) {
      setSubmitError('Enter a complete replacement camera URL or clear the field.')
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
      setSubmitError('Enter the printer address and serial number.')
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
    <Modal isOpen={isOpen} onClose={onClose} title={isEditing ? 'Edit Printer' : 'Add New Printer'} size="lg">
      <form onSubmit={handleSubmit} className="space-y-4">
        {submitError && <p role="alert" className="text-sm text-red-400">{submitError}</p>}
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Machine ID {!isEditing && '*'}</label>
          <input type="text" required={!isEditing} value={formData.name} onChange={(e) => setFormData(prev => ({ ...prev, name: e.target.value.replace(/\s+/g, '-') }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="e.g., p1s-01, x1c-floor2" />
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">Unique identifier used in logs and the API. Cannot contain spaces.</p>
        </div>
        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Display Name</label>
          <input type="text" value={formData.nickname} onChange={(e) => setFormData(prev => ({ ...prev, nickname: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="e.g., Big Bertha (optional)" />
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">Friendly label shown on cards and dashboards. Falls back to Machine ID if blank.</p>
        </div>
        {isEditing && showBambuFields && printer?.model && printer?.last_seen ? (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Model</label>
            <div className="flex items-center gap-2">
              <span className="min-w-0 flex-1 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-primary)]">{formData.model}</span>
              <span className="text-xs text-green-400 flex items-center gap-1 whitespace-nowrap"><Lock size={11} /> Auto-detected</span>
            </div>
            {!modelOverride ? (
              <button type="button" onClick={() => setModelOverride(true)} className="text-xs text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] mt-1">Override</button>
            ) : (
              <select value={formData.model} onChange={e => selectModel(e.target.value)} className="w-full bg-[var(--brand-card-bg)] border border-amber-600 rounded-md px-3 py-2 text-sm mt-2">
                <option value="">Select model</option>
                {bambuModels.map(({ model }) => <option key={model} value={model}>{model}</option>)}
              </select>
            )}
          </div>
        ) : showBambuFields ? (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Model</label>
            <select value={formData.model} onChange={e => selectModel(e.target.value)} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
              <option value="">Will auto-detect on first connect</option>
              {bambuModels.map(({ model }) => <option key={model} value={model}>{model}</option>)}
            </select>
          </div>
        ) : (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Model</label>
            <input type="text" value={formData.model} onChange={(e) => setFormData(prev => ({ ...prev, model: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="e.g., Prusa MK4, Ender 3" />
          </div>
        )}
        {isP3C(identity) && <p role="note" className="text-sm text-amber-400">Experimental · {P3C_MONITORING}</p>}
        {rack && !legacy ? <p>{counts[0]} rack positions</p> : isEditing && !needsCount && !rack && detectedCount ? (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Filament Slots</label>
            <div className="flex items-center gap-2">
              <span className="min-w-0 flex-1 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-primary)]">{slotCount} slots{legacy && slotCount === printer.slot_count ? ' (current)' : ''}</span>
              <span className="text-xs text-green-400 flex items-center gap-1 whitespace-nowrap"><Lock size={11} /> Auto-detected</span>
            </div>
            {!slotOverride ? (
              <button type="button" onClick={() => setSlotOverride(true)} className="text-xs text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] mt-1">Override</button>
            ) : (
              <select value={slotCount} onChange={(e) => setFormData(prev => ({ ...prev, slot_count: Number(e.target.value) }))} className="w-full bg-[var(--brand-card-bg)] border border-amber-600 rounded-md px-3 py-2 text-sm mt-2">
                {slotOptions}
              </select>
            )}
            {slotOverride && slotCount !== printer.slot_count && (
              <p className="text-xs text-amber-400 mt-1">Note: Changing slot count will reset filament colors</p>
            )}
          </div>
        ) : (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Filament Slots</label>
            <select value={needsCount ? '' : slotCount} onChange={(e) => setFormData(prev => ({ ...prev, slot_count: Number(e.target.value) }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
              {slotOptions}
            </select>
            {isEditing && slotCount !== printer?.slot_count && (
              <p className="text-xs text-amber-400 mt-1">Note: Changing slot count will reset filament colors</p>
            )}
          </div>
        )}

        {isEditing && (printer?.nozzle_diameter || printer?.nozzle_type) && (
          <div className="flex gap-3">
            {printer!.nozzle_diameter && (
              <div className="flex-1">
                <label className="block text-xs text-[var(--brand-text-muted)] mb-1">Nozzle Size</label>
                <div className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-secondary)]">{printer!.nozzle_diameter}mm</div>
              </div>
            )}
            {printer!.nozzle_type && (
              <div className="flex-1">
                <label className="block text-xs text-[var(--brand-text-muted)] mb-1">Nozzle Type</label>
                <div className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-secondary)]">{printer!.nozzle_type}</div>
              </div>
            )}
          </div>
        )}

        <div>
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Bed Size (optional)</label>
          <div className="flex gap-2 items-center">
            <input type="number" min="1" step="1" value={bed.bed_x_mm} onChange={(e) => setFormData(prev => ({ ...prev, bed_x_mm: e.target.value }))} className="min-w-0 flex-1 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="X mm" />
            <span className="text-[var(--brand-text-muted)] text-sm">x</span>
            <input type="number" min="1" step="1" value={bed.bed_y_mm} onChange={(e) => setFormData(prev => ({ ...prev, bed_y_mm: e.target.value }))} className="min-w-0 flex-1 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="Y mm" />
            <span className="text-[var(--brand-text-muted)] text-xs whitespace-nowrap">mm</span>
          </div>
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">Used to verify file compatibility before dispatch</p>
        </div>

        <div>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={formData.wait_for_plate_clear ?? false}
              aria-describedby={bedClearHintId + '-dispatch'}
              onChange={e => setFormData(prev => ({ ...prev, wait_for_plate_clear: e.target.checked }))} />
            Wait for plate cleared before the next job
          </label>
          <p id={bedClearHintId + '-dispatch'} className="text-xs text-[var(--brand-text-muted)] mt-1">
            After a print finishes, automatic dispatch waits until someone confirms the plate is cleared.
          </p>
        </div>
        <div>
          <label className="block text-sm">Bed-clear time (minutes)
            <input type="number" min="0" max="120" step="1" value={formData.bed_clear_minutes ?? ''}
              aria-describedby={bedClearHintId}
              placeholder={defaultBedClear == null ? 'Farm default' : String(defaultBedClear)}
              onChange={e => setFormData(prev => ({ ...prev, bed_clear_minutes: e.target.value }))}
              className="block min-h-[44px] w-full min-w-0 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] px-3 py-2" />
          </label>
          <p id={bedClearHintId} className="text-xs text-[var(--brand-text-muted)] mt-1">
            Leave empty to use the farm default{defaultBedClear == null ? '' : ` (${defaultBedClear} minutes)`}.
          </p>
        </div>
        <div className="border-t border-[var(--brand-card-border)] pt-4 mt-4">
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-2">Printer Connection (Optional)</label>
          <select value={formData.api_type} onChange={(e) => {
            const api_type = e.target.value
            setFormData(prev => ({
              ...prev, api_type,
              ...((cc2 || api_type === 'elegoo_cc2') && { serial: '', access_code: '', api_key_field: '' }),
              slot_count: !isEditing && api_type === 'bambu' && prev.slot_count && !bambuSlotCounts(prev.model).includes(prev.slot_count)
                ? 4 : prev.slot_count,
            }))
          }} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
            <option value="">Manual (no connection)</option>
            {PRINTER_TYPE_OPTIONS.map(option => (
              <option key={option.value} value={option.value} disabled={option.disabled}>{printerTypeLabel(option)}</option>
            ))}
          </select>
          {supportLevelOfType(formData.api_type) === 'experimental' && (
            <p role="note" className="text-xs text-amber-400 mt-2">{experimentalWarning(formData.api_type)}</p>
          )}
        </div>

        {showConnectionFields && (
          <>
            <div>
              <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Printer IP Address</label>
              <input type="text" value={formData.api_host} onChange={(e) => setFormData(prev => ({ ...prev, api_host: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="e.g., 192.168.1.100" />
              {formData.api_type === 'bambu' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">Find this on the printer: Network settings</p>}
              {formData.api_type === 'moonraker' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">IP of your Klipper printer running Moonraker</p>}
              {formData.api_type === 'moonraker' && !printer && <MoonrakerDiscovery onPick={address => setFormData(prev => ({ ...prev, api_host: address }))} />}
              {formData.api_type === 'prusalink' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">IP of your Prusa printer with PrusaLink enabled</p>}
              {formData.api_type === 'octoprint' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">Address of your OctoPrint server. Add the port if it is not 80, for example 192.168.1.40:5000</p>}
              {formData.api_type === 'ultimaker' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">IP of your Ultimaker S-series or Ultimaker 3 (shown in the printer's network settings). No password or key needed. Monitoring and camera only for now.</p>}
              {formData.api_type === 'anycubic_lan' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">Enable LAN mode on the printer. IP only; credentials refresh automatically. Monitoring and ACE slots only.</p>}
              {formData.api_type === 'elegoo' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">IP of your Elegoo printer — SDCP on port 3030, no auth needed</p>}
            </div>
            {cc2 && <>
              <div>
                <label htmlFor="cc2-serial" className="block text-sm mb-1">Serial number</label>
                <input id="cc2-serial" value={formData.serial} onChange={e => setFormData(prev => ({ ...prev, serial: e.target.value.trim() }))}
                  className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2" />
              </div>
              <div>
                <label htmlFor="cc2-access" className="block text-sm mb-1">Access code (optional)</label>
                <input id="cc2-access" type="password" autoComplete="off" value={formData.access_code} onChange={e => setFormData(prev => ({ ...prev, access_code: e.target.value }))}
                  className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2" />
                <p className="text-xs text-[var(--brand-text-muted)] mt-1">Find the code under Settings → LAN Only. Leave it blank if the printer has no code.</p>
                {printer?.api_type === 'elegoo_cc2' && <p className="text-xs mt-1">Leave both fields blank to keep the saved connection details.</p>}
              </div>
            </>}
            {formData.api_type === 'bambu' && (
            <div>
              <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Serial Number</label>
              <input type="text" value={formData.serial} onChange={e => changeSerial(e.target.value)} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 font-mono text-sm" placeholder="e.g., 00M09A380700000" />
              <p className="text-xs text-[var(--brand-text-muted)] mt-1">Find this on the printer: Settings &rarr; Device Info</p>
            </div>
            )}
            {formData.api_type === 'bambu' && (
            <div>
              <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Access Code</label>
              <input type="text" value={formData.access_code} onChange={(e) => setFormData(prev => ({ ...prev, access_code: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 font-mono text-sm" placeholder="e.g., 12345678" />
              <p className="text-xs text-[var(--brand-text-muted)] mt-1">Find this on the printer: Settings &rarr; Network &rarr; Access Code</p>
              <p className="text-xs text-[var(--brand-text-secondary)] mt-2" data-testid="bambu-lan-note">{BAMBU_LAN_NOTE}</p>
            </div>
            )}
            {(formData.api_type === 'moonraker' || formData.api_type === 'prusalink' || formData.api_type === 'octoprint') && (
            <div>
              <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">API Key {formData.api_type === 'prusalink' || formData.api_type === 'octoprint' ? '' : '(optional)'}</label>
              <input type="text" value={formData.api_key_field || ''} onChange={(e) => setFormData(prev => ({ ...prev, api_key_field: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 font-mono text-sm" placeholder={formData.api_type === 'prusalink' ? 'PrusaLink API key or username|password' : formData.api_type === 'octoprint' ? 'OctoPrint application key' : 'Moonraker API key (if required)'} />
              {formData.api_type === 'prusalink' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">Enter the API key from PrusaLink Settings, or username|password for Digest authentication. Leave blank to keep the saved credential.</p>}
              {formData.api_type === 'octoprint' && <p className="text-xs text-[var(--brand-text-muted)] mt-1">Create an application key in OctoPrint (Settings, Application Keys) and paste it here. Leave blank to keep the saved key.</p>}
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
                  <><span className="animate-spin">{'\u27F3'}</span> Testing...</>
                ) : testStatus === 'success' ? (
                  <><CheckCircle size={14} /> Connected</>
                ) : testStatus === 'error' ? (
                  <><XCircle size={14} /> Failed</>
                ) : (
                  'Test Connection'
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
        <div className="border-t border-[var(--brand-card-border)] pt-4 mt-4">
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-2">Smart Plug (Optional)</label>
          <select value={formData.plug_type || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_type: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm mb-3">
            <option value="">No smart plug</option>
            <option value="tasmota">Tasmota (HTTP)</option>
            <option value="mqtt">MQTT Plug</option>
            <option value="homeassistant">Home Assistant</option>
          </select>
          {formData.plug_type === 'tasmota' && (
            <div className="space-y-2">
              <input type="text" value={formData.plug_host || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_host: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="Tasmota IP (e.g., 192.168.1.50)" />
              <p className="text-xs text-[var(--brand-text-muted)]">Auto power-on before print, auto power-off after cooldown</p>
            </div>
          )}
          {formData.plug_type === 'mqtt' && (
            <div className="space-y-2">
              <input type="text" value={formData.plug_topic || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_topic: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="MQTT topic (e.g., cmnd/plug1/POWER)" />
              <p className="text-xs text-[var(--brand-text-muted)]">Publishes ON/OFF to the configured MQTT broker</p>
            </div>
          )}
          {formData.plug_type === 'homeassistant' && (
            <div className="space-y-2">
              <input type="text" value={formData.plug_host || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_host: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="HA URL (e.g., http://homeassistant.local:8123)" />
              <input type="text" value={formData.plug_entity || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_entity: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="Entity ID (e.g., switch.printer_plug)" />
              <input type="password" value={formData.plug_token || ''} onChange={(e) => setFormData(prev => ({ ...prev, plug_token: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="Long-lived access token" />
              <p className="text-xs text-[var(--brand-text-muted)]">Uses HA REST API to control the switch entity</p>
            </div>
          )}
        </div>
        )}

        {/* Camera URL */}
        <div className="border-t border-[var(--brand-card-border)] pt-4 mt-4">
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Camera URL (optional)</label>
          <input type="text" value={formData.camera_url} onChange={(e) => setFormData(prev => ({ ...prev, camera_url: e.target.value }))} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" placeholder="e.g. rtsp://192.168.1.50/live" />
          {cameraEnabled === true && savedCamera && formData.camera_url === '' && (
            <p className="mt-1 text-sm">Saving with this field empty turns the camera off for this printer.</p>
          )}
          {canTurnCameraOn && (
            <div className="mt-1 text-sm">
              <p>Camera is off for this printer.</p>
              <button type="button" className="min-h-11 underline" disabled={!!cameraAction} onClick={turnCameraOn}>
                Turn camera on
              </button>
            </div>
          )}
          {printer?.api_type === 'moonraker' && formData.api_type === 'moonraker' && canDo('printers.edit') && (
            <div className="mt-1">
              <button type="button" className="min-h-11 underline" onClick={findCamera} disabled={!!cameraAction}>
                {cameraAction === 'find' ? 'Finding camera…' : 'Find camera again'}
              </button>
            </div>
          )}
          {cameraMessage && <p role="status" className="text-xs text-[var(--brand-text-secondary)]">{cameraMessage}</p>}
          {cameraHint === 'chamber' ? (
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">Leave blank to auto-detect the built-in camera on P1P, P1S, A1 and A1 Mini. These cameras run at about 1 frame every 2 seconds. ODIN uses one of the printer's two camera connections. For a separate camera, enter its rtsp:// or rtsps:// address.</p>
          ) : cameraHint === 'automatic' ? (
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">Leave blank to use the printer’s built-in camera. For a separate camera, enter its rtsp:// or rtsps:// address.</p>
          ) : cameraHint === 'manual' || legacyBambuCamera ? (
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">To use a camera, enter its rtsp:// or rtsps:// address.</p>
          ) : formData.api_type === 'bambu' ? (
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">To use a camera, enter its rtsp:// or rtsps:// address. ODIN can’t determine a built-in camera address from this model name.</p>
          ) : (
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">Enter an rtsp:// or rtsps:// address, or use http:// or https:// for an MJPEG stream. Leave the username and password out of HTTP addresses.</p>
          )}
        </div>

        {/* Tags */}
        <div className="border-t border-[var(--brand-card-border)] pt-4 mt-4">
          <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Tags (optional)</label>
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
            placeholder="Type a tag and press Enter"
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
          <p className="text-xs text-[var(--brand-text-muted)] mt-1">e.g., "Room A", "PLA-only", "Production"</p>
        </div>

        {/* Timelapse */}
        <div className="border-t border-[var(--brand-card-border)] pt-4 mt-4">
          <label className="flex items-center gap-2 cursor-pointer">
            <input type="checkbox" checked={formData.timelapse_enabled || false} onChange={(e) => setFormData(prev => ({ ...prev, timelapse_enabled: e.target.checked }))} className="w-4 h-4 rounded border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] text-[var(--brand-primary)] focus:ring-[var(--brand-primary)]" />
            <span className="text-sm text-[var(--brand-text-primary)]">Enable timelapse recording</span>
          </label>
          <p className="text-xs text-[var(--brand-text-muted)] mt-1 ml-6">Capture frames every 30s during prints and stitch into MP4 videos.</p>
        </div>

        {/* Shared across orgs (admin only) */}
        {canDo('settings.edit') && (
          <div className="border-t border-[var(--brand-card-border)] pt-4 mt-4">
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={formData.shared || false} onChange={(e) => setFormData(prev => ({ ...prev, shared: e.target.checked }))} className="w-4 h-4 rounded border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] text-[var(--brand-primary)] focus:ring-[var(--brand-primary)]" />
              <span className="text-sm text-[var(--brand-text-primary)]">Shared across organizations</span>
            </label>
            <p className="text-xs text-[var(--brand-text-muted)] mt-1 ml-6">Visible to all organizations regardless of assignment.</p>
          </div>
        )}

        {confirmSave && connectionUnverified && (
          <p role="alert" data-testid="save-anyway-prompt" className="text-sm text-amber-400">
            {testStatus === 'error'
              ? 'The last connection test failed, so ODIN may not be able to talk to this printer. Save anyway?'
              : 'The connection has not been tested with these details. Save anyway?'}
          </p>
        )}
        <div data-modal-footer className="flex justify-end gap-3 pt-4">
          <button type="button" onClick={onClose} className="px-4 py-2 bg-[var(--brand-card-bg)] hover:bg-[var(--brand-card-border)] rounded-md transition-colors text-sm">Cancel</button>
          {confirmSave && connectionUnverified && (
            <button type="button" onClick={() => setConfirmSave(false)} className="px-4 py-2 bg-[var(--brand-card-bg)] hover:bg-[var(--brand-card-border)] rounded-md transition-colors text-sm">Go back</button>
          )}
          <button type="submit" className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md transition-colors text-sm">{confirmSave && connectionUnverified ? 'Save anyway' : isEditing ? 'Save Changes' : 'Add Printer'}</button>
        </div>
      </form>
    </Modal>
  )
}
