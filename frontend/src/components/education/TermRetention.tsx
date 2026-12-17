import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { termRetention } from '../../api/termRetention'
import type { RetentionKind, TermPolicy, TermPreview } from '../../api/termRetention'
import type { EducationCostCenter } from '../../types'
import { Button, Card } from '../ui'

const kinds: RetentionKind[] = ['files', 'timelapses', 'thumbnails', 'portfolio']
const fieldStyle = 'rounded border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-2'

export default function TermRetention({ centers, audience }: { centers: EducationCostCenter[]; audience: string }) {
  const { t } = useTranslation()
  const labels: Record<RetentionKind, string> = { files: t('edu.print_files'), timelapses: t('nav.timelapses'), thumbnails: t('edu.thumbnails'), portfolio: t('edu.portfolio_visibility') }
  const kindLabel = (key: string) => t.locale !== 'en' && Object.prototype.hasOwnProperty.call(labels, key) ? labels[key as RetentionKind] : key
  const reason = (code: string, preview = false) => {
    if (t.locale === 'en' && !preview) return code
    switch (code) {
      case 'work_not_terminal': return t('edu.work_not_terminal')
      case 'unresolved_printer_claim': return t('edu.unresolved_printer_claim')
      case 'upload_ownership_unconfirmed': return t('edu.upload_ownership_unconfirmed')
      case 'shared_or_unconfirmed_content': return t('edu.shared_or_unconfirmed_content')
      case 'timelapse_ownership_unconfirmed': return t('edu.timelapse_ownership_unconfirmed')
      case 'database_error': return t('edu.database_error')
      case 'filesystem_error': return t('edu.filesystem_error')
      case 'submission_gone': return t('edu.submission_gone')
      case 'submission_changed': return t('edu.submission_changed')
      case 'media_service_unavailable': return t('edu.media_service_unavailable')
      case 'request_budget_exhausted': return t('edu.request_budget_exhausted')
      case 'timelapse_cleanup_unconfirmed': return t('edu.timelapse_cleanup_unconfirmed')
      case 'upload_ownership_or_hash_failed': return t('edu.upload_ownership_or_hash_failed')
      case 'storage_accounting_unconfirmed': return t('edu.storage_accounting_unconfirmed')
      case 'administrator_authority_changed': return t('edu.administrator_authority_changed')
      case 'cleanup_unconfirmed': return t('edu.cleanup_unconfirmed')
      case 'student_eligibility_changed': return t('edu.student_eligibility_changed')
      case 'no_pending_erasure': return t('edu.no_pending_erasure')
      case 'erasure_failed': return t('edu.erasure_failed')
      default: return preview ? code.replace(/_/g, ' ') : code
    }
  }
  const queryClient = useQueryClient()
  const query = useQuery({ queryKey: ['term-retention', audience], queryFn: termRetention.list })
  const [name, setName] = useState('')
  const [center, setCenter] = useState('')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [days, setDays] = useState<Record<RetentionKind, string>>({ files: '', timelapses: '', thumbnails: '', portfolio: '' })
  const [selection, setSelection] = useState<{ term: TermPolicy; report: TermPreview } | null>(null)
  const [students, setStudents] = useState<number[]>([])
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  async function action(work: () => Promise<void>) {
    setBusy(true); setError(''); setMessage('')
    try { await work() } catch (e) { setError(e instanceof Error ? e.message : t('edu.request_failed_run_a_new_preview_before')) }
    finally { setBusy(false) }
  }
  async function loadPreview(term: TermPolicy, afterId = 0) {
    setSelection(null); setStudents([])
    const report = await termRetention.preview(term.id, afterId)
    setSelection({ term, report })
  }
  const canPurge = selection?.report.items.some(i => !i.blocked_reason && i.kinds.length > 0)
  return <div className="space-y-4">
    <Card><div className="space-y-3 p-4">
      <h2 className="text-lg font-semibold">{t('edu.end_of_term_retention')}</h2>
      <p>{t('edu.keep_school_audit_records_while_removing_content')}</p>
      <p className="text-sm">{t('edu.submissions_approvals_job_outcomes_usage_hashes_and')}</p>
      <form className="space-y-3" onSubmit={e => {
        e.preventDefault()
        void action(async () => {
          await termRetention.create({ name, cost_center_id: Number(center), starts_at: `${start}T00:00:00Z`, ends_at: `${end}T00:00:00Z`,
            files_days: days.files === '' ? null : Number(days.files), timelapses_days: days.timelapses === '' ? null : Number(days.timelapses),
            thumbnails_days: days.thumbnails === '' ? null : Number(days.thumbnails), portfolio_days: days.portfolio === '' ? null : Number(days.portfolio) })
          await queryClient.invalidateQueries({ queryKey: ['term-retention', audience] }); setMessage(t('edu.term_policy_saved_preview_it_before_cleanup'))
        })
      }}>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="flex flex-col gap-1">{t('edu.term_name')}<input required maxLength={120} className={fieldStyle} value={name} onChange={e => setName(e.target.value)} /></label>
          <label className="flex flex-col gap-1">{t('edu.class_or_club')}<select required className={fieldStyle} value={center} onChange={e => setCenter(e.target.value)}>
            <option value="">{t('edu.select_class_or_club')}</option>{centers.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select></label>
          <label className="flex flex-col gap-1">{t('edu.term_start')}<input required type="date" className={fieldStyle} value={start} onChange={e => setStart(e.target.value)} /></label>
          <label className="flex flex-col gap-1">{t('edu.term_end_exclusive')}<input required type="date" min={start} className={fieldStyle} value={end} onChange={e => setEnd(e.target.value)} /></label>
        </div>
        <p className="text-sm">{t('edu.days_after_term_end_leave_blank_to')}</p>
        <div className="grid gap-3 sm:grid-cols-2">{kinds.map(k => <label key={k} className="flex flex-col gap-1">{labels[k]}<input type="number" min="0" max="36500" step="1" placeholder={t('edu.keep')} className={fieldStyle} value={days[k]} onChange={e => setDays({ ...days, [k]: e.target.value })} /></label>)}</div>
        <Button type="submit" disabled={busy}>{t('edu.save_term_policy')}</Button>
      </form>
    </div></Card>
    {error && <p role="alert">{error}</p>}{message && <p role="status">{message}</p>}
    {query.isLoading && <p>{t('edu.loading_term_policies')}</p>}
    {query.isError && <p role="alert">{t('edu.could_not_load_policies')} <button onClick={() => void query.refetch()}>{t('common.retry')}</button></p>}
    {!!query.data?.pending_erasures?.length && <Card><div className="space-y-3 p-4">
      <h3 className="font-semibold">{t('edu.incomplete_account_erasures')}</h3>
      <p>{t('edu.these_accounts_still_have_erasure_work_pending')}</p>
      {query.data.pending_erasures.map(({ user_id, username }) => <div key={user_id} className="flex flex-wrap items-center gap-3">
        <span>{t('edu.account', { name: username, id: user_id })}</span>
        <Button disabled={busy} onClick={() => {
          if (!window.confirm(t('edu.resume_confirm', { id: user_id }))) return
          void action(async () => {
            const result = await termRetention.resumeErasure(user_id)
            await queryClient.invalidateQueries({ queryKey: ['term-retention', audience] })
            setSelection(null); setStudents([])
            setMessage(result.state === 'anonymized' ? t('edu.erased', { id: user_id })
              : result.state === 'erasure_incomplete' ? t('edu.incomplete', { id: user_id })
              : t('edu.blocked', { id: user_id, reason: reason(result.reason || 'erasure_failed') }))
          })
        }}>{t('edu.resume', { id: user_id })}</Button>
      </div>)}
    </div></Card>}
    {query.data?.items.map(term => <Card key={term.id}><div className="flex flex-wrap items-center justify-between gap-3 p-4">
      <div><h3 className="font-semibold">{term.name}</h3><p className="text-sm">{t('edu.range', { start: term.starts_at.slice(0, 10), end: term.ends_at.slice(0, 10) })}</p><ul className="text-sm">{kinds.map(k => <li key={k}>{labels[k]}: {term[`${k}_days`] == null ? t('edu.keep') : t('edu.days_after', { count: term[`${k}_days`] })}</li>)}</ul></div>
      <Button disabled={busy} onClick={() => {
        if (!window.confirm(t('edu.delete_confirm', { name: term.name }))) return
        void action(async () => {
          await termRetention.remove(term.id)
          setSelection(null)
          await queryClient.invalidateQueries({ queryKey: ['term-retention', audience] })
        })
      }}>{t('edu.delete_policy')}</Button>
      <Button disabled={busy} onClick={() => void action(() => loadPreview(term))}>{t('edu.preview', { name: term.name })}</Button>
    </div></Card>)}
    {selection && <Card><div className="space-y-3 p-4">
      <h3 className="font-semibold">{t('edu.dry_run')} {selection.term.name}</h3>
      <p>{t('edu.no_content_was_deleted_by_this_preview')} {t('edu.page', { count: selection.report.items.length })}</p>
      <ul>{kinds.map(k => <li key={k}>{labels[k]}: {selection.report.due[k] ? t('edu.due_for_cleanup') : t('edu.keep_or_not_yet_due')}</li>)}</ul>
      <ul>{selection.report.items.map(i => <li key={i.submission_id}>{t('edu.submission', {
        id: i.submission_id,
        result: i.blocked_reason ? t('edu.block', { reason: reason(i.blocked_reason, true) })
          : i.kinds.map(k => i.blocked_kinds?.[k] ? t('edu.block_kind', { kind: kindLabel(k), reason: reason(i.blocked_kinds[k]) }) : kindLabel(k)).join(', ') || t('edu.no_cleanup_due'),
      })}</li>)}</ul>
      <Button disabled={busy || !canPurge} onClick={() => {
        if (!window.confirm(t('edu.permanently_purge_the_eligible_content_in_this'))) return
        void action(async () => {
          const result = await termRetention.purge(selection.term.id, selection.report.fingerprint, selection.report.after_id || 0)
          if (result.next_after_id != null) await loadPreview(selection.term, result.next_after_id)
          else setSelection(null)
          setMessage(t('edu.cleanup', {
            done: result.results.filter(r => r.state === 'done').length,
            blocked: result.results.filter(r => r.state === 'blocked').length,
            details: result.results.filter(r => r.reason).map(r => t('edu.reason', { id: r.submission_id, kind: kindLabel(r.kind), reason: reason(r.reason!) })).join('; '),
          }))
        })
      }}>{t('edu.purge_due_content')}</Button>
      {selection.report.next_after_id != null && <Button disabled={busy} onClick={() => void action(() => loadPreview(selection.term, selection.report.next_after_id!))}>{t('edu.next_page_of_submissions')}</Button>}
      <h3 className="font-semibold">{t('edu.graduation_anonymization')}</h3>
      <p className="text-sm">{t('edu.only_inactive_student_accounts_without_active_class')}</p>
      {selection.report.eligible_student_ids.length === 0 && <p>{t('edu.no_eligible_departed_students')}</p>}
      {selection.report.eligible_students.map(({ id, username }) => <label key={id} className="flex gap-2"><input type="checkbox" checked={students.includes(id)} onChange={e => setStudents(e.target.checked ? [...students, id] : students.filter(s => s !== id))} />{t('edu.account', { name: username, id: id })}</label>)}
      <Button disabled={busy || students.length === 0} onClick={() => {
        if (!window.confirm(t('edu.anonymize', { count: students.length }))) return
        void action(async () => {
          const result = await termRetention.anonymize(selection.term.id, selection.report.fingerprint, students, selection.report.after_id || 0)
          setSelection(null); setStudents([])
          await queryClient.invalidateQueries({ queryKey: ['term-retention', audience] })
          setMessage(t('edu.graduation', {
            done: result.results.filter(r => r.state === 'anonymized').length,
            incomplete: result.results.filter(r => r.state === 'erasure_incomplete').length,
            blocked: result.results.filter(r => r.state === 'blocked').length,
            details: result.results.filter(r => r.reason).map(r => t('edu.account_reason', { id: r.user_id, reason: reason(r.reason!) })).join('; '),
          }))
        })
      }}>{t('edu.anonymize_selected_students')}</Button>
    </div></Card>}
  </div>
}
