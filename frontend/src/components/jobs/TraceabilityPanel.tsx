import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useRef, useState } from 'react'
import { useLicense } from '../../LicenseContext'
import { canDo } from '../../permissions'
import { traceability, type TraceabilityRecord, type InspectionPolicy } from '../../api/traceability'

import { FieldSetup, FieldValues } from './TraceabilityFields'
import PieceSerials from './PieceSerials'
import SerialNumberSettings from './SerialNumberSettings'

export default function TraceabilityPanel() {
  const { t } = useTranslation()
  const { hasFeature } = useLicense()
  const [jobId, setJobId] = useState('')
  const [record, setRecord] = useState<TraceabilityRecord | null>(null)
  const [fieldsChanged, setFieldsChanged] = useState(false)
  const [notes, setNotes] = useState('')
  const [result, setResult] = useState<'pass' | 'fail'>('pass')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [error, setError] = useState<Error | null>(null)
  const alert = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    if (error) {
      alert.current?.focus({ preventScroll: true })
      alert.current?.scrollIntoView?.({ block: 'center' })
    }
  }, [error])
  const [busy, setBusy] = useState(false)
  const [orgId, setOrgId] = useState('')
  const [target, setTarget] = useState('')
  const [kind, setKind] = useState<'printer_tag' | 'product'>('printer_tag')
  const [required, setRequired] = useState(true)
  const [policies, setPolicies] = useState<InspectionPolicy[] | null>(null)
  const run = async (action: () => Promise<unknown>) => {
    setBusy(true); setError(null)
    try { await action() } catch (e) { setError(e instanceof Error ? e : new Error(t('piece.request_failed'))) }
    finally { setBusy(false) }
  }
  const missing = record?.custom_fields_missing ?? []
  const resultCode = record?.inspection.inspection_result
  const inspection = resultCode == null ? t('piece.not_inspected')
    : t.locale === 'en' ? resultCode
    : resultCode === 'pass' ? t('piece.pass') : resultCode === 'fail' ? t('piece.fail') : resultCode
  if (!hasFeature('traceability') || !canDo('jobs.traceability')) return null
  const input = 'max-w-full min-w-0 rounded border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2'
  const button = 'rounded border border-[var(--brand-card-border)] px-3 py-2 disabled:opacity-50'
  return <details className="my-4 min-w-0 [overflow-wrap:anywhere] [&_label]:min-w-0 [&_label]:max-w-full rounded border border-[var(--brand-card-border)] p-4">
    <summary className="cursor-pointer font-semibold">{t('piece.part_traceability_certificates')}</summary>
    <div className="mt-3 space-y-4">
      <p className="text-sm">{t('piece.intro')}</p>
      <form className="flex flex-wrap gap-2" onSubmit={e => { e.preventDefault(); setRecord(null); setFieldsChanged(false); void run(async () => { const r = await traceability.get(Number(jobId)); setRecord(r); setNotes(r.inspection.inspection_notes || ''); setResult(r.inspection.inspection_result || 'pass') }) }}>
        <label>{t('piece.job_id')} <input aria-label={t('piece.traceability_job_id')} type="number" min="1" required disabled={busy} className={input} value={jobId} onChange={e => { setJobId(e.target.value); setRecord(null) }} /></label>
        <button className={button} disabled={busy}>{t('piece.load_record')}</button>
      </form>
      {error && <p ref={alert} tabIndex={-1} role="alert" className="text-red-400">{error.message}</p>}
      {busy && <p role="status">{t('piece.working')}</p>}
      {record && <section aria-label={t('piece.part_traceability_record')} className="space-y-3">
        <h3 className="font-semibold">{t('piece.job_attempt', { job_id: record.job_id, attempt: record.attempt })}</h3>
        <PieceSerials values={record.serials ?? []} groups={[{ job_id: record.job_id, attempt: record.attempt, serials: record.serials ?? [] }]} />
        {record.serial_assignment_error && <p>{record.serial_assignment_error}</p>}
        <p>{t('piece.file', { value: record.file.name || t('piece.not_recorded') })}</p>
        <p className="break-all">SHA-256: {record.file.sha256 || t('piece.not_recorded')}</p>
        <p>{t('piece.inspection', { value: inspection, other: record.inspection_required ? t('piece.mandatory') : t('piece.elective') })}</p>
        <p>{t('piece.delivery', { value: record.delivery.delivered_at || t('piece.not_delivered') })}</p>
        {missing.length > 0 && <p>{t('trace.missing', { labels: missing.join(', ') })}</p>}
        <div className="flex flex-wrap gap-2">
          <button className={button} disabled={busy} onClick={() => void run(() => traceability.certificate(record.job_id))}>{t('piece.download_signed_certificate')}</button>
          {canDo('jobs.deliver') && <button className={button} disabled={busy || fieldsChanged || missing.length > 0 || !!record.delivery.delivered_at || record.inspection.inspection_result === 'fail' || (record.inspection_required && record.inspection.inspection_result !== 'pass')} onClick={() => void run(async () => setRecord(await traceability.deliver(record.job_id)))}>{t('piece.mark_delivered')}</button>}
        </div>
        {canDo('jobs.inspect') && !record.delivery.delivered_at && <form className="space-y-2" onSubmit={e => { e.preventDefault(); void run(async () => setRecord(await traceability.inspect(record.job_id, result, notes))) }}>
          <label>{t('piece.inspection_result')} <select className={input} value={result} onChange={e => setResult(e.target.value as 'pass' | 'fail')}><option value="pass">{t('piece.pass')}</option><option value="fail">{t('piece.fail')}</option></select></label>
          <label className="block">{t('piece.inspection_notes')}<textarea className={`${input} block w-full`} maxLength={4000} value={notes} onChange={e => setNotes(e.target.value)} /></label>
          <button className={button} disabled={busy}>{t('piece.save_inspection')}</button>
        </form>}
        <FieldValues key={record.job_id + '-' + record.attempt} record={record} busy={busy} run={run} onSaved={setRecord} onDirty={setFieldsChanged} />
        <details><summary>{t('piece.full_evidence_and_audit_trail')}</summary><pre className="whitespace-pre-wrap break-all text-xs max-h-96 overflow-auto">{JSON.stringify(record, null, 2)}</pre></details>
      </section>}
      <form className="flex flex-wrap items-end gap-2" onSubmit={e => { e.preventDefault(); void run(() => traceability.batch(start, end)) }}>
        <label>{t('piece.from_utc')}<input type="date" required className={`${input} block`} value={start} onChange={e => setStart(e.target.value)} /></label>
        <label>{t('piece.until_exclusive_utc')}<input type="date" required className={`${input} block`} value={end} min={start} onChange={e => setEnd(e.target.value)} /></label>
        <button className={button} disabled={busy || !start || !end || start >= end}>{t('piece.export_date_range')}</button>
      </form>
      {canDo('jobs.inspection_policy') && <SerialNumberSettings />}
      {canDo('jobs.traceability_fields') && <FieldSetup busy={busy} run={run} refresh={async () => {
        if (record) setRecord(await traceability.get(record.job_id))
      }} />}
      {canDo('jobs.inspection_policy') && <details><summary>{t('piece.inspection_policies')}</summary>
        <p className="text-sm">{t('piece.policy_help')}</p>
        <form className="flex flex-wrap items-end gap-2 mt-2" onSubmit={e => { e.preventDefault(); void run(async () => { await traceability.policy({ org_id: Number(orgId), target_kind: kind, target_key: target, required }); setPolicies(await traceability.policies(Number(orgId))) }) }}>
          <label>{t('piece.organization_id_0_for_platform')}<input className={`${input} block`} type="number" min="0" required value={orgId} onChange={e => { setOrgId(e.target.value); setPolicies(null) }} /></label>
          <label>{t('piece.policy_target')}<select className={`${input} block`} value={kind} onChange={e => setKind(e.target.value as typeof kind)}><option value="printer_tag">{t('piece.printer_tag')}</option><option value="product">{t('piece.product_id')}</option></select></label>
          <label>{t('piece.tag_or_product_id')}<input className={`${input} block`} required maxLength={100} value={target} onChange={e => setTarget(e.target.value)} /></label>
          <label><input type="checkbox" checked={required} onChange={e => setRequired(e.target.checked)} /> {t('piece.inspection_required')}</label>
          <button className={button} disabled={busy}>{t('piece.save_policy')}</button>
          <button type="button" className={button} disabled={busy || !orgId} onClick={() => void run(async () => setPolicies(await traceability.policies(Number(orgId))))}>{t('piece.load_policies')}</button>
        </form>
        {policies && <ul>{policies.map(p => <li key={`${p.target_kind}:${p.target_key}`}>{p.target_kind === 'product' ? t('labels.product') : t('piece.printer_tag')} {p.target_key}: {p.required ? t('piece.required') : t('piece.optional')}</li>)}</ul>}
      </details>}
    </div>
  </details>
}
