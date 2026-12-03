import { hmsFaults } from '../../utils/hms'
import { controlActivity } from '../../utils/printControl'
import { HmsGroup } from './ActiveHms'
import { PrintControls } from './PrintControls'

type FaultPrinter = { id: number; gcode_state: string | null; hms_errors?: unknown }

export default function FaultActions({ printer, alertMessage }: { printer: FaultPrinter; alertMessage?: string | null }) {
  const faults = hmsFaults(printer.hms_errors).filter(event => event?.message || event?.code != null)
  return <section aria-label="Printer fault and actions" className="min-w-0 space-y-2 [overflow-wrap:anywhere] [&>div.flex]:flex-wrap [&_button]:min-h-11">
    {faults.length > 0 ? <HmsGroup entries={faults} title="Active faults" /> : alertMessage && <p>{alertMessage}</p>}
    {controlActivity(printer) && <PrintControls printerId={printer.id} inline />}
  </section>
}
