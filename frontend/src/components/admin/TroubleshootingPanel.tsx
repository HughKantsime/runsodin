import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { fetchAPI } from '../../api'
import { Button, Card } from '../ui'
import { parseServerDate } from '../../utils/shared'

type Check = { stage: string; status: string; message: string; next_step: string; details: Record<string, unknown> }
type Result = { diagnostic_id: string; checked_at: string; checks: Check[] }
type Report = Result & { included: string[]; [key: string]: unknown }

function Results({ result }: { result: Result | null }) {
  const { t } = useTranslation()
  const diagnosticLabel = (code: string) => {
    switch (code) {
      case 'version': return t('troubleshootingPanel.version')
      case 'data_folder_lock': return t('troubleshootingPanel.data_folder_lock')
      case 'database': return t('troubleshootingPanel.database')
      case 'upload_storage': return t('troubleshootingPanel.upload_storage')
      case 'upload_write': return t('troubleshootingPanel.upload_write')
      case 'services': return t('troubleshootingPanel.services')
      case 'application_url': return t('troubleshootingPanel.application_url')
      case 'spool_slot_integrity': return t('troubleshootingPanel.spool_slot_integrity')
      case 'ftps_tls': return t('troubleshootingPanel.ftps_tls')
      case 'ftps_auth': return t('troubleshootingPanel.ftps_auth')
      case 'ftps_protection': return t('troubleshootingPanel.ftps_protection')
      case 'transfer_upload': return t('troubleshootingPanel.transfer_upload')
      case 'transfer_verify': return t('troubleshootingPanel.transfer_verify')
      case 'transfer_cleanup': return t('troubleshootingPanel.transfer_cleanup')
      case 'destination': return t('troubleshootingPanel.destination')
      case 'transfer': return t('troubleshootingPanel.transfer')
      case 'configuration': return t('troubleshootingPanel.configuration')
      case 'mqtt_status': return t('troubleshootingPanel.mqtt_status')
      case 'http_status': return t('troubleshootingPanel.http_status')
      case 'protocol': return t('troubleshootingPanel.protocol')
      case 'pass': return t('troubleshootingPanel.pass')
      case 'warn': return t('troubleshootingPanel.warn')
      case 'fail': return t('troubleshootingPanel.fail')
      case 'unknown': return t('slot.unknown')
      case 'skipped': return t('troubleshootingPanel.skipped')
      case 'unsupported': return t('troubleshootingPanel.unsupported')
      case 'storage_state': return t('troubleshootingPanel.storage_state')
      case 'running': return t('troubleshootingPanel.running')
      case 'total': return t('troubleshootingPanel.total')
      case 'configured_min_free_bytes': return t('troubleshootingPanel.configured_min_free_bytes')
      case 'administrator_override': return t('troubleshootingPanel.administrator_override')
      case 'total_bytes': return t('troubleshootingPanel.total_bytes')
      case 'free_bytes': return t('troubleshootingPanel.free_bytes')
      case 'reserve_bytes': return t('troubleshootingPanel.reserve_bytes')
      case 'upload_headroom_bytes': return t('troubleshootingPanel.upload_headroom_bytes')
      case 'upload_directory_exists': return t('troubleshootingPanel.upload_directory_exists')
      case 'duplicates': return t('troubleshootingPanel.duplicates')
      case 'contradictions': return t('troubleshootingPanel.contradictions')
      case 'ready': return t('troubleshootingPanel.ready')
      case 'blocked': return t('troubleshootingPanel.blocked')
      case 'configuration_error': return t('troubleshootingPanel.configuration_error')
      case 'unavailable': return t('troubleshootingPanel.unavailable')
      default: return t.locale === 'en' ? code.replaceAll('_', ' ') : code
    }
  }
  if (!result) return null
  return <div className="space-y-3 mt-4">
    <p className="text-xs text-[var(--brand-text-muted)]">{t('troubleshootingPanel.checked_time_id_id', { time: parseServerDate(result.checked_at).toLocaleString(t.locale === 'en' ? undefined : t.locale), id: result.diagnostic_id })}</p>
    {result.checks.map((item, i) => {
      // Nested Raise3D readings are shown in full in the support report preview.
      const details = Object.entries(item.details).filter(([key]) => key !== 'raise3d_reads')
      return <div key={`${item.stage}-${i}`} className="border border-[var(--brand-card-border)] rounded-md p-3">
        <p className="font-semibold">{diagnosticLabel(item.stage)}: {diagnosticLabel(item.status)}</p>
        <p>{item.message}</p>
        {item.next_step && <p className="text-sm mt-1">{t('troubleshootingPanel.next_step', { step: item.next_step })}</p>}
        {details.length > 0 && <dl className="text-xs mt-2 break-words">{details.map(([key, value]) => <div key={key}><dt className="inline">{diagnosticLabel(key)}: </dt><dd className="inline">{typeof value === 'number' && key.endsWith('_bytes') ? `${(value / 1024 ** 3).toFixed(2)} GiB` : key === 'storage_state' ? diagnosticLabel(String(value)) : String(value)}</dd></div>)}</dl>}
      </div>
    })}
    <p className="text-sm text-[var(--brand-text-muted)]">{t('troubleshootingPanel.these_checks_do_not_verify_a_physical')}</p>
  </div>
}

export default function TroubleshootingPanel() {
  const { t } = useTranslation()
  const [printers, setPrinters] = useState<Array<{ id: number; name: string; api_type: string }>>([])
  const [printerId, setPrinterId] = useState('')
  const [server, setServer] = useState<Result | null>(null)
  const [printer, setPrinter] = useState<Result | null>(null)
  const [transfer, setTransfer] = useState<Result | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [problem, setProblem] = useState('')
  const [logs, setLogs] = useState(false)
  const [report, setReport] = useState<Report | null>(null)
  useEffect(() => { fetchAPI<Array<{ id: number; name: string; api_type: string }>>('/printers').then(setPrinters).catch(() => setError(t('troubleshootingPanel.could_not_load_saved_printers_reload_this'))) }, [])
  const selected = printers.find(p => String(p.id) === printerId)
  async function run(kind: string) {
    setBusy(kind); setError(''); setReport(null)
    if (kind === 'server') setServer(null)
    else if (kind === 'transfer') setTransfer(null)
    else setPrinter(null)
    try {
      const result = await fetchAPI<Result>(`/system/troubleshooting/${kind === 'server' ? 'server' : 'printer'}`, {
        method: 'POST', body: JSON.stringify(kind === 'server' ? {} : { printer_id: Number(printerId), transfer: kind === 'transfer', confirm_transfer: confirmed }),
      })
      if (kind === 'server') setServer(result)
      else if (kind === 'transfer') setTransfer(result)
      else setPrinter(result)
    } catch (e) { setError(e instanceof Error ? e.message : t('troubleshootingPanel.diagnostic_could_not_run_try_again_or')) }
    finally { setBusy('') }
  }
  async function createReport() {
    setBusy('report'); setError(''); setReport(null)
    try {
      const result = await fetchAPI<Report>('/system/troubleshooting/report', { method: 'POST', headers: logs ? { 'X-ODIN-Controlled-Ack': 'true' } : {}, body: JSON.stringify({ problem, include_logs: logs }) })
      setReport({ ...result, included: [...(result.included || []), ...(printer ? ['latest selected-printer checks'] : []), ...(transfer ? ['latest selected-printer transfer checks'] : [])], printer_checks: printer, transfer_checks: transfer })
    } catch (e) { setError(e instanceof Error ? e.message : t('troubleshootingPanel.support_report_could_not_be_created')) }
    finally { setBusy('') }
  }
  function download() {
    const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }))
    const a = document.createElement('a'); a.href = url; a.download = `odin-support-${report.diagnostic_id}.json`; a.click(); URL.revokeObjectURL(url)
  }
  return <Card padding="lg" className="mb-4 md:mb-6">
    <h2 className="text-lg font-semibold">{t('troubleshootingPanel.troubleshooting')}</h2>
    <p className="text-sm mt-2">{t('troubleshootingPanel.run_checks_review_the_results_and_prepare')}</p>
    {error && <p role="alert" className="mt-3 text-red-500">{error}</p>}
    <div aria-live="polite" aria-busy={Boolean(busy)}>
      <section className="mt-5"><h3 className="font-semibold">{t('troubleshootingPanel.server')}</h3>
        <Button disabled={Boolean(busy)} onClick={() => run('server')}>{busy === 'server' ? t('troubleshootingPanel.checking_server') : t('troubleshootingPanel.check_server')}</Button>
        <Results result={server}/>
      </section>
      <section className="mt-5"><h3 className="font-semibold">{t('troubleshootingPanel.saved_printer')}</h3>
        <label htmlFor="diagnostic-printer" className="block text-sm mb-1">{t('common.printer')}</label>
        <select id="diagnostic-printer" className="w-full rounded-md p-2 bg-[var(--brand-input-bg)]" value={printerId} disabled={Boolean(busy)} onChange={e => { setPrinterId(e.target.value); setPrinter(null); setTransfer(null); setConfirmed(false); setReport(null) }}>
          <option value="">{t('jobRun.choose_a_printer')}</option>{printers.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        {!printers.length && <p className="text-sm mt-2">{t('troubleshootingPanel.add_a_printer_in_printers_before_checking')}</p>}
        <div className="mt-3"><Button disabled={Boolean(busy) || !printerId} onClick={() => run('printer')}>{busy === 'printer' ? t('troubleshootingPanel.checking_printer') : t('troubleshootingPanel.check_printer')}</Button></div>
        <Results result={printer}/>
        <div className="mt-4">
          <p className="text-sm">{t('troubleshootingPanel.bambu_lan_transfer_test_uploads_a_small')}</p>
          <label className="flex gap-2 mt-2 text-sm"><input type="checkbox" checked={confirmed} disabled={Boolean(busy) || selected?.api_type !== 'bambu'} onChange={e => setConfirmed(e.target.checked)}/>{t('troubleshootingPanel.i_authorize_this_temporary_file_transfer_to')}</label>
          <Button disabled={Boolean(busy) || !confirmed || selected?.api_type !== 'bambu'} onClick={() => run('transfer')}>{busy === 'transfer' ? t('troubleshootingPanel.testing_transfer') : t('troubleshootingPanel.test_file_transfer')}</Button>
          {selected && selected.api_type !== 'bambu' && <p className="text-sm">{t('troubleshootingPanel.a_safe_transfer_test_is_not_available')}</p>}
          <Results result={transfer}/>
        </div>
      </section>
      <section className="mt-5"><h3 className="font-semibold">{t('troubleshootingPanel.support_report')}</h3>
        <label htmlFor="diagnostic-problem" className="block text-sm">{t('troubleshootingPanel.what_happened_avoid_names_passwords_and_student')}</label>
        <textarea id="diagnostic-problem" maxLength={2000} className="w-full rounded-md p-2 bg-[var(--brand-input-bg)]" value={problem} disabled={Boolean(busy)} onChange={e => { setProblem(e.target.value); setReport(null) }}/>
        <label className="flex gap-2 text-sm"><input type="checkbox" checked={logs} disabled={Boolean(busy)} onChange={e => { setLogs(e.target.checked); setReport(null) }}/>{t('troubleshootingPanel.include_recent_filtered_logs_i_acknowledge_these')}</label>
        <div className="mt-3"><Button disabled={Boolean(busy)} onClick={createReport}>{busy === 'report' ? t('troubleshootingPanel.preparing_report') : t('troubleshootingPanel.preview_support_report')}</Button></div>
        {report && <div className="mt-3">
          <p className="text-sm">{t('troubleshootingPanel.review_the_full_report_below_nothing_has')}</p>
          <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-all text-xs p-3 bg-[var(--brand-input-bg)]" tabIndex={0} aria-label={t('troubleshootingPanel.support_report_preview')}>{JSON.stringify(report, null, 2)}</pre>
          <div className="flex gap-3 flex-wrap mt-3"><Button onClick={download}>{t('troubleshootingPanel.download_report')}</Button>
            <a className="underline p-2" href={`mailto:support@runsodin.com?subject=${encodeURIComponent('ODIN support report '+report.diagnostic_id)}&body=${encodeURIComponent('Hi ODIN Support,\n\nI have a diagnostic report: '+report.diagnostic_id+'\nChecked: '+report.checked_at+'\n\nI will attach the downloaded report after reviewing it.\n')}`}>{t('troubleshootingPanel.open_email_draft')}</a></div>
          <p className="text-sm mt-2">{t('troubleshootingPanel.download_and_attach_the_report_yourself_the')}</p>
        </div>}
      </section>
    </div>
  </Card>
}
