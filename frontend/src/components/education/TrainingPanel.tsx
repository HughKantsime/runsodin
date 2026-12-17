import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Button, Card, Select } from '../ui'
import type { EducationCostCenter } from '../../types'
import { educationTraining, type Training, type TrainingDefinition } from '../../api/educationTraining'
import TrainingEditor from './TrainingEditor'

export default function TrainingPanel({ centers, audience }: { centers: EducationCostCenter[]; audience: string }) {
  const { t } = useTranslation()
  const [centerId, setCenterId] = useState(centers[0]?.id ?? 0)
  const center = centers.some(c => c.id === centerId) ? centerId : centers[0]?.id ?? 0
  if (!centers.length) return <Card>{t('edu.no_classes_are_available_for_training')}</Card>
  return <div className="space-y-4">
    <label className="block">{t('edu.training_class')}<Select value={center} onChange={e => setCenterId(Number(e.target.value))}>{centers.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</Select></label>
    <CenterTraining key={`${audience}-${center}`} center={center} audience={audience} />
  </div>
}

function CenterTraining({ center, audience }: { center: number; audience: string }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [editing, setEditing] = useState<Training | 'new' | null>(null)
  const query = useQuery({ queryKey: ['education-training', audience, center], queryFn: () => educationTraining.list(center) })
  const save = useMutation({ mutationFn: (data: TrainingDefinition) => editing && editing !== 'new' ? educationTraining.update(editing, data) : educationTraining.create(center, data),
    onSuccess: () => { setEditing(null); qc.invalidateQueries({ queryKey: ['education-training', audience] }) } })
  if (query.isLoading) return <p>{t('edu.loading_training')}</p>
  if (query.isError) return <p role="alert">{t('edu.unable_to_load_training')} {query.error.message}</p>
  return <>
    <p>{t('edu.complete_all_required_training_for_your_printer')}</p>
    {query.data?.can_manage && <Button onClick={() => { save.reset(); setEditing('new') }}>{t('edu.new_training')}</Button>}
    {save.isError && <p role="alert">{save.error.message}</p>}
    {editing && <Card><TrainingEditor key={editing === 'new' ? 'new' : editing.id} initial={editing === 'new' ? undefined : editing} printers={query.data?.printers} schoolPrinters={query.data?.school_printers} canManageSchoolWide={query.data?.can_manage_school_wide} pending={save.isPending} onSave={data => save.mutate(data)} onCancel={() => setEditing(null)} /></Card>}
    {!query.data?.items.length && <Card>{t('edu.no_training_requirements_have_been_configured_for')}</Card>}
    {query.data?.items.map(training => <TrainingCard key={`${training.id}-${training.revision}`} training={training} audience={audience} onEdit={() => { save.reset(); setEditing(training) }} />)}
  </>
}

function TrainingCard({ training, audience, onEdit }: { training: Training; audience: string; onEdit: () => void }) {
  const { t, formatLocale } = useTranslation()
  const qc = useQueryClient()
  const label = (value: string) => {
    switch (value) {
      case 'required': return t('edu.required')
      case 'quiz_required': return t('edu.quiz_required')
      case 'instructor_required': return t('edu.instructor_required')
      case 'revoked': return t('edu.revoked')
      case 'outdated': return t('edu.outdated')
      case 'expired': return t('edu.expired')
      case 'complete': return t('edu.trained')
      default: return value.replace(/_/g, ' ')
    }
  }
  const [answers, setAnswers] = useState<number[]>(training.quiz.map(() => -1))
  const [showRoster, setShowRoster] = useState(false)
  const [message, setMessage] = useState('')
  const refresh = () => { qc.invalidateQueries({ queryKey: ['education-training', audience] }); qc.invalidateQueries({ queryKey: ['training-roster', audience, training.id] }) }
  const quiz = useMutation({ mutationFn: () => educationTraining.quiz(training, answers), onSuccess: result => { setMessage(t('edu.score', { score: result.quiz_score, status: label(result.status) })); refresh() } })
  const archive = useMutation({ mutationFn: () => educationTraining.update(training, { school_wide: training.school_wide, name: training.name, description: training.description, scope_kind: training.scope_kind, scope_value: training.scope_value, quiz: training.quiz, pass_mark: training.pass_mark, instructor_required: training.instructor_required, expiry_days: training.expiry_days, active: !training.active }), onSuccess: refresh })
  const roster = useQuery({ queryKey: ['training-roster', audience, training.id], queryFn: () => educationTraining.roster(training.id), enabled: showRoster && training.can_manage })
  const assess = useMutation({ mutationFn: ({ user, action }: { user: number; action: 'signoff' | 'revoke' }) => educationTraining.assess(training, user, action), onSuccess: refresh })
  return <Card className="space-y-3">
    <h2 className="font-semibold">{training.name}{!training.active && t('edu.archived')}</h2>
    <p className="whitespace-pre-wrap">{training.description}</p>
    <p className="text-sm">{t('edu.applies', { scope: training.scope_kind === 'printer_group' ? (training.school_wide ? t('edu.all_school_printers_label') : t('edu.class_authorized_printers')) : training.scope_value })} {training.instructor_required && t('edu.instructor_sign_off_required')}{training.quiz.length > 0 && t('edu.pass', { mark: training.pass_mark })}{training.expiry_days ? t('edu.valid', { count: training.expiry_days }) : t('edu.no_expiry')}</p>
    <p>{t('edu.matched_printers')} {training.matched_printers?.map(p => p.name).join(', ') || t('common.none')}</p>
    {training.active && training.matched_printers?.length === 0 && <p role="alert">{t('edu.this_training_no_longer_matches_a_printer')}</p>}
    {training.record?.cooldown_until && <p>{t('edu.quiz_wait', { time: new Date(training.record.cooldown_until).toLocaleString(formatLocale) })}</p>}
    {!training.can_manage && <p>{t('planner.status')} {label(training.status)}{training.record?.expires_at && ` · ${t('edu.expires', { date: new Date(training.record.expires_at).toLocaleDateString(formatLocale) })}`}</p>}
    {!training.can_manage && training.active && training.quiz.length > 0 && !['complete', 'instructor_required'].includes(training.status) && <form className="space-y-3" onSubmit={e => { e.preventDefault(); quiz.mutate() }}>
      {training.quiz.map((q, index) => <fieldset key={index}><legend>{q.prompt}</legend>{q.choices.map((choice, ci) => <label className="block" key={ci}><input type="radio" required name={`${training.id}-${index}`} value={ci} checked={answers[index] === ci} onChange={() => setAnswers(answers.map((old, i) => i === index ? ci : old))} /> {choice}</label>)}</fieldset>)}
      <Button type="submit" disabled={quiz.isPending || answers.some(a => a < 0)}>{t('edu.submit_quiz')}</Button>
    </form>}
    {message && <p role="status">{message}</p>}
    {[quiz.error, archive.error, assess.error, roster.error].filter(Boolean).map((error, i) => <p role="alert" key={i}>{error!.message}</p>)}
    {training.can_manage && <div className="flex flex-wrap gap-2">{training.can_edit && <><Button variant="secondary" onClick={onEdit}>{t('edu.edit_training')}</Button><Button variant="secondary" disabled={archive.isPending} onClick={() => archive.mutate()}>{training.active ? t('edu.archive_requirement') : t('edu.reactivate_requirement')}</Button></>}<Button variant="secondary" onClick={() => setShowRoster(!showRoster)}>{showRoster ? t('edu.hide_students') : t('edu.view_student_sign_offs')}</Button></div>}
    {showRoster && roster.isLoading && <p>{t('edu.loading_students')}</p>}
    {showRoster && roster.data?.items.map(student => <div className="flex flex-wrap items-center gap-3 border-t pt-3" key={student.user_id}>
      <span>{student.username}: {label(student.status)}{!student.active && t('edu.inactive')}</span>
      {student.record?.expires_at && <span>{t('edu.expires', { date: new Date(student.record.expires_at).toLocaleDateString(formatLocale) })}</span>}
      {student.record && <span>{t('edu.quiz_attempts')} {student.record.quiz_attempts ?? 0}{student.record.cooldown_until && ` · ${t('edu.cooldown', { time: new Date(student.record.cooldown_until).toLocaleString(formatLocale) })}`}</span>}
      {student.record?.quiz_score != null && <span>{t('edu.quiz')} {student.record.quiz_score}%</span>}
      {training.active && <>
        {student.active && training.instructor_required && student.status !== 'complete' && <Button disabled={assess.isPending} onClick={() => assess.mutate({ user: student.user_id, action: 'signoff' })}>{t('edu.signoff', { name: student.username })}</Button>}
        {student.record && student.status !== 'revoked' && <Button variant="secondary" disabled={assess.isPending} onClick={() => assess.mutate({ user: student.user_id, action: 'revoke' })}>{t('edu.revoke', { name: student.username })}</Button>}
      </>}
    </div>)}
  </Card>
}
