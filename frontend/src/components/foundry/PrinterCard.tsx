import { useTranslation } from '../../contexts/I18nContext'
import AmsDrying from '../printers/AmsDrying'
import FeedingNotice from '../printers/FeedingNotice'
import RecoveryNote from '../printers/RecoveryNote'
import FaultActions, { faultActionsOnline } from '../printers/FaultActions'
import ActiveHms from '../printers/ActiveHms'
import InstalledNozzles from '../printers/InstalledNozzles'
import LivePrintValues, { showPrinterReadings } from '../printers/LivePrintValues'
import { controlActivity } from '../../utils/printControl'
import { PrintControls, usePrintControls } from '../printers/PrintControls'
import PlateCleared from '../printers/PlateCleared'
import { useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import Modal from '../ui/Modal'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { printerTelemetry } from '../../api'
import type { Printer, PrintJob, Job } from '../../types'
import { PrinterStatusBadge } from '../ui/StatusBadge'
import SlotTile, { slotLabel } from './SlotTile'
import { waitingLine } from '../jobs/waitingLine'
import { displayName } from '../../utils/displayName'
import { ExperimentalOptIn, SupportLevelBadge } from '../printers/SupportLevel'
import { isP3C, isActivePrintState, isDualNozzle, isRackPrinter, isPrintingState } from '../../utils/shared'
import { needsYou, number, utc } from './data'

export function PrintTelemetry({ job, now = Date.now(), printing = false }: { job?: PrintJob; now?: number; printing?: boolean }) {
  const { t, formatLocale } = useTranslation()
  if (!job) return null
  if (job.awaiting_confirmation) return <p role="status">{t('floor.confirmation')}</p>
  const percent = number(job.progress_percent) && job.progress_percent >= 0 && job.progress_percent <= 100 ? job.progress_percent : null
  const remaining = number(job.remaining_minutes) && job.remaining_minutes >= 0 ? job.remaining_minutes : null
  return <div className="f-progress">
    {percent !== null && <div role="progressbar" aria-label={t('floor.progress')} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}><span style={{ width: `${percent}%` }} /></div>}
    <div className="f-row f-mono">
      <span>{percent !== null ? `${percent}%` : t('floor.unknown')}{number(job.current_layer) && number(job.total_layers) ? t('floor.layer', { current: job.current_layer, total: job.total_layers }) : ''}</span>
      {printing && remaining !== null && <span>{t('floor.estimate', { time: new Date(now + remaining * 60000).toLocaleTimeString(formatLocale, { hour: '2-digit', minute: '2-digit' }) })}</span>}
    </div>
  </div>
}
export function Temperatures({ printer }: { printer: Printer }) {
  const { t } = useTranslation()
  const dual = isDualNozzle(printer.machine_type)
  const { data } = useQuery({ queryKey: ['nozzle-status', printer.id], queryFn: () => printerTelemetry.nozzleStatus(printer.id) as Promise<{ nozzle_0?: { temp?: number }; nozzle_1?: { temp?: number } }>, enabled: dual, refetchInterval: 30000 })
  return <div className="f-temps f-mono">
    {dual ? <>{number(data?.nozzle_1?.temp) && <span>{t('floor.left', { temp: Math.round(data.nozzle_1.temp) })}</span>}{number(data?.nozzle_0?.temp) && <span>{t('floor.right', { temp: Math.round(data.nozzle_0.temp) })}</span>}</>
      : number(printer.nozzle_temp) && <span>{t('floor.nozzle', { temp: Math.round(printer.nozzle_temp) })}</span>}
    {number(printer.chamber_temp) && <span>{t('floor.chamber', { temp: Math.round(printer.chamber_temp) })}</span>}
    {number(printer.bed_temp) && <span>{t('floor.bed', { temp: Math.round(printer.bed_temp) })}</span>}
  </div>
}
function feed(printer: Printer) {
  if (isRackPrinter(printer)) return ''
  const slots = (printer.filament_slots || []).filter(slot => slot.reported_by_printer !== false)
  if (printer.api_type === 'bambu') {
    const units = new Set(slots.filter(s => s.slot_number <= 16).map(s => Math.floor((s.slot_number - 1) / 4))).size
    return [units ? (units === 1 ? 'AMS' : `${units} AMS`) : '', slots.some(s => s.slot_number >= 17 && s.slot_number <= 24) ? 'AMS HT' : ''].filter(Boolean).join(' + ')
  }
  return printer.api_type === 'anycubic_lan' && slots.length ? 'ACE' : ''
}
export function NextJobLabel({ job }: { job: Job }) {
  const { t, formatLocale } = useTranslation()
  const waiting = job.next_on_printer === 'waiting'
  return <>
    <p>{waiting ? t('floor.waiting', { name: displayName(job, t('common.unnamed_print')) }) : t('floor.next', { name: displayName(job, t('common.unnamed_print')) })}</p>
    {job.waiting_reason && <p>{waitingLine(job.waiting_reason, t, formatLocale)}</p>}
  </>
}

export default function PrinterCard({ printer, alertMessage, job, next, now, children, selection, statusDetail, slots, showRecovery = false, rackSlotsVisible = true, slotVariant = 'compact' }: { printer: Printer; alertMessage?: string | null; job?: PrintJob; next?: Job; now?: number; children?: ReactNode; selection?: ReactNode; statusDetail?: ReactNode; slots?: ReactNode; showRecovery?: boolean; rackSlotsVisible?: boolean; slotVariant?: 'full' | 'compact' }) {
  const { t, formatLocale } = useTranslation()
  const [filamentsOpen, setFilamentsOpen] = useState(false)
  const rack = isRackPrinter(printer)
  const hasFault = needsYou(printer)
  const controls = usePrintControls()
  return <article className="f-card" aria-label={printer.nickname || printer.name}>
    <div className="f-row"><div className="f-printer-heading">{selection}<div><h2><Link to={`/printers/${printer.id}`}>{printer.nickname || printer.name}</Link></h2><p className="f-secondary">{[printer.model, feed(printer)].filter(Boolean).join(' · ')}</p></div></div><PrinterStatusBadge localized printer={printer} /></div>
    {slotVariant === 'compact' && (isP3C(printer) || printer.unidentified_rack) && <><SupportLevelBadge printer={printer} /><ExperimentalOptIn printer={printer} /></>}
    {statusDetail}
    <ActiveHms printer={printer} noticesOnly={slotVariant === 'compact'} faultsShownWithActions={hasFault && faultActionsOnline(printer, controls?.printers)} />
    {job && <p className="f-job">{displayName(job, t('common.unnamed_print'))}</p>}
    {isActivePrintState(printer) && !job?.awaiting_confirmation && showPrinterReadings(printer, job)
      ? <LivePrintValues printer={printer} foundry />
      : <PrintTelemetry job={job} now={now} printing={isPrintingState(printer)} />}
    {hasFault
      ? <FaultActions printer={printer} alertMessage={alertMessage} />
      : controlActivity(printer) && <PrintControls printer={printer} inline />}
    {job?.recording_note && <p>{job.recording_note}</p>}
    {next && <div className="f-next"><NextJobLabel job={next} />
      {Number.isFinite(utc(next.scheduled_start)) && <p className="f-mono">{t('floor.scheduled', { time: new Date(utc(next.scheduled_start)).toLocaleString(formatLocale) })}</p>}
      {!!next.ams_slot_nozzles?.length && <p className="f-mono">{next.ams_slot_nozzles.map(({ source_index, slot_number, nozzle }) => <span key={source_index}>{nozzle ? `${nozzle === 'right' ? t('floor.right_nozzle') : t('floor.left_nozzle')} · ` : ''}{slotLabel(printer.api_type, slot_number, t)}{source_index < next.ams_slot_nozzles!.length - 1 ? ' · ' : ''}</span>)}</p>}
      {!next.ams_slot_nozzles?.length && next.ams_mapping?.length > 0 && <p className="f-mono">{next.ams_mapping.filter(n => Number.isInteger(n) && n >= 0 && n < 24).map(n => slotLabel('bambu', n + 1)).join(' · ')}</p>}
    </div>}
    <PlateCleared printer={printer} />
    {(!rack || slotVariant === 'compact') && <AmsDrying t={t} units={printer.ams_drying} />}
    {rack && rackSlotsVisible && slotVariant === 'compact' && <InstalledNozzles rack humidity={printer.ams_humidity} feedingSlot={isActivePrintState(printer) ? printer.feeding_slot : null} nozzles={printer.installed_nozzles} slots={printer.filament_slots} />}
    {!rack && (slots || printer.filament_slots?.length > 0) && <div className={slotVariant === 'compact' ? 'f-slots f-slots-compact' : 'f-slots'} style={slotVariant === 'compact' ? { gridTemplateColumns: `repeat(${Math.min(5, printer.filament_slots?.length || 4)}, minmax(0, 1fr))` } : undefined}>{slots || printer.filament_slots.map(slot => <SlotTile key={slot.slot_number} apiType={printer.api_type} slot={slot} variant={slotVariant} label={slotVariant === 'compact' && printer.api_type === 'bambu' && slot.slot_number <= 16 && (isDualNozzle(printer.machine_type) || printer.filament_slots.some(s => s.slot_number > 4)) ? `${Math.floor((slot.slot_number - 1) / 4) + 1}·${(slot.slot_number - 1) % 4 + 1}` : undefined} state={printer.feeding_slot === slot.slot_number ? 'feeding' : undefined} />)}</div>}
    {(!rack || (rackSlotsVisible && slotVariant === 'compact')) && <FeedingNotice printer={printer} />}
    {showRecovery && <RecoveryNote printer={printer} />}
    {!rack && !slots && slotVariant === 'compact' && printer.filament_slots?.length > 0 && <>
      <button type="button" className="min-h-11 text-left underline" aria-expanded={filamentsOpen}
        onClick={event => { event.stopPropagation(); setFilamentsOpen(true) }}>{t('floor.filaments')}</button>
      {filamentsOpen && createPortal(<Modal closeLabel={t('common.close')} isOpen title={t('floor.filaments')} size="xl" onClose={() => setFilamentsOpen(false)}>
        <div className="space-y-2">{printer.filament_slots.map(slot => <SlotTile key={slot.slot_number} slot={slot}
          apiType={printer.api_type} expandable={false} state={printer.feeding_slot === slot.slot_number ? 'feeding' : undefined} />)}</div>
      </Modal>, document.body)}
    </>}
    <Temperatures printer={printer} />
    {children}
  </article>
}
