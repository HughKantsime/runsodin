import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { educationProgramReports as api, type ProgramFilters, type ProgramReport } from '../../api/educationProgramReports'
import type { ClassRow } from '../../api/educationClasses'
import { Button, Card, Input, Select } from '../ui'

const today = () => new Date().toISOString().slice(0, 10)
export default function ProgramReportForm({ cls, centers = [] }: { cls?: ClassRow; centers?: {id: number; name: string}[] }) {
  const { t, formatLocale } = useTranslation()
  const metric = (key: string) => {
    switch (key) {
      case 'unassigned_jobs': return t('edu.unassigned_jobs')
      case 'completed_jobs': return t('edu.completed_jobs')
      case 'failed_jobs': return t('edu.failed_jobs')
      case 'print_hours': return t('edu.print_hours')
      case 'material_grams': return t('edu.material_grams')
      case 'unknown_hours_jobs': return t('edu.unknown_hours_jobs')
      case 'unknown_material_jobs': return t('edu.unknown_material_jobs')
      case 'unknown_cost_jobs': return t('edu.unknown_cost_jobs')
      case 'excluded_unproved_jobs': return t('edu.excluded_unproved_jobs')
      case 'print_hours_approved_by_instructors': return t('edu.approved_hours')
      case 'unknown_approved_hours_jobs': return t('edu.unknown_approved_hours_jobs')
      case 'students_served': return t('edu.students_served')
      case 'participants': return t('edu.participants')
      case 'concentrators': return t('edu.concentrators')
      case 'success_rate': return t('edu.success_rate')
      case 'program': return t.locale === 'en' ? 'program' : t('edu.program')
      case 'jobs': return t('edu.jobs')
      case 'cost': return t.locale === 'en' ? 'cost' : t('models.cost')
      case 'instructor_entered_teaching_hours': return t.locale === 'en' ? 'instructor entered teaching hours' : t('edu.instructor_entered_teaching_hours')
      default: return key.replace(/_/g, ' ')
    }
  }
  const [options, setOptions] = useState({timezone: 'UTC', perkins_enabled: false})
  useEffect(() => { let active = true; api.options().then(value => { if (active) setOptions(value) }).catch(() => {}); return () => { active = false } }, [])
  const [scope, setScope] = useState(cls ? 'class' : 'program')
  const [start, setStart] = useState(today().slice(0, 4) + '-01-01')
  const [end, setEnd] = useState(today())
  const [template, setTemplate] = useState<'generic' | 'perkins'>('generic')
  const [report, setReport] = useState<ProgramReport | null>(null)
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const [centerId, setCenterId] = useState(String(centers[0]?.id || ''))
  const [term, setTerm] = useState(cls?.term || '')
  const filters: ProgramFilters = { start_date: start, end_date: end, template,
    ...(scope === 'class' ? { class_id: cls?.id } : scope === 'program' ? { cost_center_id: cls?.cost_center_id ?? (centerId ? Number(centerId) : undefined) } : { term }) }
  const action = async (work: () => Promise<unknown>) => {
    if (pending) return
    setPending(true); setError('')
    try { await work() }
    catch (err) { setError(err instanceof Error ? err.message : t('edu.unable_to_complete_reporting_action')) }
    finally { setPending(false) }
  }
  return <Card className="space-y-4">
    <h3 className="text-lg font-semibold">{t('edu.funding_and_program_reports')}</h3>
    <p>{t('edu.programs_use_cost_centers_program_totals_include')}</p>
    <div className="grid gap-3 sm:grid-cols-2">
      <Select label={t('edu.report_scope')} value={scope} onChange={e => { setScope(e.target.value); setReport(null) }}>
        {cls && <option value="class">{t('edu.this_class')}</option>}<option value="program">{t('edu.program_cost_center')}</option><option value="term">{t('edu.term_across_classes_i_manage')}</option>
      </Select>
      {!cls && scope === 'program' && <Select label={t('edu.program')} value={centerId} onChange={e => { setCenterId(e.target.value); setReport(null) }}><option value="">{t('edu.all_programs_i_manage')}</option>{centers.map(c => <option value={c.id} key={c.id}>{c.name}</option>)}</Select>}
      {scope === 'term' && <Input label={t('edu.reporting_term')} value={term} onChange={e => { setTerm(e.target.value); setReport(null) }} />}
      <Select label={t('edu.report_template')} value={template} onChange={e => { setTemplate(e.target.value as 'generic' | 'perkins'); setReport(null) }}>
        <option value="generic">{t('reportSchedule.generic_funding_report')}</option>{options.perkins_enabled && <option value="perkins">{t('edu.perkins_v_draft_worksheet')}</option>}
      </Select>
      <Input label={t('edu.from', { zone: options.timezone })} type="date" value={start} onChange={e => { setStart(e.target.value); setReport(null) }} />
      <Input label={t('edu.until', { zone: options.timezone })} type="date" value={end} onChange={e => { setEnd(e.target.value); setReport(null) }} />
    </div>
    {template === 'perkins' && <p>{t('edu.draft_only_field_definitions_not_yet_confirmed')}</p>}
    <div className="flex flex-wrap gap-2">
      <Button disabled={pending || !start || !end || (scope === 'term' && !term.trim()) || (template === 'perkins' && scope === 'program')} onClick={() => action(async () => setReport(await api.get(filters)))}>{t('edu.generate_report')}</Button>
      <Button disabled={pending || !start || !end || (scope === 'term' && !term.trim()) || (template === 'perkins' && scope === 'program')} onClick={() => action(() => api.download(filters, 'csv'))}>{t('edu.download_csv')}</Button>
      <Button disabled={pending || !start || !end || (scope === 'term' && !term.trim()) || (template === 'perkins' && scope === 'program')} onClick={() => action(() => api.download(filters, 'pdf'))}>{t('edu.download_pdf')}</Button>
    </div>
    {error && <p role="alert">{error}</p>}
    {report && <section aria-label={t('edu.program_report_results')} className="space-y-3">
      <p>{report.notice}</p><p>{t('edu.cost_currency')} {report.currency || t('common.unknown')}</p>
      <dl className="grid gap-2 sm:grid-cols-2">{Object.entries(report.summary).map(([key, value]) => <div key={key}><dt>{report.metric_labels?.[key] || metric(key)}</dt><dd>{formatLocale && typeof value === 'number' ? value.toLocaleString(formatLocale, { maximumFractionDigits: 20 }) : value ?? t('common.unknown')}</dd></div>)}</dl>
      <details><summary>{t('edu.how_these_numbers_are_calculated')}</summary>{Object.entries(report.basis).map(([key, value]) => <p key={key}>{metric(key)}: {value}</p>)}</details>
      <p>{t('edu.class_detail_is_included_in_csv_and')}</p>
    </section>}
  </Card>
}
