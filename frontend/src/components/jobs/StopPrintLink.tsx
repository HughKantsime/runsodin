import { Link } from 'react-router-dom'
import { mayControlPrint } from '../printers/PrintControls'

export default function StopPrintLink({ job }: { job: { status: string; printer_id?: number | null; printer?: { name?: string | null } | null } }) {
  if (job.status !== 'printing' || job.printer_id == null || !mayControlPrint()) return null
  return (
    <Link to={`/printers/${job.printer_id}`} onClick={event => event.stopPropagation()}
      aria-label={`Stop print on ${job.printer?.name || `printer ${job.printer_id}`}`}
      className="rounded-md text-sm underline">Stop print</Link>
  )
}
