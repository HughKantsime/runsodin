import { useTranslation } from '../../contexts/I18nContext'
import Table from '../ui/Table'
import PlateCleared from '../printers/PlateCleared'
import RecoveryNote from '../printers/RecoveryNote'
import { Link } from 'react-router-dom'
import type { Printer, PrintJob, Job, Alert } from '../../types'
import { PrinterStatusBadge } from '../ui/StatusBadge'
import PrinterCard, { NextJobLabel, PrintTelemetry, Temperatures } from './PrinterCard'
import { activePrint, currentFaultAlert, needsYou, nextJob } from './data'
import { displayName } from '../../utils/displayName'
import { isPrintingState } from '../../utils/shared'
import { useDensity } from './DensityToggle'

export default function PrinterRows({ printers, prints = [], queue = [], now, showRecovery = true }: { printers: Printer[]; showRecovery?: boolean; prints?: PrintJob[]; queue?: Job[]; now?: number }) {
  const { t } = useTranslation()
  return <div className="f-table-scroll"><Table className="f-table"><caption className="sr-only">{t('floor.fleet')}</caption><thead><tr>{[t('common.printer'), t('floor.state'), t('common.job'), t('printers.progress'), t('floor.temps')].map(label => <th scope="col" key={label}>{label}</th>)}</tr></thead><tbody>
    {printers.map(printer => { const job = activePrint(printer, prints); const next = nextJob(printer, queue)
      return <tr key={printer.id}><th scope="row"><Link to={`/printers/${printer.id}`}>{printer.nickname || printer.name}</Link></th><td><PrinterStatusBadge localized printer={printer} />{needsYou(printer) && <Link className="f-action" to={`/#needs-you-${printer.id}`}>{t('floor.resolve')}</Link>}<PlateCleared printer={printer} />{showRecovery && <RecoveryNote printer={printer} />}</td><td>{job ? displayName(job, t('common.unnamed_print')) : next ? <NextJobLabel job={next} /> : '—'}</td><td><PrintTelemetry job={job} now={now} printing={isPrintingState(printer)} /></td><td><Temperatures printer={printer} /></td></tr>
    })}
  </tbody></Table></div>
}
export function Fleet({ printers, prints = [], queue = [], alerts = [], now }: { printers: Printer[]; alerts?: Alert[]; prints?: PrintJob[]; queue?: Job[]; now?: number }) {
  const [density] = useDensity()
  return <div data-density={density} className="f-fleet"><div className="f-comfortable f-card-grid">{printers.map(printer => {
    const job = activePrint(printer, prints)
    return <PrinterCard showRecovery={false} key={printer.id} printer={printer} job={job} next={nextJob(printer, queue)} now={now}
      alertMessage={currentFaultAlert(alerts, printer.id, job)?.message ?? null} />
  })}</div><div className="f-compact"><PrinterRows showRecovery={false} printers={printers} prints={prints} queue={queue} now={now} /></div></div>
}
