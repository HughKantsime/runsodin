import { useTranslation } from '../../contexts/I18nContext'
import { hmsFaults } from '../../utils/hms'
import { controlActivity } from '../../utils/printControl'
import { HmsGroup } from './ActiveHms'
import { displayState, isOnline } from '../../utils/shared'
import { mayControlPrint, PrintControls, usePrintControls } from './PrintControls'
import { useCurrentFaultAlert } from '../foundry/data'

type FaultPrinter = { id: number; gcode_state: string | null; last_seen?: string | null; hms_errors?: unknown }

export function faultActionsOnline(printer: FaultPrinter, controlPrinters?: FaultPrinter[]) {
  if (printer.last_seen != null) return isOnline(printer)
  // Detail responses can omit the heartbeat that the controls poll supplies.
  const target = controlPrinters?.find(p => p.id === printer.id)
  return displayState(printer) !== 'offline' && !!target && isOnline(target)
}

/**
 * The Floor hands over the alert it already holds: a message, or null for "there is none" (no lookup).
 * A card that omits `alertMessage` (Classic, the Printers page, the detail page) looks the same alert up,
 * so a printer without HMS faults gives the same reason everywhere. Cards render this only for a printer
 * that needs attention, and the lookup runs only while that printer is online and has no HMS fault.
 */
export default function FaultActions({ printer, alertMessage }: { printer: FaultPrinter; alertMessage?: string | null }) {
  const { t } = useTranslation()
  const faults = hmsFaults(printer.hms_errors).filter(event => event?.message || event?.code != null)
  const controls = usePrintControls()
  const online = faultActionsOnline(printer, controls?.printers)
  const lookedUp = useCurrentFaultAlert(printer, online && !faults.length && alertMessage === undefined)?.message
  const reason = alertMessage === undefined ? lookedUp : alertMessage
  const actions = controlActivity(printer) && <PrintControls printer={printer} inline />
  if (!online) return actions
  if (!faults.length && !reason) {
    const target = controls?.printers.find(p => p.id === printer.id)
    if (!actions || !target || !mayControlPrint() || !isOnline(target) || !controlActivity(target)) return actions
  }
  return <section aria-label={t('fault.actions')} className="min-w-0 space-y-2 [overflow-wrap:anywhere] [&>div.flex]:flex-wrap [&_button]:min-h-11">
    {faults.length > 0 ? <HmsGroup entries={faults} title={t('fault.active')} /> : reason && <p>{reason}</p>}
    {actions}
  </section>
}
