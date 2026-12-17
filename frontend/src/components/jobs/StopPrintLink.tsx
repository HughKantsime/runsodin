import { useTranslation } from '../../contexts/I18nContext'
import { Link } from 'react-router-dom'
import { mayControlPrint } from '../printers/PrintControls'

export default function StopPrintLink({ job }: { job: { status: string; printer_id?: number | null; printer?: { name?: string | null } | null } }) {
  const { t } = useTranslation()
  if (job.status !== 'printing' || job.printer_id == null || !mayControlPrint()) return null
  return (
    <Link to={`/printers/${job.printer_id}`} onClick={event => event.stopPropagation()}
      aria-label={t('jobs.stop_on', { printer: job.printer?.name || t('jobs.printer_number', { id: job.printer_id }) })}
      className="rounded-md text-sm underline">{t('jobs.stop')}</Link>
  )
}
