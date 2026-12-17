import { useTranslation } from '../../contexts/I18nContext'
import { materialLabel } from '../../utils/shared'
import { jobStatusLabel } from '../jobs/jobUtils'
import { useState } from 'react'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { educationClasses, type AssignmentRow, type ClassRow } from '../../api/educationClasses'
import type { EducationCostCenter } from '../../types'
import { canDo } from '../../permissions'
import { Button, Card, Input, Select } from '../ui'
import AssignmentForm from './AssignmentForm'
import StudentPortfolio from './StudentPortfolio'
import ProgramReporting from './ProgramReporting'
import ProgramReportForm from './ProgramReportForm'
import { useLicense } from '../../LicenseContext'

export default function ClassesPanel({ audience, managedCenters }: { audience: string; managedCenters: EducationCostCenter[] }) {
  const { t } = useTranslation()
  const license = useLicense()
  const [selected, setSelected] = useState('')
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const client = useQueryClient()
  const query = useInfiniteQuery({ queryKey: ['education-classes', audience], initialPageParam: 0,
    queryFn: ({ pageParam }) => educationClasses.list(pageParam), getNextPageParam: page => page.next_offset ?? undefined })
  const items = query.data?.pages.flatMap(p => p.items) || []
  const cls = items.find(c => c.id === selected)
  return <section className="space-y-4" aria-label={t('edu.classes_and_assignments')}>
    <p>{t('edu.classes_use_the_instructors_and_students_assigned')}</p>
    {managedCenters.length > 0 && canDo('education.classes_manage') && <Card><form className="grid gap-3 sm:grid-cols-2" onSubmit={async e => {
      e.preventDefault(); if (pending) return
      const form = e.currentTarget; const data = new FormData(form)
      setPending(true); setError('')
      try { const created = await educationClasses.create({ cost_center_id: Number(data.get('center')), title: String(data.get('title')), term: String(data.get('term')) });
        form.reset(); await client.invalidateQueries({ queryKey: ['education-classes'] }); setSelected(created.id) }
      catch (err) { setError(err instanceof Error ? err.message : t('edu.unable_to_create_class')) }
      finally { setPending(false) }
    }}>
      <Input name="title" label={t('edu.class_title')} required maxLength={200} /><Input name="term" label={t('edu.term')} required maxLength={100} placeholder={t('edu.fall_2026')} />
      <Select name="center" label={t('edu.class_cost_center')} required>{managedCenters.map(c => <option value={c.id} key={c.id}>{c.name}</option>)}</Select>
      <Button type="submit" disabled={pending}>{pending ? t('edu.creating') : t('edu.create_class')}</Button>
      {error && <p role="alert">{error}</p>}
    </form></Card>}
    {query.isLoading && <p>{t('edu.loading_classes')}</p>}
    {query.isError && <p role="alert">{t('edu.unable_to_load_classes')} <button onClick={() => query.refetch()}>{t('common.retry')}</button></p>}
    {!query.isLoading && !items.length && !query.isError && <p>{t('edu.no_classes_assigned_yet')}</p>}
    <Select label={t('edu.select_class')} value={selected} onChange={e => setSelected(e.target.value)}><option value="">{t('edu.choose_a_class')}</option>
      {items.map(c => <option value={c.id} key={c.id}>{c.title} · {c.term}{c.state === 'archived' ? t('edu.archived') : ''}</option>)}</Select>
    {query.hasNextPage && <Button onClick={() => query.fetchNextPage()} disabled={query.isFetchingNextPage}>{t('edu.more_classes')}</Button>}
    {!cls && managedCenters.length > 0 && canDo('education.classes_read') && license.hasFeature('program_reports') && <ProgramReportForm centers={managedCenters} />}
    {cls && <ClassDetail key={cls.id} cls={cls} audience={audience} />}
  </section>
}
function ClassDetail({ cls, audience }: { cls: ClassRow; audience: string }) {
  const { t, formatLocale } = useTranslation()
  const [edit, setEdit] = useState<AssignmentRow | 'new' | null>(null)
  const [chosen, setChosen] = useState('')
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const client = useQueryClient()
  const license = useLicense()
  const manageable = cls.can_manage && canDo('education.classes_manage')
  const roster = useQuery({ queryKey: ['class-roster', audience, cls.id], queryFn: () => educationClasses.roster(cls.id) })
  const assignments = useInfiniteQuery({ queryKey: ['class-assignments', audience, cls.id], initialPageParam: 0,
    queryFn: ({ pageParam }) => educationClasses.assignments(cls.id, pageParam), getNextPageParam: page => page.next_offset ?? undefined })
  const rows = assignments.data?.pages.flatMap(p => p.items) || []
  const assignment = rows.find(a => a.id === chosen)
  return <div className="space-y-4">
    <h2 className="text-lg font-semibold">{cls.title} · {cls.term}</h2>
    {manageable && license.hasFeature('program_reports') && <ProgramReporting cls={cls} audience={audience} />}
    <details><summary>{t('edu.class_roster')}</summary>
      {roster.isLoading && <p>{t('edu.loading_roster')}</p>}{roster.isError && <p role="alert">{t('edu.unable_to_load_roster')}</p>}
      <ul>{roster.data?.items.map(r => <li key={`${r.user_id}:${r.role}`}>{r.username} · {r.role === 'manager' ? t('edu.instructor') : r.role === 'student' ? t('roster.student') : r.role}</li>)}</ul>
      {!cls.can_manage && <p>{t('edu.other_students_names_are_private')}</p>}
    </details>
    {manageable && <details><summary>{t('edu.edit_class_or_archive_term')}</summary><form key={cls.revision} className="space-y-3" onSubmit={async e => {
      e.preventDefault(); if (pending) return
      const data = new FormData(e.currentTarget); setPending(true); setError('')
      try { await educationClasses.update(cls, { title: String(data.get('title')), term: String(data.get('term')), state: String(data.get('state')) });
        await client.invalidateQueries({ queryKey: ['education-classes'] }) }
      catch (err) { setError(err instanceof Error ? err.message : t('edu.unable_to_update_class')) }
      finally { setPending(false) }
    }}>
      <Input name="title" label={t('edu.edit_class_title')} required defaultValue={cls.title} /><Input name="term" label={t('edu.edit_term')} required defaultValue={cls.term} />
      <Select name="state" label={t('edu.class_state')} defaultValue={cls.state}><option value="active">{t('edu.active')}</option><option value="archived">{t('library.archived')}</option></Select>
      <Button type="submit" disabled={pending}>{t('edu.save_class')}</Button>{error && <p role="alert">{error} <button type="button" onClick={() => client.invalidateQueries({ queryKey: ['education-classes'] })}>{t('edu.reload_class')}</button></p>}
    </form></details>}
    {manageable && cls.state === 'active' && <Button onClick={() => setEdit('new')}>{t('edu.new_assignment')}</Button>}
    {edit && manageable && cls.state === 'active' && <AssignmentForm key={edit === 'new' ? 'new' : `${edit.id}:${edit.revision}`} classId={cls.id} centerId={cls.cost_center_id} audience={audience}
      existing={edit === 'new' ? undefined : edit} onCancel={() => setEdit(null)} onSaved={() => { setEdit(null); client.invalidateQueries({ queryKey: ['class-assignments'] }) }} />}
    {assignments.isLoading && <p>{t('edu.loading_assignments')}</p>}{assignments.isError && <p role="alert">{t('edu.unable_to_load_assignments')} <button onClick={() => assignments.refetch()}>{t('common.retry')}</button></p>}
    {!assignments.isLoading && !assignments.isError && !rows.length && <p>{t('edu.no_assignments_yet')}</p>}
    <Select label={t('edu.select_assignment')} value={chosen} onChange={e => setChosen(e.target.value)}><option value="">{t('edu.choose_an_assignment')}</option>
      {rows.map(a => <option key={a.id} value={a.id}>{a.title}{a.state === 'closed' ? t('edu.closed_label') : ''}</option>)}</Select>
    {assignments.hasNextPage && <Button onClick={() => assignments.fetchNextPage()} disabled={assignments.isFetchingNextPage}>{t('edu.more_assignments')}</Button>}
    {assignment && <section className="space-y-3">
      <h3 className="font-semibold">{assignment.title}</h3><p className="whitespace-pre-wrap">{assignment.brief}</p>
      <p>{t('edu.due')} {assignment.due_at ? new Date(assignment.due_at).toLocaleString(formatLocale) : t('edu.no_deadline')}</p>
      <p>{t('edu.limits')} {assignment.max_print_seconds ? t('edu.minutes', { count: assignment.max_print_seconds / 60 }) : t('edu.no_time_limit')} · {assignment.max_material_grams ? `${formatLocale ? assignment.max_material_grams.toLocaleString(formatLocale, { maximumFractionDigits: 20 }) : assignment.max_material_grams} g` : t('edu.no_weight_limit')} · {assignment.submission_quota == null ? t('edu.unlimited') : t('edu.limit', { count: assignment.submission_quota })}</p>
      <p>{t('edu.materials')} {assignment.allowed_materials.map(m => materialLabel(m)).join(', ') || t('edu.any')}</p>
      {manageable && cls.state === 'active' && <Button variant="secondary" onClick={() => setEdit(assignment)}>{t('edu.edit_assignment')}</Button>}
      {cls.can_submit && cls.state === 'active' && assignment.state === 'active' && canDo('education.classes_submit') && <LinkSubmission key={assignment.id} assignment={assignment} cls={cls} audience={audience} />}
      <StudentPortfolio key={assignment.id} audience={audience} assignmentId={assignment.id} assessable={cls.can_manage} />
    </section>}
  </div>
}
function LinkSubmission({ assignment, cls, audience }: { assignment: AssignmentRow; cls: ClassRow; audience: string }) {
  const { t } = useTranslation()
  const [selected, setSelected] = useState('')
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const client = useQueryClient()
  const mine = useInfiniteQuery({ queryKey: ['class-linkable', audience, cls.id], initialPageParam: 0,
    queryFn: ({ pageParam }) => educationClasses.portfolio(undefined, pageParam), getNextPageParam: page => page.next_offset ?? undefined })
  const items = mine.data?.pages.flatMap(p => p.items).filter(i => !i.assignment_id && i.status === 'submitted' && i.cost_center_id === cls.cost_center_id) || []
  return <Card className="space-y-3">
    <p>{t('edu.use_submit_print_to_upload_to_this')}</p>
    <Select label={t('edu.pending_print_for_assignment')} value={selected} onChange={e => setSelected(e.target.value)}><option value="">{t('edu.choose_your_pending_print')}</option>
      {items.map(i => <option key={i.submission_id} value={i.submission_id}>{i.item_name}</option>)}</Select>
    {mine.isLoading && <p>{t('edu.loading_pending_prints')}</p>}{mine.isError && <p role="alert">{t('edu.unable_to_load_your_pending_prints')}</p>}
    <Button variant="secondary" onClick={() => mine.refetch()}>{t('edu.refresh_pending_prints')}</Button>
    {mine.hasNextPage && <Button disabled={mine.isFetchingNextPage} onClick={() => mine.fetchNextPage()}>{t('edu.more_pending_prints')}</Button>}
    <Button disabled={pending || !items.some(i => String(i.submission_id) === selected)} onClick={async () => {
      const item = items.find(i => String(i.submission_id) === selected); if (!item || pending) return
      setPending(true); setError(''); setMessage('')
      try { const result = await educationClasses.link(assignment.id, item.submission_id, item.lifecycle_revision)
        const status = ['submitted', 'pending_review', 'manual_review', 'review_unavailable'].includes(result.auto_approval)
          ? t('edu.pending_review')
          : result.auto_approval === 'needs_revision' ? t('edu.revision_needed')
          : result.auto_approval === 'already_reviewed' ? t('edu.already_reviewed')
          : result.auto_approval === 'quota_exceeded' ? t('edu.quota_exceeded')
          : jobStatusLabel(result.auto_approval, t).replace(/_/g, ' ')
        setMessage(['approved', 'pending', 'scheduled', 'printing', 'completed'].includes(result.auto_approval)
          ? t('edu.linked_and_approved_for_printing') : t('edu.linked', { status })); setSelected('')
        await Promise.all(['class-linkable', 'class-portfolio', 'education-submissions', 'education-queues'].map(key => client.invalidateQueries({ queryKey: [key] }))) }
      catch (err) { setError(t('edu.link_error', { message: err instanceof Error ? err.message : t('edu.link_failed') })) }
      finally { setPending(false) }
    }}>{pending ? t('edu.linking') : t('edu.link_to_assignment')}</Button>
    {error && <p role="alert">{error}</p>}{message && <p role="status">{message}</p>}
  </Card>
}
