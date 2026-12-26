import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Plus, Trash2, Calendar, X, Pause, Play, Zap } from 'lucide-react'
import toast from 'react-hot-toast'
import { reportSchedules, orgs, type ReportScheduleCreate } from '../../api'
import { useLicense } from '../../LicenseContext'
import RequiresLicense from '../shared/RequiresLicense'

const REPORT_TYPES = ['fleet_utilization', 'job_summary', 'filament_consumption', 'failure_analysis', 'chargeback_summary', 'program_report']
// Analytics-derived report types need the Pro "analytics" entitlement (backend: 403 below Pro).
export const ANALYTICS_REPORT_TYPES = ['fleet_utilization', 'failure_analysis', 'chargeback_summary']
const FREQUENCIES = ['daily', 'weekly', 'monthly']

export default function ReportScheduleManager() {
  const { t } = useTranslation()
  const reportLabel = (code: string) => {
    switch (code) {
      case 'fleet_utilization': return t('reportSchedule.fleet_utilization')
      case 'job_summary': return t('reportSchedule.job_summary')
      case 'filament_consumption': return t('reportSchedule.filament_consumption')
      case 'failure_analysis': return t('reportSchedule.failure_analysis')
      case 'chargeback_summary': return t('reportSchedule.chargeback_summary')
      case 'program_report': return t('reportSchedule.program_report')
      default: return t.locale === 'en' ? code?.replace(/_/g, ' ') : code
    }
  }
  const frequencyLabel = (code: string) => {
    switch (code) {
      case 'daily': return t('reportSchedule.daily')
      case 'weekly': return t('reportSchedule.weekly')
      case 'monthly': return t('reportSchedule.monthly')
      default: return code
    }
  }
  const queryClient = useQueryClient()
  const license = useLicense()
  const analyticsLicensed = license.hasFeature('analytics')
  // Creating and running schedules are Pro "email_notifications" (backend 403 below Pro);
  // existing schedules stay listed and can be paused or deleted.
  const emailLicensed = license.hasFeature('email_notifications')
  const availableTypes = REPORT_TYPES.filter(t => (t !== 'program_report' || license.hasFeature('program_reports')) && (analyticsLicensed || !ANALYTICS_REPORT_TYPES.includes(t)))
  const emptyForm = { name: '', report_type: availableTypes[0], frequency: 'weekly', recipients: '', org_id: '', days: '30', term: '', class_id: '', cost_center_id: '', template: 'generic' }
  const [showCreate, setShowCreate] = useState(false)
  const [form, setForm] = useState(emptyForm)
  const school = useQuery({ queryKey: ['org-settings', Number(form.org_id)], queryFn: () => orgs.getSettings(Number(form.org_id)), enabled: form.report_type === 'program_report' && Number(form.org_id) > 0 })

  const { data: schedules, isLoading } = useQuery({
    queryKey: ['report-schedules'],
    queryFn: reportSchedules.list,
  })

  const createSchedule = useMutation({
    mutationFn: (data: ReportScheduleCreate) => reportSchedules.create(data),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['report-schedules'] }); setShowCreate(false); setForm(emptyForm) },
    onError: (err) => toast.error(t('reportSchedule.create_schedule_failed_message', { message: err?.message || t('common.unknown_error') })),
  })

  const deleteSchedule = useMutation({
    mutationFn: (id: number) => reportSchedules.delete(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['report-schedules'] }),
    onError: (err) => toast.error(t('reportSchedule.delete_schedule_failed_message', { message: err?.message || t('common.unknown_error') })),
  })

  const toggleSchedule = useMutation({
    mutationFn: ({ id, is_active }: { id: number; is_active: boolean }) => reportSchedules.update(id, { is_active }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['report-schedules'] }),
    onError: (err) => toast.error(t('reportSchedule.toggle_schedule_failed_message', { message: err?.message || t('common.unknown_error') })),
  })

  const runNow = useMutation({
    mutationFn: (id: number) => reportSchedules.runNow(id),
    onSuccess: () => toast.success(t('reportSchedule.report_sent')),
    onError: (err) => toast.error(t('reportSchedule.failed_to_send_report_error', { error: err.message })),
  })

  const handleCreate = () => {
    const recipients = form.recipients.split(',').map(r => r.trim()).filter(Boolean)
    const { org_id, days, term, class_id, cost_center_id, template, ...fields } = form
    const filters = form.report_type === 'program_report' ? { org_id: Number(org_id), days: Number(days), template: school.data?.program_reports_perkins_enabled === true ? template : 'generic', ...(term ? { term } : {}), ...(class_id ? { class_id } : {}), ...(cost_center_id ? { cost_center_id: Number(cost_center_id) } : {}) } : {}
    createSchedule.mutate({ ...fields, recipients, ...(form.report_type === 'program_report' ? { filters } : {}) })
  }

  return (
    <div>
      <div className="flex items-center justify-between mb-4">
        <div className="flex items-center gap-2">
          <Calendar size={18} className="text-[var(--brand-primary)]" />
          <h2 className="text-lg font-display font-semibold">{t('reportSchedule.scheduled_reports')}</h2>
        </div>
        {emailLicensed && (
          <button onClick={() => setShowCreate(true)} className="flex items-center gap-1.5 px-3 py-1.5 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)] rounded-md text-sm">
            <Plus size={14} /> {t('reportSchedule.new_schedule')}
          </button>
        )}
      </div>

      {!emailLicensed && <div className="mb-4"><RequiresLicense what={t('reportSchedule.scheduled_email_reports')} /></div>}

      <p className="text-xs text-[var(--brand-text-muted)] mb-4">
        {t('reportSchedule.define_report_schedules_reports_are_generated_based')}
      </p>

      {emailLicensed && showCreate && (
        <div className="mb-4 p-4 bg-[var(--brand-input-bg)] rounded-md border border-[var(--brand-card-border)] space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-sm font-medium text-[var(--brand-text-primary)]">{t('reportSchedule.new_report_schedule')}</span>
            <button aria-label={t('reportSchedule.close_new_schedule_form')} onClick={() => setShowCreate(false)} className="p-1 text-[var(--brand-text-secondary)] hover:text-[var(--brand-text-primary)]"><X size={14} /></button>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label htmlFor="rs-name" className="text-xs text-[var(--brand-text-secondary)] block mb-1">{t('common.name')}</label>
              <input id="rs-name" type="text" value={form.name} onChange={e => setForm(f => ({ ...f, name: e.target.value }))}
                placeholder={t('reportSchedule.weekly_jobs_summary')} className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
            </div>
            <div>
              <label htmlFor="rs-type" className="text-xs text-[var(--brand-text-secondary)] block mb-1">{t('reportSchedule.report_type')}</label>
              <select id="rs-type" value={form.report_type} onChange={e => setForm(f => ({ ...f, report_type: e.target.value }))}
                className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
                {availableTypes.map(type => <option key={type} value={type}>{reportLabel(type)}</option>)}
              </select>
            </div>
            <div>
              <label htmlFor="rs-freq" className="text-xs text-[var(--brand-text-secondary)] block mb-1">{t('reportSchedule.frequency')}</label>
              <select id="rs-freq" value={form.frequency} onChange={e => setForm(f => ({ ...f, frequency: e.target.value }))}
                className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm">
                {FREQUENCIES.map(f => <option key={f} value={f}>{frequencyLabel(f)}</option>)}
              </select>
            </div>
            <div>
              <label htmlFor="rs-recipients" className="text-xs text-[var(--brand-text-secondary)] block mb-1">{t('reportSchedule.recipients_comma_separated_emails')}</label>
              <input id="rs-recipients" type="text" value={form.recipients} onChange={e => setForm(f => ({ ...f, recipients: e.target.value }))}
                placeholder="admin@example.com" className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
            </div>
          </div>
          {form.report_type === 'program_report' && <fieldset className="grid gap-3 sm:grid-cols-2">
            <legend>{t('reportSchedule.school_program_report')}</legend>
            <p>{t('reportSchedule.completed_school_days_zone_recipients_must_be', { zone: String(school.data?.timezone || 'UTC') })}</p>
            {([['org_id', t('reportSchedule.school_organization_id_required')], ['days', t('reportSchedule.previous_days_1_367')], ['cost_center_id', t('reportSchedule.program_cost_center_id_optional')], ['class_id', t('reportSchedule.class_id_optional')], ['term', t('reportSchedule.term_optional')]] as const).map(([key, label]) => <label key={key}>{label}<input aria-label={label} className="w-full bg-[var(--brand-card-bg)]" value={form[key]} onChange={e => setForm(f => ({ ...f, [key]: e.target.value }))} /></label>)}
            <label>{t('reportSchedule.worksheet')}<select aria-label={t('reportSchedule.worksheet')} value={form.template} onChange={e => setForm(f => ({ ...f, template: e.target.value }))}><option value="generic">{t('reportSchedule.generic_funding_report')}</option>{school.data?.program_reports_perkins_enabled === true && <option value="perkins">{t('reportSchedule.perkins_v_draft_field_definitions_not_yet')}</option>}</select></label>
          </fieldset>}
          <button onClick={handleCreate} disabled={!form.name.trim() || createSchedule.isPending || (form.report_type === 'program_report' && form.template === 'perkins' && !form.term.trim() && !form.class_id.trim())}
            aria-busy={createSchedule.isPending}
            className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)] disabled:opacity-50 rounded-md text-sm">
            {createSchedule.isPending ? t('archive.creating') : t('reportSchedule.create_schedule')}
          </button>
        </div>
      )}

      {isLoading && <p className="text-sm text-[var(--brand-text-muted)] py-4">{t('common.loading')}</p>}

      {!isLoading && (!schedules || schedules.length === 0) && (
        <p className="text-sm text-[var(--brand-text-muted)] py-4">{t('reportSchedule.no_scheduled_reports_configured')}</p>
      )}

      {schedules?.map(s => (
        <div key={s.id} className="flex items-center justify-between p-3 bg-[var(--brand-input-bg)] rounded-md mb-2 border border-[var(--brand-card-border)]">
          <div className="min-w-0 flex-1">
            <div className="text-sm font-medium text-[var(--brand-text-primary)]">{s.name}</div>
            <div className="text-xs text-[var(--brand-text-muted)] mt-0.5">
              {reportLabel(s.report_type as string)} · {frequencyLabel(s.frequency as string)}
              {s.recipients?.length > 0 && ` · ${Array.isArray(s.recipients) ? s.recipients.join(', ') : s.recipients}`}
            </div>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              onClick={() => runNow.mutate(s.id)}
              disabled={runNow.isPending || !emailLicensed || (s.report_type === 'program_report' && !license.hasFeature('program_reports')) || (!analyticsLicensed && ANALYTICS_REPORT_TYPES.includes(s.report_type))}
              aria-busy={runNow.isPending}
              aria-label={t('reportSchedule.run_name_now', { name: s.name })}
              className="p-1.5 text-[var(--brand-text-muted)] hover:text-[var(--brand-primary)] rounded-md disabled:opacity-50"
              title={!emailLicensed ? t('reportSchedule.requires_a_pro_license_email_reports')
                : !analyticsLicensed && ANALYTICS_REPORT_TYPES.includes(s.report_type) ? t('reportSchedule.requires_a_pro_license_analytics') : t('reportSchedule.send_now')}
            >
              <Zap size={14} />
            </button>
            <button
              onClick={() => toggleSchedule.mutate({ id: s.id, is_active: !s.is_active })}
              className={`p-1.5 rounded-md ${s.is_active ? 'text-green-400 hover:bg-green-900/30' : 'text-[var(--brand-text-muted)] hover:bg-[var(--brand-input-bg)]'}`}
              aria-label={s.is_active ? t('reportSchedule.pause_schedule') : t('reportSchedule.activate_schedule')}
            >
              {s.is_active ? <Play size={14} /> : <Pause size={14} />}
            </button>
            <button
              onClick={() => deleteSchedule.mutate(s.id)}
              className="p-1.5 text-[var(--brand-text-muted)] hover:text-red-400 rounded-md"
              aria-label={t('reportSchedule.delete_schedule')}
            >
              <Trash2 size={14} />
            </button>
          </div>
        </div>
      ))}
    </div>
  )
}
