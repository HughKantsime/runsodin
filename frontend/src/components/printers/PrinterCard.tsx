import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import AmsDrying from './AmsDrying'
import ReadTags from './ReadTags'
import FaultActions from './FaultActions'
import ActiveHms from './ActiveHms'
import PlateCleared from './PlateCleared'
import { materialLabel, unassignedTray } from '../../utils/shared'
import PrinterNumber from '../ui/PrinterNumber'
import { useFoundry } from '../../hooks/themePreferences'
import { controlActivity } from '../../utils/printControl'
import { stageLabel } from '../../utils/printStage'
import { displayState, needsYou, stateNeedsAttention } from '../../utils/fleetCounts'
import { hmsFaults } from '../../utils/hms'
import SlotTile from '../foundry/SlotTile'
import { PrinterStatusBadge } from '../ui/StatusBadge'
import SlotLabel from './SlotLabel'
import { waitingTime } from '../jobs/waitingLine'
import MaintenanceBanner from './MaintenanceBanner'
import { SupportLevelBadge, ExperimentalOptIn } from './SupportLevel'
import { useState, useEffect, useRef, type DragEvent } from 'react'
import { Trash2, Power, PowerOff, Palette, Settings, GripVertical, AlertTriangle, Lightbulb, Activity, CircleDot, Video, QrCode, Thermometer, Plug, ExternalLink } from 'lucide-react'
import clsx from 'clsx'
import toast from 'react-hot-toast'
import AmsEnvironmentChart from './AmsEnvironmentChart'
import PrinterTelemetryChart from './PrinterTelemetryChart'
import InstalledNozzles from './InstalledNozzles'
import NozzleStatusCard from './NozzleStatusCard'
import HmsHistoryPanel from './HmsHistoryPanel'
import FilamentSlotEditor from './FilamentSlotEditor'
import FeedingNotice, { FeedingLabel } from './FeedingNotice'
import LivePrintValues, { useSpeedModes } from './LivePrintValues'
import { PrintControls } from './PrintControls'
import { printers, apiTokens } from '../../api'
import { canDo, getCurrentUser } from '../../permissions'
import { canControlPlug } from '../../utils/plugControl'
import PauseCause from './PauseCause'
import PlanningSkipNotice from './PlanningSkipNotice'
import RecoveryNote from './RecoveryNote'
import { displayName } from '../../utils/displayName'
import { isOnline, offlineLabel, isActivePrintState, isPausedState, filamentSlotGroup, isRackPrinter, isDualNozzle, dualNozzleModelName } from '../../utils/shared'
import { Button, SpoolRing } from '../ui'
import { usePlatePicture } from '../../hooks/usePlatePicture'

// TODO: type this properly — runtime printer shape has extra MQTT/telemetry fields
interface PrinterLike {
  id: number
  name: string
  nickname: string | null
  model: string | null
  is_active: boolean
  api_type: string | null
  api_host: string | null
  has_api_key: boolean
  camera_source?: string | null
  camera_url: string | null
  camera_enabled?: boolean
  bed_temp: number | null
  bed_target_temp: number | null
  nozzle_temp: number | null
  nozzle_target_temp: number | null
  gcode_state: string | null
  print_stage: string | null
  lights_on: boolean | null
  filament_slots: any[]
  tags: string[]
  machine_type: string | null
  planning_skipped_hours?: number | null
  plug_type?: string
  external_spools?: Record<string, any>
  h2d_nozzles?: Record<string, any>
  [key: string]: any
}

type PanelType = 'ams' | 'telemetry' | 'nozzle' | 'hms' | null

// Classic and Fjord themes use this attribute, including the original firmware spelling.
function classicFooterState(printer: PrinterLike, online: boolean) {
  if (!online) return 'offline'
  const activity = controlActivity(printer)
  if (activity === 'paused' || stateNeedsAttention(printer) || hmsFaults(printer.hms_errors).length) return 'needs you'
  if (activity === 'printing') return 'printing'
  if (printer.gcode_state?.toUpperCase() === 'FAILED' && printer.state_needs_attention === false) return 'ready'
  return printer.gcode_state || 'unknown'
}

interface PrinterCardProps {
  printer: PrinterLike
  allFilaments: any[] | null
  spools: any[] | null
  onDelete: (id: number) => void
  onToggleActive: (id: number, active: boolean) => void
  onUpdateSlot: (printerId: number, slotNumber: number, data: any) => void
  onEdit: (printer: PrinterLike) => void
  onSyncAms: (printerId: number) => Promise<void>
  isDragging?: boolean
  onDragStart?: (e: DragEvent) => void
  onDragOver?: (e: DragEvent) => void
  onDragEnd?: (e: DragEvent) => void
  hasCamera?: boolean
  onCameraClick?: (printer: PrinterLike) => void
  onScanSpool?: () => void
  onPlugToggle?: (printerId: number, off?: boolean) => void
  plugStates?: Record<number, boolean | undefined>
  plugPending?: boolean
  plugOutcome?: string
  showPlatePicture?: boolean
}

function LedgerFilamentSlot({ slot, feeding }: { slot: any; feeding: boolean }) {
  const { t } = useTranslation()
  const foundry = useFoundry()
  if (foundry) return <SlotTile slot={slot} />
  const label = slot.display_name || t('slot.name', { number: slot.slot_number })
  const mapped = slot.mapping_status === 'mapped'
  const available = slot.mapping_status !== 'unavailable'
  const remaining = typeof slot.remaining === 'number' && Number.isFinite(slot.remaining) ? Math.max(0, Math.min(100, slot.remaining)) : null
  const color = typeof slot.color_hex === 'string' && /^[0-9a-f]{6}$/i.test(slot.color_hex) ? `#${slot.color_hex}` : '#888'
  return (
    <div data-testid="filament-slot" aria-label={label} className="bg-[var(--brand-input-bg)] rounded-md p-2 min-w-0 overflow-hidden text-center flex flex-col items-center gap-1">
      <SlotLabel text={label} />
      {feeding && <FeedingLabel />}
      {slot.reported_by_printer === false && <span className="text-xs [overflow-wrap:anywhere]">{t('slot.missing')}</span>}
      {slot.nozzle && <SlotLabel text={slot.nozzle === 'right' ? t('floor.right_nozzle') : slot.nozzle === 'left' ? t('floor.left_nozzle') : ''} />}
      {mapped ? <>
        {remaining !== null ? <SpoolRing color={color} level={remaining} size={20} /> : <span aria-label={t('card.spool_color')} className="inline-block w-3 h-3 rounded-full shrink-0" style={{ backgroundColor: color }} />}
        <SlotLabel text={slot.catalogue_name || (slot.material_type ? materialLabel(slot.material_type) : t('slot.material'))} />
        {slot.color && <SlotLabel text={slot.color} />}
        {slot.preset && <SlotLabel text={t('card.preset', { name: slot.preset.replace(/^preset:\s*/i, '') })} singleLine />}
        <SlotLabel text={`${t('card.mapped')}${slot.external_spool_id != null ? ` #${slot.external_spool_id}` : ''}`} />
        <SlotLabel numeric text={remaining !== null ? t('card.remaining', { percent: Math.round(remaining) }) : t('card.unknown')} />
      </> : <SlotLabel text={available ? t('slot.unmapped') : t('card.unavailable')} />}
    </div>
  )
}

/**
 * Copy the OBS overlay URL. The overlay page is public; its camera stream is
 * not, so for a printer with a camera the URL carries a new read:cameras API
 * token (revocable in Account > API Tokens).
 */
async function copyOverlayUrl(printer: { id: number; name: string; nickname?: string | null }, withCamera: boolean, t: Translate) {
  const base = `${window.location.origin}/overlay/${printer.id}`
  if (!withCamera) {
    await navigator.clipboard.writeText(base)
    toast.success(t('card.copied'))
    return
  }
  try {
    // A raw token cannot be read back, so each copy mints one; the name says which
    // printer and day it was made for, and it expires after a year.
    const day = new Date().toISOString().slice(0, 10)
    const created = await apiTokens.create({ name: `OBS overlay: ${printer.nickname || printer.name} (#${printer.id}) ${day}`, scopes: ['read:cameras'], expires_days: 365 })
    await navigator.clipboard.writeText(`${base}?token=${encodeURIComponent(created.token)}`)
    toast.success(t('card.camera_url'))
  } catch {
    await navigator.clipboard.writeText(base)
    toast.error(t('card.no_camera_url'))
  }
}

export default function PrinterCard({ printer, allFilaments, spools, onDelete, onToggleActive, onUpdateSlot, onEdit, onSyncAms, isDragging, onDragStart, onDragOver, onDragEnd, hasCamera, onCameraClick, onScanSpool, onPlugToggle, plugStates, plugPending, plugOutcome, showPlatePicture }: PrinterCardProps) {
  const { t, formatLocale } = useTranslation()
  const foundry = useFoundry()
  const rack = isRackPrinter(printer)
  const outsideHours = printer.availability?.available === false
  const availableFrom = outsideHours && printer.availability.until && waitingTime(printer.availability.until, formatLocale)
  const inlineControls = !foundry && (needsYou(printer)
    ? <FaultActions printer={printer} />
    : controlActivity(printer) && <PrintControls printer={printer} inline />)
  const externallyManagedFilament = printer.filament_source === 'filament-ledger'

  const speedModes = useSpeedModes()
  const [syncing, setSyncing] = useState(false)
  const [activePanel, setActivePanel] = useState<PanelType>(null)
  const [commandPending, setCommandPending] = useState(false)
  const [commandOutcome, setCommandOutcome] = useState<{ identity: string; printerId: number; text: string } | null>(null)
  const [speedDraft, setSpeedDraft] = useState<{ identity: string; printerId: number; level: number } | null>(null)
  const commandBusy = useRef(false)
  const mounted = useRef(false)
  const currentPrinter = useRef(printer)
  currentPrinter.current = printer
  // Opt-in plate picture: nothing is requested unless the user turned it on and a print is active.
  const platePictureUrl = usePlatePicture(printer.id, !!showPlatePicture && isOnline(printer) && isActivePrintState(printer), `${printer.gcode_file ?? ''}|${printer.current_print_display_name ?? ''}`)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const mayControl = (target: PrinterLike, speed = false) => {
    const principal = getCurrentUser()
    if (!principal || !['operator', 'admin'].includes(principal.role) || !canDo('printers.edit')) return false
    if (target.org_id === undefined) return false
    const tenantAccess = (principal.role === 'admin' && !principal.group_id) || target.org_id === null || target.org_id === principal.group_id
    return tenantAccess && !target.unidentified_rack && target.api_type === 'bambu' && !!target.api_host && target.has_api_key && isOnline(target)
      && (!speed || controlActivity(target) !== null)
  }

  const sendCardCommand = async (action: 'lights' | 'speed', level?: number) => {
    const target = currentPrinter.current
    if (commandBusy.current || !mayControl(target, action === 'speed') || (action === 'lights' && target.lights_on == null)) return
    const identity = JSON.stringify(getCurrentUser())
    const printerId = target.id
    const stillCurrent = () => mounted.current && currentPrinter.current.id === printerId && JSON.stringify(getCurrentUser()) === identity
    commandBusy.current = true
    setCommandPending(true)
    setCommandOutcome(null)
    try {
      const receipt = action === 'lights' ? await printers.toggleLights(printerId) : await printers.setSpeed(printerId, level!)
      const accepted = action === 'lights' ? receipt?.lights_on === !target.lights_on : receipt?.success === true
      if (stillCurrent()) setCommandOutcome({ identity, printerId, text: accepted ? t('control.accepted') : t('control.unknown') })
    } catch {
      if (stillCurrent()) setCommandOutcome({ identity, printerId, text: t('control.unknown') })
    } finally {
      commandBusy.current = false
      if (mounted.current) setCommandPending(false)
    }
  }

  const handleSyncAms = async () => {
    setSyncing(true)
    try {
      await onSyncAms(printer.id)
    } finally {
      setSyncing(false)
    }
  }

  const hasBambuConnection = !!printer.api_host && ((printer.api_type === 'bambu' && printer.has_api_key) || printer.api_type === 'anycubic_lan')
  const reportedLevel = Number.isInteger(printer.speed_level) && printer.speed_level >= 1 && printer.speed_level <= 4 ? printer.speed_level : null
  const currentDraft = speedDraft?.identity === JSON.stringify(getCurrentUser()) && speedDraft.printerId === printer.id ? speedDraft : null
  const selectedSpeed = currentDraft?.level ?? reportedLevel ?? 2

  const slotsNeedingAttention = externallyManagedFilament ? 0 : printer.filament_slots?.filter((s: any) =>
    (s.assigned_spool_id && !s.spool_confirmed) || (!s.externally_fed && !s.assigned_spool_id && s.color_hex) || unassignedTray(s)
  ).length || 0

  const feedingSlot = !rack && printer.feeding_state === 'ams_slot' ? printer.feeding_slot : null
  const renderSlot = (slot: any) => externallyManagedFilament ? <LedgerFilamentSlot key={slot.slot_number} slot={slot} feeding={feedingSlot === slot.slot_number} /> : (
    <FilamentSlotEditor
      printerId={printer.id}
      apiType={printer.api_type}
      rack={rack}
      feeding={feedingSlot === slot.slot_number}
      spools={spools}
      key={slot.id}
      slot={slot}
      allFilaments={allFilaments}
      onSave={(data) => onUpdateSlot(printer.id, slot.slot_number, data)}
    />
  )

  return (
    <div
      data-testid="printer-card"
      data-printer-id={printer.id}
      data-printer-name={printer.name}
      className={clsx(
        "bg-[var(--brand-card-bg)] text-[var(--brand-text-primary)] min-w-0 rounded-md border-0 overflow-hidden h-fit transition-all ",
        isDragging && "border border-[var(--brand-primary)] opacity-50 scale-95"
      )}
      style={{ boxShadow: 'var(--brand-card-shadow)' }}
      draggable={!!onDragStart}
      onDragStart={onDragStart}
      onDragOver={onDragOver}
      onDragEnd={onDragEnd}
    >
      <div className="p-3 md:p-4 border-b border-[var(--brand-border)] flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-2 md:gap-3 min-w-0">
          <div className="cursor-grab active:cursor-grabbing text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)] shrink-0">
            <GripVertical size={16} />
          </div>
          <div className="min-w-0">
            <MaintenanceBanner printerId={printer.id} maintenance={printer.maintenance ?? null} />
            {outsideHours && <p className="text-xs text-[var(--brand-text-secondary)]">
              {availableFrom ? t('availability.from', { time: availableFrom }) : t('availability.outside')}
            </p>}
            <h3 className="font-display font-semibold text-base md:text-lg truncate">{printer.nickname || printer.name}</h3>
            <div className="flex items-center gap-1.5 flex-wrap">
              <span className="text-xs md:text-sm text-[var(--brand-text-muted)] [overflow-wrap:anywhere]">{printer.model || t('card.model')}</span>
              {isDualNozzle(printer.machine_type) && (
                <span className="px-1.5 py-0.5 bg-purple-600/20 text-purple-400 text-[10px] rounded-full border border-purple-600/30 font-medium">{dualNozzleModelName(printer.machine_type)}</span>
              )}
              <SupportLevelBadge printer={printer} />
              {printer.tags?.map(tag => (
                <span key={tag} className="px-1.5 py-0.5 bg-[var(--brand-primary)]/20 text-[var(--brand-primary)] text-[10px] rounded-full border border-[var(--brand-primary)]/30">{tag}</span>
              ))}
            </div>
          </div>
        </div>
        <div className="flex items-center gap-1 flex-wrap max-w-full max-sm:ml-auto">
          {canDo('printers.edit') && <Button variant="ghost" size="icon" icon={Settings} onClick={() => onEdit(printer)} aria-label={t('card.edit')} />}
          {canDo('printers.edit') && <Button variant="ghost" size="icon" icon={printer.is_active ? Power : PowerOff} onClick={() => onToggleActive(printer.id, !printer.is_active)} className={clsx(printer.is_active ? 'text-[var(--brand-primary)] hover:bg-[var(--brand-primary)]/10' : 'text-[var(--brand-text-muted)] hover:bg-[var(--brand-input-bg)]')} aria-label={printer.is_active ? t('card.deactivate') : t('card.activate')} />}
          {hasCamera && <Button variant="ghost" size="icon" icon={Video} onClick={() => onCameraClick?.(printer)} aria-label={t('card.camera')} />}
          <Button variant="ghost" size="icon" icon={ExternalLink} onClick={() => copyOverlayUrl(printer, !!hasCamera || (printer.camera_source !== null && !!printer.camera_url && printer.camera_enabled !== false), t)} aria-label={t('card.overlay')} title={t('card.overlay')} />
          {printer.plug_type && onPlugToggle && canControlPlug(printer) && (
            <Button
              variant="ghost"
              size="icon"
              icon={Plug}
              onClick={() => { if (canControlPlug(currentPrinter.current) && !plugPending) onPlugToggle(currentPrinter.current.id) }}
              disabled={plugPending}
              className={plugStates?.[printer.id] ? 'text-green-400 hover:bg-green-900/30' : 'text-[var(--brand-text-muted)] hover:bg-[var(--brand-input-bg)]'}
              aria-label={plugStates?.[printer.id] ? t('card.off') : t('card.on')}
            />
          )}
          {!externallyManagedFilament && onScanSpool && <Button variant="ghost" size="icon" icon={QrCode} onClick={onScanSpool} aria-label={t('card.scan')} />}
          {canDo('printers.delete') && <Button variant="ghost" size="icon" icon={Trash2} onClick={() => onDelete(printer.id)} className="text-[var(--brand-text-muted)] hover:text-red-400 hover:bg-red-900/50" aria-label={t('card.delete')} />}
        </div>
      </div>
      {!foundry && <ActiveHms printer={printer} noticesOnly />}
      {!foundry && <PlateCleared printer={printer} />}
      {printer.plug_type && plugStates?.[printer.id] === undefined && <p className="px-3 text-xs text-[var(--brand-text-muted)]">{t('slot.state')}</p>}
      {printer.plug_type && plugStates?.[printer.id] === undefined && onPlugToggle && canControlPlug(printer) && (
        <Button variant="secondary" size="sm" className="mx-3 mt-1" disabled={plugPending}
          onClick={() => onPlugToggle(printer.id, true)}>{t('card.turn_off')}</Button>
      )}
      {plugOutcome && <p role="status" className="px-3 py-1 text-xs text-[var(--brand-text-secondary)]">{plugOutcome}</p>}
      {!foundry && <RecoveryNote printer={printer} />}
      <PauseCause printer={printer} />
      <ExperimentalOptIn printer={printer} />
      <div className="filament-slot-container p-3 md:p-4">
        <div className="flex items-center gap-2 mb-3 flex-wrap">
          <Palette size={14} className="text-[var(--brand-text-muted)]" />
          <span className="text-xs md:text-sm text-[var(--brand-text-secondary)]">{externallyManagedFilament ? t('card.ledger') : t('card.filaments')}</span>
          {slotsNeedingAttention > 0 && (
            <span className="flex items-center gap-1 text-xs text-yellow-400" title={t('card.assign')}>
              <AlertTriangle size={12} />
              {slotsNeedingAttention}
            </span>
          )}
          {!rack && !externallyManagedFilament && canDo('printers.slots') && hasBambuConnection ? (
            <button
              onClick={handleSyncAms}
              disabled={syncing}
              className="ml-auto text-xs px-2 py-1 bg-[var(--brand-input-bg)] hover:brightness-110 rounded-md transition-colors disabled:opacity-50"
              title={t('card.sync_title')}
            >
              {syncing ? t('card.syncing') : t('card.sync')}
            </button>
          ) : (
            <span className="text-xs text-[var(--brand-text-muted)] ml-auto">{externallyManagedFilament ? t('card.manage') : t('card.click')}</span>
          )}
          {!externallyManagedFilament && hasBambuConnection && <ReadTags key={printer.id} printer={printer} />}
        </div>
        {externallyManagedFilament && printer.filament_source_status === 'unavailable' && <p role="status" className="text-xs text-yellow-400 mb-3">{t('card.ledger_error')}</p>}
        {externallyManagedFilament && printer.filament_source_status === 'partial' && <p role="status" className="text-xs text-yellow-400 mb-3">{t('card.partial')}</p>}
        {!foundry && <AmsDrying t={t} units={printer.ams_drying} />}
        {rack ? <InstalledNozzles rack humidity={printer.ams_humidity} feedingSlot={isActivePrintState(printer) ? printer.feeding_slot : null}
          nozzles={printer.installed_nozzles} slots={printer.filament_slots} renderSlot={renderSlot} /> : (() => {
          const slots = printer.filament_slots || []
          // Keep ACE box grouping aligned with the common filament-slot numbering.
          const groups = slots.map((slot: any) => filamentSlotGroup(printer.api_type, slot.slot_number))
          const labelled = !rack && !groups.includes(null) && new Set(groups.map((g: any) => g.key)).size > 1
          let previous: string | null = null
          return (
            <div data-testid="filament-slot-grid" className="filament-slot-grid grid gap-2 min-w-0">
              {slots.map((slot: any, index: number) => {
                const group = groups[index]
                const el = renderSlot(slot)
                const header = labelled && group && group.key !== previous
                previous = group ? group.key : null
                return header ? [
                  <div key={`label-${group.key}`} data-testid="ams-unit-label" className="col-span-full text-[10px] text-[var(--brand-text-muted)] font-medium mt-1">{group.label}</div>,
                  el,
                ] : el
              })}
            </div>
          )
        })()}
        {(!foundry || rack) && <FeedingNotice printer={printer} />}
        {/* H2D External Spools (Ext-L / Ext-R) */}
        {!externallyManagedFilament && isDualNozzle(printer.machine_type) && printer.external_spools && (
          <div className="mt-2 pt-2 border-t border-[var(--brand-border)]">
            <span className="text-[10px] text-[var(--brand-text-muted)] font-medium">{t('card.external')}</span>
            <div className="grid grid-cols-2 gap-2 mt-1">
              {(['left', 'right'] as const).map(side => {
                const ext = printer.external_spools?.[side]
                return (
                  <div key={side} className="flex flex-wrap min-w-0 overflow-hidden items-center gap-1.5 bg-[var(--brand-input-bg)] rounded-md px-2 py-1">
                    <span className="text-[10px] text-[var(--brand-text-muted)] uppercase">{side === 'left' ? t('card.ext_left') : t('card.ext_right')}</span>
                    {ext ? (
                      <>
                        <SpoolRing color={ext.color || '#666'} level={ext.remain_percent != null ? ext.remain_percent : 100} size={16} />
                        {ext.material && <SlotLabel text={materialLabel(ext.material)} />}
                        {ext.remain_percent != null && (
                          <span className="printer-number text-[10px] text-[var(--brand-text-muted)] ml-auto">{ext.remain_percent}%</span>
                        )}
                      </>
                    ) : (
                      <SpoolRing empty size={16} />
                    )}
                  </div>
                )
              })}
            </div>
          </div>
        )}
      </div>
      <div className="px-3 md:px-4 py-2 md:py-3 bg-[var(--brand-surface)] border-t border-[var(--brand-border)]">
        {(() => {
          const online = isOnline(printer)
          const stateError = online && displayState(printer) === 'needs_attention'
          const bedTemp = printer.bed_temp != null ? Math.round(printer.bed_temp) : null
          const nozTemp = printer.nozzle_temp != null ? Math.round(printer.nozzle_temp) : null
          const bedTarget = printer.bed_target_temp != null ? Math.round(printer.bed_target_temp) : null
          const nozTarget = printer.nozzle_target_temp != null ? Math.round(printer.nozzle_target_temp) : null
          const isHeating = (bedTarget && bedTarget > 0) || (nozTarget && nozTarget > 0)
          const stage = !isPausedState(printer) && printer.print_stage && printer.print_stage !== 'Idle' ? printer.print_stage : null
          return (
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-2">
                <PrinterStatusBadge localized printer={printer} testId="printer-status" classic={
                  <div data-printer-state={classicFooterState(printer, online)} className="flex items-center gap-1.5">
                    <div className={`w-1.5 h-1.5 rounded-full ${stateError ? "bg-[var(--status-failed)]" : online ? "bg-[var(--status-completed)]" : "bg-[var(--brand-text-muted)]"}`}></div>
                    <span
                      data-testid="printer-status"
                      className={stateError ? "text-[var(--status-failed)]" : online ? "text-[var(--status-completed)]" : "text-[var(--brand-text-muted)]"}
                    >
                      {stateError ? t('common.error') : online ? t('printers.online') : offlineLabel(printer.connection_issue, t)}
                    </span>
                  </div>
                } />
                {printer.lights_on != null && mayControl(printer) && (
                  <button
                    onClick={(e) => { e.stopPropagation(); void sendCardCommand('lights') }}
                    disabled={commandPending}
                    className={`p-0.5 rounded-md transition-colors ${printer.lights_on ? 'text-yellow-400 hover:text-yellow-300' : 'text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)]'}`}
                    aria-label={printer.lights_on ? t('card.light_off') : t('card.light_on')}
                  >
                    <Lightbulb size={14} />
                  </button>
                )}
              </div>
              <div className="printer-number flex flex-wrap min-w-0 items-center gap-3 font-mono text-xs text-[var(--brand-text-secondary)]">
                {nozTemp != null && !isDualNozzle(printer.machine_type) && (
                  <PrinterNumber as="span"
                    data-testid="printer-nozzle-temp"
                    className={isHeating ? "text-orange-400" : ""}
                    title={t('card.nozzle', { temp: nozTarget && nozTarget > 0 ? `${nozTemp}°/${nozTarget}` : nozTemp })}
                  >
                    {t('printers.nozzle_temp')} {nozTemp}°{nozTarget && nozTarget > 0 ? `/${nozTarget}°` : ''}
                  </PrinterNumber>
                )}
                {isDualNozzle(printer.machine_type) && nozTemp != null && (
                  <>
                    <PrinterNumber as="span" className={isHeating ? "text-orange-400" : ""} title={t('card.left')}>
                      {t('card.l')} {nozTemp}°{nozTarget && nozTarget > 0 ? `/${nozTarget}°` : ''}
                    </PrinterNumber>
                    {(() => {
                      const n1 = printer.h2d_nozzles?.nozzle_1
                      const n1t = n1?.temp != null ? Math.round(n1.temp) : null
                      const n1tt = n1?.target != null ? Math.round(n1.target) : null
                      return (
                        <span className={(n1tt && n1tt > 0) ? "text-orange-400" : "text-[var(--brand-text-secondary)]"} title={t('card.right')}>
                          {t('card.r')} {n1t != null ? `${n1t}°${n1tt && n1tt > 0 ? `/${n1tt}°` : ''}` : '—'}
                        </span>
                      )
                    })()}
                  </>
                )}
                {bedTemp != null && (
                  <PrinterNumber as="span"
                    data-testid="printer-bed-temp"
                    className={bedTarget && bedTarget > 0 ? "text-orange-400" : ""}
                    title={t('card.bed', { temp: bedTarget && bedTarget > 0 ? `${bedTemp}°/${bedTarget}` : bedTemp })}
                  >
                    {t('printers.bed_temp')} {bedTemp}°{bedTarget && bedTarget > 0 ? `/${bedTarget}°` : ''}
                  </PrinterNumber>
                )}
                {stage && (
                  <span className="text-[var(--brand-primary)]">{stageLabel(stage, t)}</span>
                )}
              </div>
            </div>
          )
        })()}
        {!foundry && <PlanningSkipNotice printer={printer} />}
      </div>
      {!foundry && isActivePrintState(printer) ? (
        <div className={clsx("px-3 md:px-4 py-2 border-t border-[var(--brand-border)]", platePictureUrl && "relative pr-[76px] md:pr-[84px] min-h-[72px]")}>
          {platePictureUrl && <img data-testid="plate-picture" src={platePictureUrl} alt={t('card.preview')} width={56} height={56} className="absolute top-2 right-3 md:right-4 w-14 h-14 object-contain rounded bg-[var(--brand-content-bg)]" />}
          <p className="text-sm font-medium truncate mb-1">{displayName({ display_name: printer.current_print_display_name, filename: printer.gcode_file }, t('common.unnamed_print'))}</p>
          <LivePrintValues printer={printer} />
          {inlineControls}
        </div>
      ) : inlineControls}
      {/* Bambu speed control — active prints only */}
      {mayControl(printer, true) && (
        <div className="px-3 md:px-4 py-2 space-y-2 border-t border-[var(--brand-border)]">
            <p className="text-xs">{t('card.mode', { mode: speedModes[selectedSpeed - 1] })}</p>
            <input type="range" min="1" max="4" step="1" value={selectedSpeed}
              aria-label={t('card.speed')} aria-valuetext={speedModes[selectedSpeed - 1]}
              disabled={commandPending} className="w-full min-h-8"
              onChange={event => {
                const level = Number(event.target.value)
                if (!commandBusy.current && mayControl(currentPrinter.current, true) && Number.isInteger(level) && level >= 1 && level <= 4) {
                  setSpeedDraft({ identity: JSON.stringify(getCurrentUser()), printerId: printer.id, level })
                }
              }} />
            <div className="flex flex-wrap justify-between gap-x-3 gap-y-1 text-xs text-[var(--brand-text-secondary)]">
              {speedModes.map(mode => <span key={mode}>{mode}</span>)}
            </div>
            <button disabled={commandPending} className="min-h-11 px-3 py-2 rounded-md text-xs bg-[var(--brand-input-bg)] disabled:opacity-50"
              onClick={event => { event.stopPropagation(); void sendCardCommand('speed', selectedSpeed) }}>{t('card.apply')}</button>
        </div>
      )}
      {commandOutcome?.identity === JSON.stringify(getCurrentUser()) && commandOutcome.printerId === printer.id && (
        <div role="status" className="px-3 md:px-4 py-2 text-xs">{commandOutcome.text}</div>
      )}
      {/* Data & Diagnostics toolbar */}
      <div className="px-3 md:px-4 py-2 border-t border-[var(--brand-border)] flex flex-wrap items-center gap-1">
        <span className="text-xs text-[var(--brand-text-secondary)] mr-1">{t('card.data')}</span>
        <button onClick={() => setActivePanel(activePanel === 'ams' ? null : 'ams')}
          className={clsx('p-1.5 text-xs flex items-center gap-1 transition-colors',
            activePanel === 'ams' ? 'text-[var(--brand-primary)]' : 'text-[var(--brand-text-secondary)]')}
          aria-label={t('card.environment')} aria-pressed={activePanel === 'ams'}>
          <Thermometer size={14} /> <span className="hidden sm:inline">AMS</span>
        </button>
        <button onClick={() => setActivePanel(activePanel === 'telemetry' ? null : 'telemetry')}
          className={clsx('p-1.5 text-xs flex items-center gap-1 transition-colors',
            activePanel === 'telemetry' ? 'text-[var(--brand-primary)]' : 'text-[var(--brand-text-secondary)]')}
          aria-label={t('card.print_data')} aria-pressed={activePanel === 'telemetry'}>
          <Activity size={14} /> <span className="hidden sm:inline">{t('card.telemetry')}</span>
        </button>
        <button onClick={() => setActivePanel(activePanel === 'nozzle' ? null : 'nozzle')}
          className={clsx('p-1.5 text-xs flex items-center gap-1 transition-colors',
            activePanel === 'nozzle' ? 'text-[var(--brand-primary)]' : 'text-[var(--brand-text-secondary)]')}
          aria-label={t('card.lifecycle')} aria-pressed={activePanel === 'nozzle'}>
          <CircleDot size={14} /> <span className="hidden sm:inline">{t('printers.nozzle_temp')}</span>
        </button>
        <button onClick={() => setActivePanel(activePanel === 'hms' ? null : 'hms')}
          className={clsx('p-1.5 text-xs flex items-center gap-1 transition-colors',
            activePanel === 'hms' ? 'text-[var(--brand-primary)]' : 'text-[var(--brand-text-secondary)]')}
          aria-label={t('card.hms')} aria-pressed={activePanel === 'hms'}>
          <AlertTriangle size={14} /> <span className="hidden sm:inline">HMS</span>
        </button>
      </div>
      {activePanel === 'ams' && <AmsEnvironmentChart printerId={printer.id} onClose={() => setActivePanel(null)} />}
      {activePanel === 'telemetry' && <PrinterTelemetryChart printerId={printer.id} apiType={printer.api_type} onClose={() => setActivePanel(null)} />}
      {activePanel === 'nozzle' && <NozzleStatusCard printerId={printer.id} onClose={() => setActivePanel(null)} />}
      {activePanel === 'hms' && <HmsHistoryPanel printerId={printer.id} readOnly={!!printer.unidentified_rack} apiType={printer.api_type} onClose={() => setActivePanel(null)} />}
    </div>
  )
}
